"""One-mouse collector: bounded routing, threat assessment, and banking decisions.

This module makes decisions from observed arena data only. It never assumes that
unseen cells are free or that a hidden enemy is absent.
"""

from __future__ import annotations

import heapq
import math
import time


DIRS = ((0, -1), (1, 0), (0, 1), (-1, 0))
FACING = {"up": (0, -1), "right": (1, 0), "down": (0, 1), "left": (-1, 0)}
ROUND_TURNS = 900  # Observed test rounds: turns 0..899.


def point(value):
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return int(value[0]), int(value[1])
    return None


def taxi(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def adjacent(a, b):
    return taxi(a, b) == 1


class PlanningTimeout(Exception):
    pass


class SmartMouse:
    def __init__(self):
        self.round_id = None
        self.hero_id = None
        self.birth_turn = None
        self.birth_position = None
        self.goal = None
        self.remembered_coins = {}

    def select(self, arena):
        if arena.get("roundId") != self.round_id:
            self.__init__()
            self.round_id = arena.get("roundId")
        mice = [mouse for mouse in arena.get("mice") or [] if point(mouse.get("position"))]
        if not mice:
            self.hero_id = None
            return None
        chosen = next((mouse for mouse in mice if mouse.get("id") == self.hero_id), None)
        if chosen is None:
            chosen = max(mice, key=lambda mouse: (
                (mouse.get("pocket") or {}).get("coins", 0), mouse.get("hp", 0),
                -mice.index(mouse)))
            self.hero_id = chosen["id"]
            self.birth_turn = arena.get("turnNo", 0)
            self.birth_position = point(chosen["position"])
            self.goal = None
        return chosen

    def _remember_coins(self, arena):
        turn = arena["turnNo"]
        visible = {point(raw) for raw in arena.get("cells") or []}
        current = {point(raw): raw[2] if len(raw) > 2 else 1
                   for raw in arena.get("coins") or [] if point(raw)}
        for cell in list(self.remembered_coins):
            _, last_seen = self.remembered_coins[cell]
            if cell in visible and cell not in current or turn - last_seen > 8:
                del self.remembered_coins[cell]
        for cell, amount in current.items():
            self.remembered_coins[cell] = (amount, turn)

    def _ball_cells(self, arena, walls):
        danger = set()
        for trap in arena.get("traps") or []:
            if trap.get("type") != "ball" or trap.get("active") is False:
                continue
            cell = point(trap.get("position"))
            direction = FACING.get(trap.get("facing"))
            if cell is None:
                continue
            danger.add(cell)
            if direction is None:
                continue
            for _ in range(7):  # six documented steps plus one uncertainty cell
                ahead = (cell[0] + direction[0], cell[1] + direction[1])
                if ahead in walls:
                    direction = (-direction[0], -direction[1])
                    ahead = (cell[0] + direction[0], cell[1] + direction[1])
                cell = ahead
                danger.add(cell)
        return danger

    def _threats(self, arena, mouse):
        if (mouse.get("immunityTurns") or 0) > 0:
            return []
        start = point(mouse["position"])
        result = []
        for enemy in arena.get("enemy") or []:
            epos = point(enemy.get("position"))
            facing = FACING.get(enemy.get("facing"))
            if epos is None or facing is None or (enemy.get("dashCooldown") or 0) > 0:
                continue
            delta = (start[0] - epos[0], start[1] - epos[1])
            if delta[0] * facing[0] + delta[1] * facing[1] < 0:
                continue
            reach = 11 if (enemy.get("pocket") or {}).get("cheese", 0) else 8
            if taxi(epos, start) <= reach + 1:
                result.append(enemy)
        return result

    def _incoming_damage(self, threats, position, facing):
        direction = FACING.get(facing, (0, -1))
        total = 0
        for enemy in threats:
            epos = point(enemy["position"])
            delta = (epos[0] - position[0], epos[1] - position[1])
            side = delta[0] * direction[0] + delta[1] * direction[1]
            total += 20 if side > 0 else 50 if side < 0 else 30
        return total

    def _route_tree(self, start, explorer, occupied, ball_cells, enemies, deadline):
        floors = explorer.floors
        # Mice can pass through teammates. Only the final cell must be distinct.
        hard = explorer.hazards | ball_cells
        enemy_positions = {point(e.get("position")) for e in enemies}
        hard |= {p for p in enemy_positions if p is not None}
        costs = {start: 0.0}
        parents = {}
        heap = [(0.0, start)]
        expanded = 0
        while heap:
            cost, cell = heapq.heappop(heap)
            if cost != costs.get(cell):
                continue
            expanded += 1
            if expanded % 64 == 0 and time.monotonic() > deadline:
                raise PlanningTimeout
            for dx, dy in DIRS:
                nxt = (cell[0] + dx, cell[1] + dy)
                if nxt not in floors or nxt in hard or (cell, nxt) in explorer.blocked_edges:
                    continue
                risk = 0.0
                for epos in enemy_positions:
                    if epos is None:
                        continue
                    distance = taxi(nxt, epos)
                    if distance <= 2:
                        risk += 8.0
                    elif distance <= 9:
                        risk += (10 - distance) * 0.8
                candidate = cost + 1.0 + risk
                if candidate < costs.get(nxt, float("inf")):
                    costs[nxt] = candidate
                    parents[nxt] = cell
                    heapq.heappush(heap, (candidate, nxt))
        return costs, parents

    @staticmethod
    def _path(parents, start, goal):
        if goal == start:
            return []
        if goal not in parents:
            return None
        path = []
        cell = goal
        while cell != start:
            path.append(cell)
            cell = parents[cell]
        path.reverse()
        return path

    def _attack(self, arena, mouse, explorer, occupied, ball_cells, costs, parents):
        if (mouse.get("dashCooldown") or 0) > 0:
            return None
        facing = FACING.get(mouse.get("facing"))
        if facing is None:
            return None
        start = point(mouse["position"])
        boots = 2 if (mouse.get("equipment") or {}).get("boots") else 0
        reach = 8 + boots
        boost_reach = 11 + boots if (mouse.get("pocket") or {}).get("cheese", 0) else reach
        candidates = []
        for enemy in arena.get("enemy") or []:
            if mouse["id"] not in (enemy.get("seenBy") or []):
                continue
            if (enemy.get("immunityTurns") or 0) > 0 or (enemy.get("equipment") or {}).get("armor"):
                continue
            target = point(enemy.get("position"))
            if target is None:
                continue
            stand = (target[0] - facing[0], target[1] - facing[1])
            if stand != start and (stand not in costs or stand in occupied or stand in ball_cells):
                continue
            path = self._path(parents, start, stand)
            if path is None or len(path) > boost_reach:
                continue
            enemy_facing = FACING.get(enemy.get("facing"), (0, -1))
            direction_to_attacker = (stand[0] - target[0], stand[1] - target[1])
            dot = direction_to_attacker[0] * enemy_facing[0] + direction_to_attacker[1] * enemy_facing[1]
            damage = 20 if dot > 0 else 50 if dot < 0 else 30
            enemy_hp = enemy.get("hp") or 100
            safe_followup = (enemy.get("dashCooldown") or 0) > 0 and mouse.get("hp", 0) >= 80
            if enemy_hp > damage and not (safe_followup and enemy_hp <= 2 * damage):
                continue
            if any(cell in explorer.hazards or cell in ball_cells for cell in path):
                continue
            boosted = len(path) > reach
            if boosted and (mouse.get("hp") or 0) < 80:
                continue  # preserve cheese for healing when hurt
            candidates.append((enemy_hp > damage, len(path), -damage, enemy["id"],
                               path + [target], boosted))
        if not candidates:
            return None
        _, _, _, target_id, path, boosted = min(candidates)
        action = {"id": mouse["id"], "target": target_id, "path": [list(cell) for cell in path]}
        if boosted:
            action["boost"] = True
        return action

    def choose(self, arena, mouse, explorer, occupied, deadline_at=None):
        started = time.monotonic()
        budget = min(0.06, max(0.012, float(arena.get("nextTurnIn") or .3) * .14))
        if deadline_at is not None:
            budget = min(budget, max(.002, deadline_at - started))
        deadline = started + budget
        self._remember_coins(arena)
        start = point(mouse["position"])
        hp = mouse.get("hp", 100)
        pocket = mouse.get("pocket") or {}
        carried = pocket.get("coins") or 0
        cheese = pocket.get("cheese") or 0
        equipment = mouse.get("equipment") or {}
        speed = mouse.get("speed") or (7 if equipment.get("boots") else 5)
        capacity = 5 + (2 if equipment.get("belt") else 0)
        size = arena.get("size") or [911, 911]
        center = (int(size[0]) // 2, int(size[1]) // 2)
        remaining_turns = max(0, ROUND_TURNS - arena["turnNo"])
        ball_cells = self._ball_cells(arena, explorer.walls)
        enemies = arena.get("enemy") or []
        threats = self._threats(arena, mouse)
        incoming = self._incoming_damage(threats, start, mouse.get("facing"))
        armor = bool(equipment.get("armor"))
        if armor and threats:
            incoming = max(0, incoming - 50)
        spawn_urgent = (self.birth_position is not None
                        and taxi(start, self.birth_position) <= 3
                        and arena["turnNo"] - self.birth_turn >= 8)

        # Healing resolves before attacks. One cheese is always enough to gain up to 50 HP.
        if cheese and hp < 100 and (hp <= 50 or incoming >= hp or
                                    (hp <= 70 and carried >= 2 and not spawn_urgent)):
            return {"id": mouse["id"], "heal": 1}, {
                "reason": "heal_before_attack" if threats else "heal", "incomingEstimate": incoming}

        if incoming >= hp and threats:
            facing = min(FACING, key=lambda name: self._incoming_damage(threats, start, name))
            reduced = self._incoming_damage(threats, start, facing)
            if reduced < incoming:
                return {"id": mouse["id"], "facing": facing}, {
                    "reason": "turn_to_reduce_hit", "incomingEstimate": incoming, "afterTurnEstimate": reduced}

        try:
            costs, parents = self._route_tree(start, explorer, occupied, ball_cells, enemies, deadline)
        except PlanningTimeout:
            return self._quick_step(arena, mouse, explorer, occupied, ball_cells, center,
                                    "planning_budget")
        if time.monotonic() > deadline:
            return self._quick_step(arena, mouse, explorer, occupied, ball_cells, center,
                                    "planning_budget")

        # Combat is opportunistic: a personally visible, unprotected one-hit kill.
        # A loaded mouse keeps its cargo when the current area is threatened.
        if not carried and hp >= 50 and not threats:
            attack = self._attack(arena, mouse, explorer, occupied, ball_cells, costs, parents)
            if attack:
                return attack, {"reason": "safe_one_hit_attack", "target": attack["target"]}

        return_distance = costs.get(center, taxi(start, center) * 1.8)
        estimated_return = math.ceil(return_distance / max(1, speed)) + max(12, int(return_distance * .08))
        late = remaining_turns <= estimated_return
        return_now = bool(carried and (carried >= capacity or hp <= 50 or late))

        # Score nearby coin piles as packages. The second pile bonus prevents
        # repeatedly abandoning a rich local cluster for a marginally closer pile.
        coins = [(cell, amount) for cell, (amount, seen) in self.remembered_coins.items()
                 if cell in costs and cell != start and seen >= arena["turnNo"] - 8]
        coin_goals = []
        if carried < capacity and not return_now:
            for cell, amount in coins:
                available = min(amount, capacity - carried)
                cluster = sum(min(other_amount, capacity - carried - available)
                              for other, other_amount in coins
                              if other != cell and taxi(cell, other) <= 8)
                score = costs[cell] - 1.5 * available - .6 * cluster
                if cell == self.goal:
                    score -= 2.0
                coin_goals.append((score, cell))
        if coin_goals:
            coin_goals.sort()
            score, coin_goal = coin_goals[0]
            # A distant isolated coin is less useful than progressing toward the exit.
            if score <= 35 or (not carried and costs[coin_goal] <= 80):
                self.goal = coin_goal
                return self._move_to(arena, mouse, explorer, parents, start, coin_goal,
                                     speed, "coin_cluster", ball_cells, occupied)

        if hp <= 50 and cheese == 0 and not late:
            emergency_cheese = [(costs[cell], cell) for raw in arena.get("cheese") or []
                                if (cell := point(raw)) in costs and cell != start and costs[cell] <= 15]
            if emergency_cheese:
                _, goal = min(emergency_cheese)
                self.goal = goal
                return self._move_to(arena, mouse, explorer, parents, start, goal,
                                     speed, "emergency_cheese", ball_cells, occupied)

        if carried and center in costs and center != start:
            self.goal = center
            return self._move_to(arena, mouse, explorer, parents, start, center,
                                 speed, "bank_coins", ball_cells, occupied)

        # A cheese refill or useful equipment is worth a short detour only when
        # it does not postpone an urgent return with cargo.
        if not return_now:
            supplies = []
            if cheese == 0:
                supplies.extend((point(raw), "cheese", 10 if hp <= 70 else 4)
                                for raw in arena.get("cheese") or [])
            if carried < capacity:
                supplies.extend((point(bag.get("position")), "bag", 6)
                                for bag in arena.get("bags") or [] if isinstance(bag, dict))
            for name, value in (("boots", 11), ("armors", 7), ("caps", 5), ("belts", 6)):
                slot = {"armors": "armor", "caps": "cap", "belts": "belt", "boots": "boots"}[name]
                if not equipment.get(slot):
                    supplies.extend((point(raw), name, value) for raw in arena.get(name) or [])
            viable = [(costs[cell] - value, cell, kind) for cell, kind, value in supplies
                      if cell in costs and cell != start and costs[cell] <= 18]
            if viable:
                _, goal, kind = min(viable)
                self.goal = goal
                return self._move_to(arena, mouse, explorer, parents, start, goal,
                                     speed, "supply_" + kind, ball_cells, occupied)

        # The exit may still be outside vision. Choose a safe frontier that makes
        # progress toward the centre while maintaining a known return corridor.
        frontiers = []
        for index, (cell, cost) in enumerate(costs.items()):
            if index % 128 == 0 and time.monotonic() > deadline:
                return self._quick_step(arena, mouse, explorer, occupied, ball_cells, center,
                                        "planning_budget")
            if cell == start:
                continue
            unseen = sum((cell[0] + dx, cell[1] + dy) not in explorer.floors
                         and (cell[0] + dx, cell[1] + dy) not in explorer.walls
                         for dx, dy in DIRS)
            if not unseen:
                continue
            priority = (.35 * cost + (1.1 if carried else .7) * taxi(cell, center)
                        + .8 * explorer.visits[cell] - .8 * unseen)
            frontiers.append((priority, cell))
        if frontiers:
            _, goal = min(frontiers)
            self.goal = goal
            return self._move_to(arena, mouse, explorer, parents, start, goal,
                                 speed, "return_frontier" if carried else "explore_center", ball_cells, occupied)

        return self._quick_step(arena, mouse, explorer, occupied, ball_cells, center,
                                "no_known_frontier")

    def _move_to(self, arena, mouse, explorer, parents, start, goal, speed, reason, ball_cells, occupied):
        path = self._path(parents, start, goal) or []
        segment = path[:max(1, min(7, speed))]
        while segment and segment[-1] in occupied:
            segment.pop()
        # Only the final cell collects loot. Stop at an earlier pile instead of
        # walking over it and losing the pickup opportunity.
        pocket = mouse.get("pocket") or {}
        equipment = mouse.get("equipment") or {}
        capacity = 5 + (2 if equipment.get("belt") else 0)
        urgent_return = reason in ("bank_coins", "return_frontier")
        visible_coins = ({point(raw) for raw in arena.get("coins") or []}
                         if (pocket.get("coins") or 0) < capacity and not urgent_return else set())
        useful_cheese = ({point(raw) for raw in arena.get("cheese") or []}
                         if (pocket.get("cheese") or 0) == 0 and mouse.get("hp", 100) < 90
                         and not urgent_return else set())
        visible_bags = ({point(bag.get("position")) for bag in arena.get("bags") or []
                         if isinstance(bag, dict)}
                        if (pocket.get("coins") or 0) < capacity and not urgent_return else set())
        for i, cell in enumerate(segment[:-1]):
            if cell in visible_coins or cell in useful_cheese or cell in visible_bags:
                segment = segment[:i + 1]
                reason += "_pickup_on_route"
                break
        if segment:
            return {"id": mouse["id"], "path": [list(cell) for cell in segment]}, {
                "reason": reason, "target": list(goal), "steps": len(segment)}
        return self._quick_step(arena, mouse, explorer, occupied, ball_cells,
                                goal, "blocked_goal")

    def _quick_step(self, arena, mouse, explorer, occupied, ball_cells, center, reason):
        start = point(mouse["position"])
        enemies = [point(e.get("position")) for e in arena.get("enemy") or []]
        options = []
        for dx, dy in DIRS:
            cell = (start[0] + dx, start[1] + dy)
            if (cell in explorer.walls or cell in explorer.hazards or cell in ball_cells
                    or cell in occupied or cell in enemies
                    or (start, cell) in explorer.blocked_edges):
                continue
            if cell not in explorer.floors and cell not in explorer.walls:
                unknown_cost = 4
            elif cell in explorer.floors:
                unknown_cost = 0
            else:
                continue
            enemy_cost = sum(max(0, 10 - taxi(cell, p)) * 2 for p in enemies if p)
            options.append((taxi(cell, center) + unknown_cost + enemy_cost
                            + explorer.visits[cell] * .6, cell))
        if options:
            _, cell = min(options)
            return {"id": mouse["id"], "path": [list(cell)]}, {
                "reason": reason, "target": list(cell), "steps": 1}
        return None, {"reason": "wait_no_safe_step", "target": list(start)}
