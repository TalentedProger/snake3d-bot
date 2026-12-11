"""Independent, measurable fruit policy for the third team snake."""

import heapq
import time
from collections import deque
from itertools import permutations


STEPS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
HISTORY = 120
LOOP_WINDOW = 60
LOCAL_NODES = 650
LOCAL_DEPTH = 24


def distance(a, b):
    return sum(abs(x - y) for x, y in zip(a, b))


def neighbors(cell, size):
    for step in STEPS:
        next_cell = tuple(a + b for a, b in zip(cell, step))
        if all(0 <= v < bound for v, bound in zip(next_cell, size)):
            yield next_cell


def third_snake(state):
    return state["snakes"][2] if len(state.get("snakes", ())) >= 3 else None


def observe_third(state, memory, previous=None):
    """Keep the third snake's route memory across full plans and fallbacks."""
    snake = third_snake(state)
    if snake is None:
        return None
    key = (snake["id"], snake.get("deathCount", 0))
    turn = state["turn"]
    record = memory.get("_third_policy")
    if (record is None or record["key"] != key or turn < record["turn"] or
            turn > record["turn"] + 1):
        record = {"key": key, "turn": turn - 1, "history": deque(maxlen=HISTORY),
                  "goal": None, "eta": None, "reason": "new_round", "stalled_ticks": 0,
                  "last_harvest_turn": turn, "pickups": 0, "visible_points": 0,
                  "last_pickup": None, "loop": False, "candidate_meta": {}}
        memory["_third_policy"] = record
    if record["turn"] == turn:
        return record
    if not snake.get("geometry") or snake.get("status") != "alive":
        record["turn"] = turn
        return record
    head = tuple(snake["geometry"][0])
    old_head = record["history"][-1][1] if record["history"] else None
    if record["goal"] is not None and old_head is not None:
        if distance(head, record["goal"]) < distance(old_head, record["goal"]):
            record["stalled_ticks"] = 0
        else:
            record["stalled_ticks"] += 1
    pickup = None
    grew = False
    if previous is not None and previous.get("turn") == turn - 1:
        old_snake = third_snake(previous)
        if old_snake and old_snake["id"] == snake["id"] and old_snake["status"] == "alive":
            pickup = next((f for f in previous["food"] if tuple(f["c"]) == head), None)
            grew = len(snake["geometry"]) > len(old_snake["geometry"])
    if pickup is not None or grew:
        record["pickups"] += 1
        record["visible_points"] += pickup["points"] if pickup is not None else 0
        record["last_harvest_turn"] = turn
        record["last_pickup"] = {"cell": head,
                                 "points_visible": pickup["points"] if pickup is not None else None,
                                 "source": "visible_food" if pickup is not None else "body_growth",
                                 "turn": turn}
        record["stalled_ticks"] = 0
        if head == record["goal"]:
            record["goal"] = None
    else:
        record["last_pickup"] = None
    record["history"].append((turn, head))
    recent = [cell for _, cell in list(record["history"])[-LOOP_WINDOW:]]
    record["loop"] = (len(recent) >= 40 and len(set(recent)) < .75 * len(recent)
                      and turn - record["last_harvest_turn"] >= 15)
    record["turn"] = turn
    return record


def recent_visit(record, cell):
    for turn, seen in reversed(record["history"]):
        if seen == cell:
            return record["turn"] - turn
    return None


def fruit_rate(goal, points, steps, rivals, record):
    """Expected nominal points per travel tick, with a conservative race estimate."""
    enemy_eta = min((distance(enemy["geometry"][0], goal) for enemy in rivals
                     if enemy.get("status") == "alive" and enemy.get("geometry")),
                    default=float("inf"))
    race = 1.0 if steps + 1 < enemy_eta else .5 if steps <= enemy_eta + 1 else .2
    rate = points * race / max(1, steps)
    if goal == record["goal"] and record["stalled_ticks"] < 8:
        rate *= 1.12
    elif goal == record["goal"] and record["stalled_ticks"] >= 8:
        rate *= .55
    age = recent_visit(record, goal)
    if age is not None and age < 60:
        rate *= .75
    return rate


def clear_axis_path(a, b, obstacles):
    axes = tuple(i for i in range(3) if a[i] != b[i])
    for order in permutations(axes):
        point = list(a)
        for axis in order:
            step = 1 if b[axis] > point[axis] else -1
            while point[axis] != b[axis]:
                point[axis] += step
                if tuple(point) in obstacles:
                    break
            else:
                continue
            break
        else:
            return True
    return False


def third_options(state, snake, record, blocked, danger, food, suspicious,
                  safety, stop_at=None):
    """Generate third-snake options with measured path lengths and loop escape."""
    head = tuple(snake["geometry"][0])
    size = state["mapSize"]
    legal = safety.get(snake["id"], {})
    if not legal:
        velocity = snake.get("direction", snake.get("oldDirection", [0, 0, 0]))
        forced = tuple(a + b for a, b in zip(head, velocity))
        return [(forced, None, (0, 0, 0), (), 0)]
    recent = [cell for _, cell in list(record["history"])[-LOOP_WINDOW:]]
    recent_set = set(recent)
    anchor = tuple(round(sum(c[i] for c in recent) / len(recent)) for i in range(3))
    candidates = []
    metadata = {}
    for first, depth in legal.items():
        if stop_at is not None and time.monotonic() >= stop_at:
            break
        free = sum(n not in blocked for n in neighbors(first, size))
        safe = (int(first not in danger), int(depth >= 4), int(first not in suspicious))
        age = recent_visit(record, first)
        novelty = 3 if age is None else min(3, age / 20)
        outward = distance(first, anchor) if record["loop"] else 0
        explore = free + novelty + outward * 2
        candidates.append((first, None, safe, (), explore))
        metadata[first, None] = {"eta": None, "reason": "escape_loop" if record["loop"] else "explore"}
        queue = deque([(first, 1)])
        seen = {first}
        count = 0
        while queue and count < LOCAL_NODES:
            if count % 32 == 0 and stop_at is not None and time.monotonic() >= stop_at:
                break
            cell, steps = queue.popleft()
            count += 1
            if cell in food:
                rate = fruit_rate(cell, food[cell], steps, state["enemies"], record)
                if record["loop"] and cell in recent_set and steps > 1:
                    rate *= .55
                candidates.append((first, cell, safe, ((cell, rate),), explore))
                metadata[first, cell] = {"eta": steps, "reason": "reachable_fruit",
                                         "rate": round(rate, 3)}
            if steps >= LOCAL_DEPTH:
                continue
            for next_cell in neighbors(cell, size):
                if next_cell not in blocked and next_cell not in seen:
                    seen.add(next_cell)
                    queue.append((next_cell, steps + 1))
        # A clear axis route retains distant targets without an expensive global BFS.
        distant = heapq.nlargest(6, food, key=lambda cell: food[cell] /
                                (distance(head, cell) + 1))
        for goal in distant:
            if stop_at is not None and time.monotonic() >= stop_at:
                break
            if any(c[0] == first and c[1] == goal for c in candidates):
                continue
            if distance(first, goal) >= distance(head, goal):
                continue
            if not clear_axis_path(first, goal, blocked):
                continue
            steps = 1 + distance(first, goal)
            rate = fruit_rate(goal, food[goal], steps, state["enemies"], record)
            candidates.append((first, goal, safe, ((goal, rate),), explore))
            metadata[first, goal] = {"eta": steps, "reason": "clear_distant_fruit",
                                     "rate": round(rate, 3)}
    record["candidate_meta"] = metadata
    if not candidates:
        first = max(legal, key=legal.get)
        candidates.append((first, None, (1, int(legal[first] >= 4), 1), (), 0))
    return candidates


def commit_choice(record, cell, goal):
    detail = record.get("candidate_meta", {}).get((cell, goal), {})
    if goal != record.get("goal"):
        record["stalled_ticks"] = 0
    record["goal"] = goal
    record["eta"] = detail.get("eta")
    record["reason"] = detail.get("reason", "fallback")
    record["expected_rate"] = detail.get("rate")


def fallback_value(state, snake, record, cell, food):
    """Cheap target-aware tie breaker for a deadline-constrained move."""
    goal = record.get("goal") if record else None
    if goal is not None and goal not in food:
        goal = None
    if goal is None and food:
        head = tuple(snake["geometry"][0])
        goal = max(food, key=lambda target: food[target] /
                   (distance(head, target) + 1))
    progress = -distance(cell, goal) if goal is not None else 0
    if record is None:
        return progress, 0
    age = recent_visit(record, cell)
    novelty = 120 if age is None else min(120, age)
    if record.get("loop"):
        recent = [c for _, c in list(record["history"])[-LOOP_WINDOW:]]
        anchor = tuple(round(sum(c[i] for c in recent) / len(recent)) for i in range(3))
        return novelty, distance(cell, anchor), progress
    return progress, novelty
