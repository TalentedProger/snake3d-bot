"""Third-snake policy, attribution, and replay checks."""

import tempfile
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import snake_state
from replay_third import inspect_turn, read_archive, summarize
from deaths import save_deaths
from snake_state import can_take_edge, tick_row
from strategy import choose_moves, fast_safe_moves
from telemetry import ReplayArchive
from third_snake import observe_third


def state(turn, head, food=(), points=0):
    snakes = [{"id": f"s{i}", "status": "dead", "geometry": [], "deathCount": 0,
               "direction": [0, 0, 0], "oldDirection": [0, 0, 0]} for i in range(2)]
    snakes.append({"id": "third", "status": "alive", "geometry": [list(head)],
                   "deathCount": 0, "direction": [1, 0, 0], "oldDirection": [1, 0, 0]})
    return {"turn": turn, "mapSize": [10, 10, 1], "snakes": snakes,
            "enemies": [], "fences": [], "food": list(food), "specialFood": {},
            "points": points, "tickRemainMs": 800, "errors": []}


class ThirdSnakeTests(unittest.TestCase):
    def test_detects_loop_and_resets_after_pickup(self):
        path = ([(x, 2, 0) for x in range(2, 6)] +
                [(5, y, 0) for y in range(3, 6)] +
                [(x, 5, 0) for x in range(4, 1, -1)] +
                [(2, y, 0) for y in range(4, 2, -1)])
        memory = {}
        previous = None
        for turn in range(1, 61):
            current = state(turn, path[(turn - 1) % len(path)])
            record = observe_third(current, memory, previous)
            previous = current
        self.assertTrue(record["loop"])
        self.assertLess(len(set(cell for _, cell in record["history"])), 30)
        visited = {cell for _, cell in record["history"]}
        fallback, safety = fast_safe_moves(previous, memory=memory)
        planned = choose_moves(previous, memory, safety=safety, allow_edge=False)
        for commands in (fallback, planned):
            direction = commands["snakes"][0]["direction"]
            destination = tuple(a + b for a, b in zip(previous["snakes"][2]["geometry"][0], direction))
            self.assertNotIn(destination, visited)
        next_head = path[60 % len(path)]
        previous["food"] = [{"c": list(next_head), "points": 25}]
        record = observe_third(state(61, next_head, points=25), memory, previous)
        self.assertFalse(record["loop"])
        self.assertEqual(1, record["pickups"])

    def test_third_prefers_faster_fruit(self):
        current = state(10, (2, 2, 0), [
            {"c": [4, 2, 0], "points": 30},
            {"c": [8, 2, 0], "points": 45},
        ])
        memory = {}
        observe_third(current, memory)
        _, safety = fast_safe_moves(current, memory=memory)
        moves = choose_moves(current, memory, safety=safety)
        self.assertEqual((4, 2, 0), memory["_third_policy"]["goal"])
        self.assertEqual([1, 0, 0], moves["snakes"][0]["direction"])

    def test_loop_policy_reaches_fruit_outside_repeated_area(self):
        path = ([(x, 2, 0) for x in range(2, 6)] +
                [(5, y, 0) for y in range(3, 6)] +
                [(x, 5, 0) for x in range(4, 1, -1)] +
                [(2, y, 0) for y in range(4, 2, -1)])
        memory = {}
        previous = None
        for turn in range(1, 61):
            current = state(turn, path[(turn - 1) % len(path)])
            observe_third(current, memory, previous)
            previous = current
        target = (8, 2, 0)
        head = path[-1]
        for turn in range(61, 70):
            current = state(turn, head, [{"c": list(target), "points": 100}])
            observe_third(current, memory, previous)
            _, safety = fast_safe_moves(current, memory=memory)
            command = choose_moves(current, memory, safety=safety)
            head = tuple(a + b for a, b in zip(head, command["snakes"][0]["direction"]))
            if head == target:
                break
            previous = current
        self.assertEqual(target, head)

    def test_pickup_attribution_and_replay_roundtrip(self):
        previous = state(1, (2, 2, 0), [{"c": [3, 2, 0], "points": 25}], points=0)
        current = state(2, (3, 2, 0), points=25)
        current["snakes"][2]["geometry"].append([2, 2, 0])
        row = tick_row(current, previous, 1, "play", "poll", 200, [])
        self.assertEqual(25, row["snake_metrics"][2]["credited_points"])
        self.assertEqual(0, row["unattributed_score_delta"])
        self.assertEqual(1, row["snake_metrics"][2]["body_growth"])
        with tempfile.TemporaryDirectory() as folder:
            archive = ReplayArchive(Path(folder), "test", secrets=("private-token",))
            previous["name"] = "private-token"
            archive.record(previous, tick_row(previous, None, None, "play", "poll", 200, []))
            archive.record(current, row)
            saved = list(read_archive(archive.path))
            self.assertEqual(2, len(saved))
            self.assertEqual("[redacted]", saved[0][0]["name"])
            self.assertEqual([], saved[1][0]["fences"])
            report = summarize(archive.path)
            self.assertEqual(25, report["credited_points_by_slot"][3])
            self.assertEqual(1, report["pickups_by_slot"][3])
            self.assertEqual(25, inspect_turn(archive.path, 2, 0)[0]["credited_points"])

    def test_growth_finds_food_missing_from_previous_visibility(self):
        previous = state(1, (2, 2, 0), points=0)
        current = state(2, (3, 2, 0), points=17)
        current["snakes"][2]["geometry"].append([2, 2, 0])
        row = tick_row(current, previous, 1, "play", "poll", 200, [])
        self.assertEqual("body_growth", row["snake_metrics"][2]["pickup"]["source"])
        self.assertEqual(17, row["snake_metrics"][2]["credited_points"])

    def test_edge_uses_remaining_budget(self):
        self.assertTrue(can_take_edge(.70, .225, 0))
        self.assertFalse(can_take_edge(.30, .225, 0))
        self.assertFalse(can_take_edge(.70, .225, 2))

    def test_death_report_keeps_third_decision(self):
        before = state(1, (2, 2, 0), points=100)
        after = state(2, (2, 2, 0), points=90)
        after["snakes"][2].update(status="dead", geometry=[], deathCount=1)
        policy = {"goal": [4, 2, 0], "reason": "reachable_fruit", "loop": False}
        actions = {"third": {"direction": [1, 0, 0], "policy": policy}}
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            save_deaths(output, before, after, actions, run_id="test-run")
            report = json.loads(next(output.glob("turn-*.json")).read_text(encoding="utf-8"))
            self.assertEqual(policy, report["losses"][0]["policy"])
            self.assertEqual("test-run", report["run_id"])

    def test_full_play_cycle_records_third_policy(self):
        snapshot = state(10, (2, 8, 0), [{"c": [4, 8, 0], "points": 30}])
        for index, head in enumerate(((1, 1, 0), (5, 5, 0))):
            snapshot["snakes"][index].update(
                status="alive", geometry=[list(head)],
                direction=[1, 0, 0], oldDirection=[1, 0, 0])
        snapshot["tickRemainMs"] = 850

        class Reply:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return snapshot

        class Session:
            headers = {}
            calls = []

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def post(self, url, json, timeout):
                self.calls.append((json, timeout))
                return Reply()

        class Journal:
            run_id = "test"
            rows = []

            def __init__(self, *_args, **_kwargs):
                pass

            def record(self, row):
                self.rows.append(row)

            def close(self):
                pass

        class Archive:
            rows = []

            def __init__(self, *_args, **_kwargs):
                pass

            def record(self, state, row):
                self.rows.append((state, row))

        with patch.object(snake_state.requests, "Session", return_value=Session()), \
             patch.object(snake_state, "TickJournal", Journal), \
             patch.object(snake_state, "ReplayArchive", Archive), \
             patch.object(snake_state, "save_snapshot"), \
             patch.object(snake_state, "save_deaths"), \
             patch.object(snake_state, "getpass", return_value="test-token"), \
             patch.object(snake_state.time, "sleep", side_effect=KeyboardInterrupt), \
             patch.object(sys, "argv", ["snake_state.py", "--play"]):
            with self.assertRaises(KeyboardInterrupt):
                snake_state.main()
        self.assertEqual(1, len(Journal.rows))
        self.assertEqual(1, len(Archive.rows))
        row = Journal.rows[0]
        self.assertEqual("third_v1", row["policy_version"])
        self.assertTrue(row["edge_allowed"])
        self.assertEqual([4, 8, 0], row["third_policy"]["goal"])
        self.assertEqual(3, len(row["command"]["snakes"]))


if __name__ == "__main__":
    unittest.main()
