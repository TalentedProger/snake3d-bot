"""Conservative one-step DatsEscape explorer with a local replay archive."""

from __future__ import annotations

import argparse
import gzip
import getpass
import http.client
import json
import os
import time
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from api_client import GameClient
from smart_mouse import SmartMouse


HERE = Path(__file__).resolve().parent
DIRECTIONS = ((0, -1), (1, 0), (0, 1), (-1, 0))
FACING = {"up": (0, -1), "right": (1, 0), "down": (0, 1), "left": (-1, 0)}


def point(value):
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return int(value[0]), int(value[1])
    return None


def neighbors(cell):
    return [(cell[0] + dx, cell[1] + dy) for dx, dy in DIRECTIONS]


def error_text(payload, token=""):
    if isinstance(payload, dict):
        parts = [f"{name}={payload[name]}" for name in ("code", "errCode", "error", "errors", "message", "rawResponse")
                 if name in payload]
        detail = "; ".join(parts) or str(payload)
    else:
        detail = str(payload)
    return detail.replace(token, "[redacted]")[:300] if token else detail[:300]


class Explorer:
    def __init__(self):
        self.round_id = None
        self.floors = set()
        self.walls = set()
        self.hazards = set()
        self.blocked_edges = set()
        self.visits = Counter()
        self.last_actions = {}
        self.last_positions = {}
        self.last_command_turn = None
        self.smart = SmartMouse()

    def observe(self, arena):
        round_id = arena["roundId"]
        if round_id != self.round_id:
            self.__init__()
            self.round_id = round_id
        self.floors.update(p for raw in arena.get("cells") or [] if (p := point(raw)) is not None)
        self.walls.update(p for raw in arena.get("walls") or [] if (p := point(raw)) is not None)
        self.floors.difference_update(self.walls)
        for event in arena.get("trapEvents") or []:
            position = point(event.get("position"))
            if position and event.get("type") in ("hatch", "teleport"):
                self.hazards.add(position)
        previous_results = (arena.get("moves") or []
                            if self.last_command_turn is not None
                            and arena["turnNo"] == self.last_command_turn + 1 else [])
        for result in previous_results:
            mouse_id = result.get("mouseId")
            action = self.last_actions.get(mouse_id)
            previous = self.last_positions.get(mouse_id)
            if not action or not previous or not action.get("path"):
                continue
            destination = point(action["path"][0])
            if destination is None or result.get("steps") != 0:
                continue
            reason = result.get("reason")
            if reason in ("wall", "border"):
                self.walls.add(destination)
                self.floors.discard(destination)
            elif reason == "spawn":
                self.blocked_edges.add((previous, destination))
            elif reason in ("trap", "teleport"):
                self.hazards.add(destination)
        for mouse in arena.get("mice") or []:
            position = point(mouse.get("position"))
            if position:
                self.floors.add(position)
                self.visits[position] += 1

    def danger(self, arena):
        cells = set(self.hazards)
        for enemy in arena.get("enemy") or []:
            position = point(enemy.get("position"))
            if position:
                cells.add(position)
                cells.update(neighbors(position))
        for trap in arena.get("traps") or []:
            position = point(trap.get("position"))
            if not position or trap.get("type") != "ball":
                continue
            cells.add(position)
            vector = FACING.get(trap.get("facing"))
            if vector:
                for step in range(1, 7):
                    cells.add((position[0] + vector[0] * step,
                               position[1] + vector[1] * step))
        return cells

    def routes(self, start, blocked, danger):
        routes = {start: (0, None)}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            distance, first = routes[current]
            for candidate in neighbors(current):
                if candidate in routes or candidate not in self.floors:
                    continue
                if candidate in blocked or candidate in danger:
                    continue
                if (current, candidate) in self.blocked_edges:
                    continue
                routes[candidate] = (distance + 1, candidate if first is None else first)
                queue.append(candidate)
        return routes

    def choose(self, arena, deadline_at=None):
        self.observe(arena)
        mice = [mouse for mouse in arena.get("mice") or [] if point(mouse.get("position"))]
        occupied = {point(mouse["position"]) for mouse in mice}
        danger = self.danger(arena)
        assigned_goals = set()
        actions = []
        policy = {}
        hero = self.smart.select(arena)
        if hero:
            start = point(hero["position"])
            occupied.discard(start)
            action, decision = self.smart.choose(arena, hero, self, occupied, deadline_at)
            if action:
                actions.append(action)
            policy[hero["id"]] = {"role": "smart_collector", **decision}
            path = action.get("path") if action else None
            endpoint = (point(path[-2]) if len(path) >= 2 else start) if action and action.get("target") else (
                point(path[-1]) if path else start)
            occupied.add(endpoint or start)
            assigned_goals.add(endpoint or start)
            mice = [mouse for mouse in mice if mouse["id"] != hero["id"]]
        for mouse in mice:
            if deadline_at is not None and time.monotonic() >= deadline_at:
                break  # Sending the leader's legal action is better than missing the tick.
            mouse_id = mouse["id"]
            start = point(mouse["position"])
            occupied.discard(start)
            cheese = (mouse.get("pocket") or {}).get("cheese") or 0
            if mouse.get("hp", 100) <= 50 and cheese > 0:
                actions.append({"id": mouse_id, "heal": 1})
                policy[mouse_id] = {"reason": "heal", "target": list(start)}
                occupied.add(start)
                continue
            routes = self.routes(start, occupied, danger)
            capacity = 5 + (2 if (mouse.get("equipment") or {}).get("belt") else 0)
            carried = (mouse.get("pocket") or {}).get("coins") or 0
            candidates = []
            if carried < capacity:
                for entry in arena.get("coins") or []:
                    target = point(entry)
                    if target in routes and target != start and target not in assigned_goals:
                        distance, first = routes[target]
                        amount = entry[2] if len(entry) > 2 else 1
                        candidates.append((distance - min(amount, capacity - carried) * .15,
                                           "coin", target, first))
            if mouse.get("hp", 100) < 70 and cheese < 2:
                for entry in arena.get("cheese") or []:
                    target = point(entry)
                    if target in routes and target != start and target not in assigned_goals:
                        distance, first = routes[target]
                        candidates.append((distance + .25, "cheese", target, first))
            if candidates:
                _, reason, goal, step = min(candidates, key=lambda item: (item[0], item[2]))
            else:
                frontiers = []
                for target, (distance, first) in routes.items():
                    if distance == 0 or target in assigned_goals:
                        continue
                    novelty = sum(cell not in self.floors and cell not in self.walls
                                  for cell in neighbors(target))
                    if novelty:
                        score = distance + .35 * self.visits[target] - .2 * novelty
                        frontiers.append((score, target, first))
                if frontiers:
                    _, goal, step = min(frontiers, key=lambda item: (item[0], item[1]))
                    reason = "frontier"
                else:
                    known = [cell for cell in neighbors(start)
                             if cell in self.floors and cell not in occupied and cell not in danger
                             and (start, cell) not in self.blocked_edges]
                    unknown = [cell for cell in neighbors(start)
                               if cell not in self.floors and cell not in self.walls
                               and cell not in occupied and cell not in danger
                               and (start, cell) not in self.blocked_edges]
                    if unknown:
                        step = min(unknown, key=lambda cell: (self.visits[cell],
                                                                DIRECTIONS.index((cell[0]-start[0], cell[1]-start[1]))))
                        reason = "probe_unknown"
                    elif known:
                        step = min(known, key=lambda cell: (self.visits[cell],
                                                            DIRECTIONS.index((cell[0]-start[0], cell[1]-start[1]))))
                        reason = "reposition"
                    else:
                        step = None
                        reason = "wait_no_safe_step"
                    goal = step or start
            if step is not None and step not in occupied and step not in danger:
                action = {"id": mouse_id, "path": [list(step)]}
                actions.append(action)
                occupied.add(step)
                assigned_goals.add(goal)
                policy[mouse_id] = {"reason": reason, "target": list(goal), "step": list(step)}
            else:
                occupied.add(start)
                policy[mouse_id] = {"reason": "wait_no_safe_step", "target": list(start)}
        return {"roundId": arena["roundId"], "turnNo": arena["turnNo"], "mice": actions}, policy

    def command_sent(self, arena, command):
        self.last_command_turn = arena["turnNo"]
        self.last_actions = {action["id"]: action for action in command["mice"]}
        self.last_positions = {mouse["id"]: point(mouse["position"])
                               for mouse in arena.get("mice") or []}


class Recorder:
    def __init__(self, token: str):
        self.token = token
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:6]
        folder = HERE / "data"
        folder.mkdir(exist_ok=True)
        self.path = folder / f"run-{run_id}.jsonl.gz"
        self.archive = gzip.open(self.path, "at", encoding="utf-8", compresslevel=3)
        self.summary_path = folder / f"run-{run_id}.jsonl"
        self.summary = self.summary_path.open("a", encoding="utf-8")

    def record(self, arena, command, policy, response, timings):
        row = {"observedAt": datetime.now(timezone.utc).isoformat(),
               "roundId": arena.get("roundId"), "turnNo": arena.get("turnNo"),
               "arena": arena, "command": command, "policy": policy,
               "response": response, "timingsMs": timings}
        serialized = json.dumps(row, ensure_ascii=False, separators=(",", ":")).replace(self.token, "[redacted]")
        self.archive.write(serialized + "\n")
        self.archive.flush()
        summary = {"observedAt": row["observedAt"], "roundId": row["roundId"],
                   "turnNo": row["turnNo"], "mice": len(arena.get("mice") or []),
                   "commands": len(command.get("mice") or []),
                   "positions": {str(mouse.get("id", ""))[:8]: mouse.get("position") for mouse in arena.get("mice") or []},
                   "moves": arena.get("moves") or [],
                   "postStatus": response.get("status"), "timingsMs": timings}
        leader = next((mouse for mouse in arena.get("mice") or []
                       if policy.get(mouse.get("id"), {}).get("role") == "smart_collector"), None)
        if leader:
            summary["leader"] = {"id": leader["id"], "hp": leader.get("hp"),
                                 "coins": (leader.get("pocket") or {}).get("coins", 0),
                                 "decision": policy[leader["id"]].get("reason")}
        self.summary.write(json.dumps(summary, ensure_ascii=False, separators=(",", ":")).replace(self.token, "[redacted]") + "\n")
        self.summary.flush()

    def close(self):
        self.archive.close()
        self.summary.close()


def save_live_arena(arena, token, hero_id=None):
    target = HERE / "arena_live.json"
    temporary = HERE / "arena_live.json.tmp"
    snapshot = {**arena, "heroId": hero_id}
    serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).replace(token, "[redacted]")
    temporary.write_text(serialized, encoding="utf-8")
    os.replace(temporary, target)


def warm_explorer_from_replay(explorer):
    """Restore current-round map memory after a bot restart, without network calls."""
    archives = sorted((HERE / "data").glob("run-*.jsonl.gz")) if (HERE / "data").exists() else []
    if not archives:
        return 0
    count = 0
    try:
        with gzip.open(archives[-1], "rt", encoding="utf-8") as source:
            for line in source:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                arena = row.get("arena")
                if not isinstance(arena, dict) or "roundId" not in arena:
                    continue
                explorer.observe(arena)
                explorer.smart.select(arena)
                explorer.smart._remember_coins(arena)
                command = row.get("command") or {}
                if (row.get("response") or {}).get("status") == 200 and command.get("mice"):
                    explorer.command_sent(arena, command)
                count += 1
    except (OSError, EOFError):
        # A still-open gzip archive can end between compressed blocks.
        pass
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="plan once from the saved snapshot")
    mode.add_argument("--play", action="store_true", help="send movement commands to the test server")
    parser.add_argument("--max-turns", type=int, default=0, help="stop after this many observed turns; 0 means no limit")
    args = parser.parse_args(argv)
    if args.max_turns < 0:
        parser.error("--max-turns must be non-negative")
    explorer = Explorer()
    if args.dry_run:
        arena = json.loads((HERE / "arena_snapshot.json").read_text(encoding="utf-8-sig"))
        command, policy = explorer.choose(arena)
        print(json.dumps({"command": command, "policy": policy}, ensure_ascii=False, indent=2))
        return 0
    token = getpass.getpass("DatsEscape token (hidden): ").strip()
    if not token:
        parser.error("token is required")
    restored = warm_explorer_from_replay(explorer)
    if restored:
        print(f"Restored {restored} recorded turns of map memory.", flush=True)
    client = GameClient(token)
    recorder = Recorder(token)
    print("Replay:", recorder.path, flush=True)
    print("Stop with Ctrl+C. Commands are sent only once per round and turn.", flush=True)
    last_sent = None
    observed_turns = 0
    request_times = deque()

    def slot_delay():
        while request_times and time.monotonic() - request_times[0] >= 1.0:
            request_times.popleft()
        if len(request_times) >= 3:
            return max(0, 1.01 - (time.monotonic() - request_times[0]))
        return 0

    def throttle():
        delay = slot_delay()
        if delay:
            time.sleep(delay)
            slot_delay()
        request_times.append(time.monotonic())

    try:
        while True:
            get_started = time.monotonic()
            try:
                throttle()
                status, arena = client.arena()
            except (OSError, http.client.HTTPException) as error:
                print("Connection:", str(error).replace(token, "[redacted]"), flush=True)
                time.sleep(.5)
                continue
            get_ms = (time.monotonic() - get_started) * 1000
            observed_at = time.monotonic()
            if status != 200:
                print(f"Arena HTTP {status}: {error_text(arena, token)}", flush=True)
                time.sleep(2)
                continue
            key = (arena.get("roundId"), arena.get("turnNo"))
            if key[0] is None or key[1] is None:
                print("Arena lacks roundId or turnNo; waiting.", flush=True)
                time.sleep(1)
                continue
            if key == last_sent:
                time.sleep(max(.1, min(1.2, float(arena.get("nextTurnIn") or .4) + .05)))
                continue
            plan_started = time.monotonic()
            remaining = arena.get("nextTurnIn")
            deadline_at = (observed_at + float(remaining) - .18
                           if remaining is not None else None)
            command, policy = explorer.choose(arena, deadline_at)
            plan_ms = (time.monotonic() - plan_started) * 1000
            save_live_arena(arena, token, explorer.smart.hero_id)
            response = {"status": None, "body": None}
            post_ms = None
            deadline_left = (float(remaining) - (time.monotonic() - observed_at)
                             if remaining is not None else None)
            if not arena.get("mice"):
                last_sent = key
                response = {"status": "no_mice", "body": None}
            elif deadline_left is not None and deadline_left < slot_delay() + .18:
                last_sent = key
                response = {"status": "skipped_deadline", "body": None}
            else:
                last_sent = key
                explorer.command_sent(arena, command)
                post_started = time.monotonic()
                try:
                    throttle()
                    post_status, post_body = client.move(command)
                    post_ms = (time.monotonic() - post_started) * 1000
                    response = {"status": post_status, "body": post_body}
                except (OSError, http.client.HTTPException) as error:
                    post_ms = (time.monotonic() - post_started) * 1000
                    response = {"status": "unknown_after_transport_error",
                                "body": str(error).replace(token, "[redacted]")[:250]}
            recorder.record(arena, command, policy, response,
                            {"get": round(get_ms, 1), "plan": round(plan_ms, 1),
                             "post": round(post_ms, 1) if post_ms is not None else None,
                             "remainingAtObservation": remaining})
            observed_turns += 1
            leader = next((mouse for mouse in arena.get("mice") or []
                           if mouse.get("id") == explorer.smart.hero_id), None)
            leader_text = (f" | leader {leader['id'][:8]} HP {leader.get('hp')} "
                           f"coins {(leader.get('pocket') or {}).get('coins', 0)} "
                           f"{policy[leader['id']].get('reason')}" if leader else "")
            print(f"Turn {key[1]} | mice {len(arena.get('mice') or [])} | commands {len(command['mice'])} | "
                  f"POST {response['status']} | GET {get_ms:.0f} ms | plan {plan_ms:.1f} ms"
                  f"{leader_text}", flush=True)
            if isinstance(response["status"], int) and response["status"] != 200:
                print("Move error:", error_text(response["body"], token), flush=True)
            if args.max_turns and observed_turns >= args.max_turns:
                break
            time.sleep(max(.1, min(1.2, float(remaining or .4) + .05)))
    except KeyboardInterrupt:
        print("Stopped.", flush=True)
    finally:
        recorder.close()
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
