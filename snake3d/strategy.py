"""Выбор команд на один тик. Запуск на снимке: python snake3d/strategy.py"""

import json
import heapq
import time
from collections import deque
from itertools import permutations, product
from pathlib import Path

from third_snake import (commit_choice, fallback_value, observe_third,
                         third_options, third_snake)


STEPS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
SEARCH_DEPTH = 14
CLUSTER_RADIUS = 8
PLAN_FRUITS = 4
SAFETY_HORIZON = 6


class PlanningDeadline(Exception):
    """The prepared safe command should be sent instead of further searching."""


def check_deadline(stop_at):
    if stop_at is not None and time.monotonic() >= stop_at:
        raise PlanningDeadline


def clear_shortcut(a, b, obstacles):
    axes = tuple(i for i in range(3) if a[i] != b[i])
    for order in permutations(axes):
        x = list(a)
        for axis in order:
            step = 1 if b[axis] > x[axis] else -1
            for value in range(x[axis]+step, b[axis]+step, step):
                x[axis] = value
                if tuple(x) in obstacles:
                    break
            else:
                continue
            break
        else:
            return True
    return False


class HarvestPlanner:
    """Короткие цепочки сбора в видимой части поля, общие для трёх змеек."""

    def __init__(self, food, obstacles, rival_distance, stop_at=None):
        self.food = food
        self.obstacles = obstacles
        self.rivals = rival_distance
        self.nearby = {c: [] for c in food}
        buckets = {}
        for index, cell in enumerate(food):
            if index % 16 == 0:
                check_deadline(stop_at)
            box = tuple(v // CLUSTER_RADIUS for v in cell)
            for dx, dy, dz in product((-1, 0, 1), repeat=3):
                other_box = box[0]+dx, box[1]+dy, box[2]+dz
                for other in buckets.get(other_box, ()):
                    length = distance(cell, other)
                    if length <= CLUSTER_RADIUS:
                        self.nearby[cell].append((other, length))
                        self.nearby[other].append((cell, length))
            buckets.setdefault(box, []).append(cell)
        self.links = {}
        self.plans = {}

    def clear_link(self, a, b):
        key = tuple(sorted((a, b)))
        if key not in self.links:
            self.links[key] = clear_shortcut(a, b, self.obstacles)
        return self.links[key]

    def reward(self, cell, arrival):
        race = self.rivals[cell]
        chance = 1 if arrival < race else 0.5 if arrival == race else 0.3
        return self.food[cell] * chance / (2 + arrival)

    def plan(self, goal, arrival, stop_at=None):
        check_deadline(stop_at)
        key = goal, arrival
        if key in self.plans:
            return self.plans[key]
        value = self.reward(goal, arrival)
        best = (value, arrival, ((goal, value),))
        beam = [best]
        for _ in range(PLAN_FRUITS - 1):
            extended = []
            for score, elapsed, route in beam:
                check_deadline(stop_at)
                last = route[-1][0]
                for other, steps in self.nearby[last]:
                    if any(c == other for c, _ in route) or not self.clear_link(last, other):
                        continue
                    gain = self.reward(other, elapsed + steps) * 0.85 ** len(route)
                    extended.append((score + gain, elapsed + steps, route + ((other, gain),)))
            if not extended:
                break
            beam = heapq.nlargest(4, extended, key=lambda p: p[0])
            best = max(best, beam[0], key=lambda p: p[0])
        self.plans[key] = best[2]
        return best[2]


def neighbors(cell, size):
    x, y, z = cell
    for dx, dy, dz in STEPS:
        a, b, c = x + dx, y + dy, z + dz
        if 0 <= a < size[0] and 0 <= b < size[1] and 0 <= c < size[2]:
            yield a, b, c


def distance(a, b):
    return abs(a[0]-b[0]) + abs(a[1]-b[1]) + abs(a[2]-b[2])


def current_direction(snake):
    return snake.get("direction", snake["oldDirection"])


def continuation_depth(snake, first, size, obstacles, food=(), depth=SAFETY_HORIZON,
                       stop_at=None, beam_width=32):
    """Reachable ticks after a first move while the snake's own tail moves.

    Other snakes and fences stay blocked; visible food grows the body once.
    The bounded beam and deadline keep this check suitable for a live tick.
    """
    body = tuple(map(tuple, snake["geometry"]))
    if not body:
        return 0
    food = frozenset(food)
    obstacles = set(obstacles)
    frontier = [(body, frozenset())]
    reached = 0
    for tick in range(depth):
        if stop_at is not None and time.monotonic() >= stop_at:
            break
        next_states = {}
        for index, (current_body, eaten) in enumerate(frontier):
            if index % 8 == 0 and stop_at is not None and time.monotonic() >= stop_at:
                return reached
            head = current_body[0]
            destinations = (first,) if tick == 0 else neighbors(head, size)
            for cell in destinations:
                cell = tuple(cell)
                if (cell in obstacles or
                        any(v < 0 or v >= n for v, n in zip(cell, size))):
                    continue
                grows = cell in food and cell not in eaten
                # The tail vacates on a non-growing move. A growing move keeps it.
                occupied = current_body if grows else current_body[:-1]
                if cell in occupied or (len(current_body) > 1 and cell == current_body[1]):
                    continue
                new_body = (cell, *occupied)
                new_eaten = eaten | {cell} if grows else eaten
                next_states[(new_body, new_eaten)] = None
        if not next_states:
            break
        reached = tick + 1
        if reached == depth:
            break
        # Preserve a variety of heads, then prefer routes with several exits.
        ranked = sorted(next_states, key=lambda item: sum(
            n not in obstacles and n not in item[0][:-1]
            for n in neighbors(item[0][0], size)), reverse=True)
        frontier = []
        per_head = {}
        for item in ranked:
            head = item[0][0]
            if per_head.get(head, 0) >= 2:
                continue
            frontier.append(item)
            per_head[head] = per_head.get(head, 0) + 1
            if len(frontier) == beam_width:
                break
    return reached


def fast_safe_moves(state, stop_at=None, depth=SAFETY_HORIZON, memory=None):
    """Cheap complete command prepared before the full harvest search."""
    snakes = [s for s in state["snakes"] if s["status"] == "alive" and s["geometry"]]
    enemies = [s for s in state["enemies"] if s["status"] == "alive" and s["geometry"]]
    size = state["mapSize"]
    fences = {tuple(c) for c in state["fences"]}
    bodies = [{tuple(c) for c in s["geometry"]} for s in snakes]
    others = {tuple(c) for s in enemies for c in s["geometry"]}
    danger = {n for s in enemies for n in neighbors(s["geometry"][0], size)}
    food = {tuple(f["c"]): f["points"] for f in state["food"] if f["points"] > 0}
    growth_food = {tuple(f["c"]) for f in state["food"]}
    third = third_snake(state)
    third_record = (memory or {}).get("_third_policy")
    safety = {}
    blocked_by_snake = []
    for i, snake in enumerate(snakes):
        head = tuple(snake["geometry"][0])
        blocked = fences | others | set().union(*(b for j, b in enumerate(bodies) if i != j))
        blocked_by_snake.append(blocked)
        body = tuple(map(tuple, snake["geometry"]))
        scores = {cell: 1 for cell in neighbors(head, size)
                  if cell not in blocked and cell not in
                  (body if cell in growth_food else body[:-1]) and
                  (len(body) < 2 or cell != body[1])}
        safety[snake["id"]] = scores
    # Every snake now has an immediate legal move even if the search budget ends.
    for snake, blocked in zip(snakes, blocked_by_snake):
        scores = safety[snake["id"]]
        for cell in scores:
            if stop_at is not None and time.monotonic() >= stop_at:
                break
            scores[cell] = max(1, continuation_depth(snake, cell, size, blocked, growth_food,
                                                     depth=depth, stop_at=stop_at))
    choices = []
    third_keys = {}
    for snake, blocked in zip(snakes, blocked_by_snake):
        head = tuple(snake["geometry"][0])
        scores = safety[snake["id"]]
        if third is not None and snake["id"] == third["id"]:
            third_keys = {cell: fallback_value(state, snake, third_record, cell, food)
                          for cell in scores}
        order = sorted(scores, key=lambda cell: (
            cell not in danger, scores[cell] == depth, scores[cell],
            food.get(cell, 0),
            third_keys[cell] if third is not None and snake["id"] == third["id"] else (0, 0),
            sum(n not in blocked for n in neighbors(cell, size)),
            tuple(a-b for a, b in zip(cell, head)) == tuple(current_direction(snake))),
            reverse=True)
        if not order:
            velocity = tuple(current_direction(snake))
            order = [tuple(a+b for a, b in zip(head, velocity))]
        choices.append(order)
    # Joint assignment avoids giving the third snake only leftover destinations.
    selected = []
    def fallback_rank(team):
        return (len(set(team)), sum(c not in danger for c in team),
                sum(safety[s["id"]].get(c, 0) >= depth for s, c in zip(snakes, team)),
                sum(safety[s["id"]].get(c, 0) for s, c in zip(snakes, team)),
                sum(food.get(c, 0) for c in team),
                sum((third_keys.get(c, (0, 0))[0]
                     if third is not None and s["id"] == third["id"] else food.get(c, 0))
                    for s, c in zip(snakes, team)))
    team = max(product(*choices), key=fallback_rank)
    for snake, cell in zip(snakes, team):
        direction = tuple(a-b for a, b in zip(cell, snake["geometry"][0]))
        if any(direction):
            selected.append({"id": snake["id"], "direction": list(direction)})
    return {"snakes": selected}, safety


def quick_targets(head, starts, size, blocked, food, previous, stop_at=None):
    """Несколько проверенных путей до начала затратного поиска по всей окрестности."""
    if not starts:
        return []
    def priority(goal):
        length = max(1, distance(head, goal))
        return food[goal] / length * (1.15 if goal == previous else 1)

    targets = heapq.nlargest(5, food, key=priority)
    if food:
        nearest = min(food, key=lambda g: distance(head, g))
        if nearest not in targets:
            targets.append(nearest)
    paths = []
    for goal in targets:
        check_deadline(stop_at)
        # У одного плода бывает несколько равноценных подходов. Оставляем
        # их все, чтобы выбор безопасной оси не лишал змейку цели.
        length = distance(head, goal)
        direct = [(cell, goal, length) for cell in starts
                  if distance(cell, goal) < length and clear_shortcut(cell, goal, blocked)]
        if direct:
            paths.extend(direct)
            continue
        found = route_to(goal, size, blocked, starts, stop_at=stop_at, expansions=96)
        if found:
            first, length = found
            paths.append((first, goal, length))
    return paths


def emergency_moves(state, horizon=4, force=False, memory=None):
    """Проверка движения по инерции без расчёта еды и поиска путей."""
    snakes = [s for s in state["snakes"] if s["status"] == "alive" and s["geometry"]]
    enemies = [s for s in state["enemies"] if s["status"] == "alive" and s["geometry"]]
    size = state["mapSize"]
    blocked = set(map(tuple, state["fences"]))
    blocked.update(tuple(c) for s in snakes + enemies for c in s["geometry"])
    danger = {n for s in enemies for n in neighbors(s["geometry"][0], size)}
    currents = [tuple(current_direction(s)) for s in snakes]

    def trace(head, direction):
        track = []
        cell = tuple(head)
        for _ in range(4):
            cell = tuple(a+b for a,b in zip(cell, direction))
            if any(direction) and (cell in blocked or
                                   any(v < 0 or v >= n for v,n in zip(cell,size))):
                break
            track.append(cell)
        return track

    def survival(tracks):
        # Выбираем команды совместно: голова может встретить и след другой змейки.
        alive = set(range(len(tracks)))
        trail = set()
        counts = []
        for tick in range(4):
            cells = {i: tracks[i][tick] for i in alive if len(tracks[i]) > tick}
            positions = list(cells.values())
            alive = {i for i,c in cells.items() if positions.count(c) == 1
                     and (c not in trail or (tick and c == tracks[i][tick-1]))
                     and (tick or c not in danger)}
            trail.update(positions)
            counts.append(len(alive))
        return tuple(counts)

    direct = [trace(s["geometry"][0], v) for s,v in zip(snakes,currents)]
    if not force and survival(direct)[:horizon] == (len(snakes),) * horizon:
        return None
    food = {tuple(f["c"]): f["points"] for f in state["food"] if f["points"] > 0}
    candidates = []
    benefit = []
    for snake, current in zip(snakes, currents):
        dirs = STEPS if any(current) else ((0,0,0), *STEPS)
        choices = [(v, trace(snake["geometry"][0], v)) for v in dirs]
        candidates.append([c for c in choices if c[1]] or [(current, [])])
        head = snake["geometry"][0]
        # Даже во время спасения одной змейки остальные могут идти к еде.
        record = (memory or {}).get(snake["id"], {})
        if record.get("turn") != state.get("turn",0)-1 or record.get("deaths") != snake.get("deathCount"):
            record = {}
        starts = [track[0] for v,track in candidates[-1] if any(v) and track]
        eligible = food
        if horizon > 1:
            # При задержке связь не гарантирует поворот у края. Плод в таком
            # слое всё ещё доступен, если мы уже в слое и едем вдоль стены.
            eligible = {g:value for g,value in food.items()
                        if all(not (x < h and x < 3 or x > h and x >= n-3)
                               for x,h,n in zip(g, head, size))}
        paths = quick_targets(head, starts, size, blocked, eligible, record.get("goal"))
        scores = {}
        for v,track in candidates[-1]:
            cell = track[0] if track else tuple(head)
            visits = record.get("recent", ()).count(cell)
            scores[v] = max(((food[g]/n * (1.15 if g == record.get("goal") else 1)
                              / (1+visits), g) for first,g,n in paths if first == cell),
                            default=(0, None))
        benefit.append(scores)

    def rank(team):
        counts = survival([track for _,track in team])
        # При своевременных ответах разрешаем немедленный сбор на краю,
        # если после роста головы имеют разные свободные выходы.
        credit = 0
        if horizon == 1 and counts[0] == len(team):
            landed = {track[0] for _, track in team}
            exits = [{n for n in neighbors(track[0], size)
                      if n not in blocked and n not in landed and n not in danger}
                     for _, track in team]
            if escape_capacity(exits) == len(team):
                credit = sum(len(track) == 1 and track[0] in edible and
                             any(not 0 <= a+b < n for a,b,n in zip(track[0],v,size))
                             for v,track in team)
        priority = (counts[0], counts[1]+credit) if horizon == 1 else counts
        values = {}
        for i,(v,_) in enumerate(team):
            gain, goal = benefit[i][v]
            values[goal] = max(values.get(goal,0), gain)
        clearance = sum(min((min(4, x, n-1-x) for x,n in zip(track[-1],size) if n>1),default=0)
                        for _,track in team if track)
        return priority, sum(values.values()), counts, clearance, sum(
            v == old for (v,_),old in zip(team,currents))

    edible = food
    best = max(product(*candidates), key=rank)
    if memory is not None:
        for i,(snake,(v,_)) in enumerate(zip(snakes,best)):
            record = observe(memory, snake, state.get("turn",0))
            goal = benefit[i][v][1]
            record.update(goal=goal, route=[goal] if goal else [])
    return {"snakes": [{"id": s["id"], "direction": list(v)}
                       for s,(v,_) in zip(snakes,best) if any(v)]}


def room(start, size, blocked, limit, stop_at=None):
    seen = {start}
    frontier = deque([start])
    while frontier and len(seen) < limit:
        check_deadline(stop_at)
        for cell in neighbors(frontier.popleft(), size):
            if cell not in seen and cell not in blocked:
                seen.add(cell)
                frontier.append(cell)
    return len(seen) >= limit


def route_to(goal, size, blocked, starts, stop_at=None, expansions=600):
    """A* до выбранной цели с ограничением работы на один тик."""
    frontier = []
    costs = {}
    for cell in starts:
        remaining = distance(cell, goal)
        heapq.heappush(frontier, (1 + remaining, remaining, cell, cell))
        costs[cell] = 1
    for iteration in range(expansions):
        if not frontier or (iteration % 32 == 0 and stop_at is not None and time.monotonic() >= stop_at):
            break
        estimate, remaining, cell, first = heapq.heappop(frontier)
        length = estimate - remaining
        if costs[cell] != length:
            continue
        if cell == goal:
            return first, length
        for nxt in neighbors(cell, size):
            if nxt in blocked or costs.get(nxt, float("inf")) <= length + 1:
                continue
            costs[nxt] = length + 1
            remain = distance(nxt, goal)
            heapq.heappush(frontier, (length + 1 + remain, remain, nxt, first))
    return None


def options(snake, size, blocked, danger, food, suspicious, planner, recent, previous, stop_at):
    head = tuple(snake["geometry"][0])
    visited = {head}
    queue = deque()
    choices = []
    steps = {}
    reached = set()
    for cell in neighbors(head, size):
        check_deadline(stop_at)
        if cell in blocked:
            continue
        exits = sum(n not in blocked and n != head for n in neighbors(cell, size))
        # Сначала избегаем возможного столкновения и тупика, затем ищем очки.
        space = room(cell, size, blocked, min(64, len(snake["geometry"]) + 4), stop_at)
        safety = (int(cell not in danger), int(exits > 0 and space), int(cell not in suspicious))
        choices.append((cell, None, safety, (), exits))
        steps[cell] = safety, exits
        queue.append((cell, cell, 1, safety, exits))
        visited.add(cell)

    # Безопасные первые шаги первыми разрешают ничью двух кратчайших путей.
    direct_paths = quick_targets(head, steps, size, blocked, food, previous, stop_at)
    for first, goal, length in direct_paths:
        safety, exits = steps[first]
        choices.append((first, goal, safety, planner.plan(goal, length, stop_at), exits))
        reached.add(goal)
    depth = 8 if len(reached) >= 3 else SEARCH_DEPTH
    queue = deque(sorted(queue, key=lambda item: item[3:], reverse=True))
    while queue:
        check_deadline(stop_at)
        cell, first, length, safety, exits = queue.popleft()
        if cell in food:
            reached.add(cell)
            choices.append((first, cell, safety, planner.plan(cell, length, stop_at), exits))
        if length == depth:
            continue
        for nxt in neighbors(cell, size):
            if nxt not in blocked and nxt not in visited:
                visited.add(nxt)
                queue.append((nxt, first, length + 1, safety, exits))
    def area_priority(goal):
        nearby_values = (food[cell] / (1 + steps / 4) for cell, steps in planner.nearby[goal])
        area_value = food[goal] + sum(heapq.nlargest(3, nearby_values))
        return goal == previous, area_value / (8 + distance(head, goal)), goal

    distant = sorted(food.keys() - reached, key=area_priority, reverse=True)[:4]
    if steps:
        safest = max(safety for safety, _ in steps.values())
        starts = [c for c, (safety, _) in steps.items() if safety == safest]
        for goal in distant:
            check_deadline(stop_at)
            route = route_to(goal, size, blocked, starts, stop_at)
            if route:
                first, length = route
                safety, exits = steps[first]
                choices.append((first, goal, safety, planner.plan(goal, length, stop_at), exits))
    if not choices:
        velocity = current_direction(snake)
        forced = tuple(x + v for x, v in zip(head, velocity))
        return [(forced, None, (0, 0, 0), (), 0)]
    if not any(current_direction(snake)) and all(not c[2][0] or not c[2][1] for c in choices):
        choices.append((head, None, (int(head not in danger), 1, 1), (), 0))
    adjusted = []
    for cell, goal, safety, route, exits in choices:
        visits = recent.count(cell)
        weight = (1.15 if goal is not None and goal == previous else 1) / (1 + visits)
        # При равной выгоде исследуем новые клетки. Даже без еды в зоне
        # видимости змейка получает направление для выхода из прежней области.
        explore = exits + 8 / (1 + visits)
        adjusted.append((cell, goal, safety, tuple((c, gain * weight) for c, gain in route), explore))
    return adjusted


def escape_capacity(exits):
    """Максимальное число змеек, которым можно назначить разные выходы."""
    assigned = {}

    def reserve(i, seen):
        for cell in exits[i]:
            if cell in seen:
                continue
            seen.add(cell)
            if cell not in assigned or reserve(assigned[cell], seen):
                assigned[cell] = i
                return True
        return False

    return sum(reserve(i, set()) for i in range(len(exits)))


def observe(memory, snake, turn):
    record = memory.get(snake["id"])
    if (record is not None and record.get("turn") == turn and
            record.get("deaths") == snake.get("deathCount")):
        return record
    if record is None or record["turn"] != turn-1 or record["deaths"] != snake.get("deathCount"):
        record = {"recent": deque(maxlen=16), "goal": None, "deaths": snake.get("deathCount")}
        memory[snake["id"]] = record
    record["turn"] = turn
    record["recent"].append(tuple(snake["geometry"][0]))
    return record


def choose_moves(state, memory=None, stop_at=None, allow_edge=True, safety=None):
    if memory is None:
        memory = {}
    if stop_at is not None and time.monotonic() >= stop_at:
        raise PlanningDeadline
    third = third_snake(state)
    third_record = observe_third(state, memory)
    if safety is None:
        safety = {}
    if third is not None and third.get("status") == "alive" and third["id"] not in safety:
        _, prepared = fast_safe_moves(state, stop_at=stop_at, memory=memory)
        safety.update(prepared)
    size = state["mapSize"]
    snakes = [s for s in state["snakes"] if s["status"] == "alive" and s["geometry"]]
    enemies = [s for s in state["enemies"] if s["status"] == "alive" and s["geometry"]]
    blocked = {tuple(c) for c in state["fences"]}
    blocked.update(tuple(c) for s in snakes + enemies for c in s["geometry"])
    danger = {n for s in enemies for n in neighbors(s["geometry"][0], size) if n not in blocked}
    # Через два тика здесь может оказаться голова или следующее за ней тело.
    danger_next = danger | {n for cell in danger for n in neighbors(cell, size)}
    food = {tuple(f["c"]): f["points"] for f in state["food"] if f["points"] > 0}
    growth_food = {tuple(f["c"]) for f in state["food"]}
    suspicious = {tuple(c) for c in state.get("specialFood", {}).get("suspicious", [])}
    rival_distance = {goal: min((distance(s["geometry"][0], goal) for s in enemies),
                                default=float("inf")) for goal in food}
    candidates = []
    planner = HarvestPlanner(food, blocked | suspicious, rival_distance, stop_at)
    for index, snake in enumerate(snakes):
        if stop_at is not None and time.monotonic() >= stop_at:
            raise PlanningDeadline
        record = observe(memory, snake, state.get("turn", 0))
        slice_end = stop_at
        if stop_at is not None:
            now = time.monotonic()
            slice_end = now + (stop_at-now) / (len(snakes)-index)
        if third is not None and snake["id"] == third["id"]:
            candidates.append(third_options(state, snake, third_record, blocked,
                                            danger, food, suspicious, safety, slice_end))
        else:
            candidates.append(options(snake, size, blocked, danger, food, suspicious,
                                      planner, record["recent"], record["goal"], slice_end))

    future = []
    for i, snake in enumerate(snakes):
        scores = safety.get(snake["id"])
        if scores is None:
            other_bodies = {tuple(c) for s in snakes + enemies if s is not snake
                            for c in s["geometry"]}
            obstacles = {tuple(c) for c in state["fences"]} | other_bodies
            scores = {cell: continuation_depth(snake, cell, size, obstacles, growth_food,
                                               stop_at=stop_at)
                      for cell in {choice[0] for choice in candidates[i]}}
        future.append(scores)

    escape_cache = {}
    heads = [tuple(s["geometry"][0]) for s in snakes]
    edge_entries = set()
    if allow_edge:
        for i, group in enumerate(candidates):
            for cell, goal, safety, _, _ in group:
                if goal is None or not all(safety):
                    continue
                if all(0 <= 2*x-h < n for x,h,n in zip(cell, heads[i], size)):
                    continue
                # Последние 1–3 клетки до углового плода можно пройти вдоль стены.
                length = distance(cell, goal)
                if length <= 3 and sum(a != b for a,b in zip(cell,goal)) <= 1:
                    if not length or planner.clear_link(cell, goal):
                        edge_entries.add((i,cell,goal))
    def next_tick_safety(cells):
        if cells not in escape_cache:
            occupied = set(cells)
            exits = [{n for n in neighbors(c, size) if n not in blocked and n not in occupied}
                     for c in cells]
            uncontested = [choices - danger_next for choices in exits]
            # Проверяем инерцию всей команды на случай нескольких пропущенных команд.
            directions = [tuple(x-y for x,y in zip(c,h)) for c,h in zip(cells,heads)]
            positions = cells
            trail = set(occupied)
            safe = [True] * len(cells)
            survivors = []
            for _ in range(3):
                future = [tuple(x+v for x,v in zip(c,d)) for c,d in zip(positions,directions)]
                for i, cell in enumerate(future):
                    if any(directions[i]):
                        safe[i] &= (all(0 <= x < n for x,n in zip(cell,size))
                                    and cell not in blocked and cell not in trail
                                    and future.count(cell) == 1)
                survivors.append(sum(safe))
                trail.update(future)
                positions = future
            escape_cache[cells] = (escape_capacity(exits), escape_capacity(uncontested), *survivors)
        return escape_cache[cells]

    def rank(team):
        cells = tuple(c[0] for c in team)
        # За одну цель засчитываем лучшую оценку один раз.
        rewards = {}
        for _, _, _, route, _ in team:
            for cell, value in route:
                rewards[cell] = max(rewards.get(cell, 0), value)
        escapes, uncontested, coast2, coast3, coast4 = next_tick_safety(cells)
        # На надёжном тике разрешаем взять граничный плод с поворотом
        # следующим ходом. За пределами такой клетки сохраняем запас инерции.
        coast_credit = 0
        if allow_edge and uncontested == len(team):
            for i, choice in enumerate(team):
                if (i,choice[0],choice[1]) in edge_entries:
                    coast_credit += 1
        reserve = (coast2 + coast_credit,) if allow_edge else (coast2, coast3, coast4)
        future_depths = [future[i].get(c[0], 0) for i, c in enumerate(team)]
        loop_priority = 0
        if third is not None and third_record is not None and third_record.get("loop"):
            third_index = next((i for i, snake in enumerate(snakes)
                                if snake["id"] == third["id"]), None)
            if third_index is not None:
                third_choice = team[third_index]
                loop_priority = third_choice[4] + 2 * sum(value for _, value in third_choice[3])
        return (len(set(cells)), sum(c[2][0] for c in team),
                sum(d >= SAFETY_HORIZON for d in future_depths),
                min(future_depths, default=SAFETY_HORIZON),
                sum(future_depths), escapes, uncontested,
                sum(c[2][1] for c in team), sum(c[2][2] for c in team), loop_priority, reserve,
                sum(rewards.values()), coast3, coast4,
                sum(c[4] for c in team))

    # Ограничиваем число комбинаций для проверки за один тик.
    for i, group in enumerate(candidates):
        by_step = {}
        for choice in sorted(group, key=lambda c: sum(v for _, v in c[3]), reverse=True):
            bucket = by_step.setdefault(choice[0], [])
            if (len(bucket) < len(snakes) or choice[1] is None) and all(c[1] != choice[1] for c in bucket):
                bucket.append(choice)
        candidates[i] = [c for bucket in by_step.values() for c in bucket]
    best = None
    best_rank = None
    for iteration, team in enumerate(product(*candidates)):
        if iteration % 16 == 0 and stop_at is not None and time.monotonic() >= stop_at:
            raise PlanningDeadline
        score = rank(team)
        if best_rank is None or score > best_rank:
            best, best_rank = team, score
    if best is None:
        raise PlanningDeadline
    commands = []
    for snake, (cell, goal, _, route, _) in zip(snakes, best):
        memory[snake["id"]]["goal"] = goal
        memory[snake["id"]]["route"] = [fruit for fruit, _ in route]
        if third is not None and snake["id"] == third["id"]:
            commit_choice(third_record, cell, goal)
        direction = [a - b for a, b in zip(cell, snake["geometry"][0])]
        if any(direction):
            commands.append({"id": snake["id"], "direction": direction})
    return {"snakes": commands}


if __name__ == "__main__":
    snapshot = Path(__file__).with_name("example_response.json")
    print(json.dumps(choose_moves(json.loads(snapshot.read_text(encoding="utf-8-sig"))), indent=2))
