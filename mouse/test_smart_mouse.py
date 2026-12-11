"""Decision checks for the one-mouse collector on representative arena states."""

import unittest

from bot import Explorer


def state(mouse, cells, *, turn=100, coins=(), enemies=(), traps=(), size=(911, 911)):
    return {"roundId": "test-smart", "turnNo": turn, "nextTurnIn": 1.0,
            "size": list(size), "mice": [mouse], "cells": [list(p) for p in cells],
            "walls": [], "coins": [list(c) for c in coins], "enemy": list(enemies),
            "traps": list(traps)}


def mouse(position=(0, 0), *, hp=100, coins=0, cheese=0, facing="right"):
    return {"id": "hero", "position": list(position), "hp": hp, "facing": facing,
            "speed": 5, "pocket": {"coins": coins, "cheese": cheese},
            "equipment": {"boots": 0, "belt": 0, "armor": 0, "cap": 0},
            "dashCooldown": 0, "immunityTurns": 0}


class SmartMouseTests(unittest.TestCase):
    def test_runs_to_coin_in_one_tick_and_stops_on_pickup(self):
        arena = state(mouse(), [(x, 0) for x in range(7)],
                      coins=[(2, 0, 1), (6, 0, 2)])
        command, policy = Explorer().choose(arena)
        self.assertEqual([[1, 0], [2, 0]], command["mice"][0]["path"])
        self.assertEqual("smart_collector", policy["hero"]["role"])

    def test_full_pocket_routes_to_central_exit(self):
        arena = state(mouse((0, 5), coins=5), [(x, 5) for x in range(6)],
                      size=(11, 11), coins=[(1, 5, 2)])
        command, policy = Explorer().choose(arena)
        self.assertEqual([[x, 5] for x in range(1, 6)], command["mice"][0]["path"])
        self.assertEqual("bank_coins", policy["hero"]["reason"])

    def test_heals_before_attacks(self):
        arena = state(mouse(hp=40, cheese=1), [(0, 0), (1, 0)])
        command, policy = Explorer().choose(arena)
        self.assertEqual({"id": "hero", "heal": 1}, command["mice"][0])
        self.assertEqual("heal", policy["hero"]["reason"])

    def test_avoids_projected_ball_route(self):
        cells = [(x, y) for x in range(5) for y in range(2)]
        arena = state(mouse(), cells, coins=[(4, 0, 1)],
                      traps=[{"type": "ball", "position": [2, 0],
                              "facing": "left", "active": True}])
        command, _ = Explorer().choose(arena)
        self.assertTrue(command["mice"])
        self.assertNotIn([1, 0], command["mice"][0]["path"])
        self.assertNotIn([2, 0], command["mice"][0]["path"])

    def test_attacks_personally_visible_unprotected_one_hit_target(self):
        enemy = {"id": "enemy", "position": [1, 0], "facing": "right", "hp": 40,
                 "dashCooldown": 0, "immunityTurns": 0, "seenBy": ["hero"],
                 "equipment": {"armor": 0}, "pocket": {"coins": 0, "cheese": 0}}
        arena = state(mouse(), [(0, 0), (1, 0)], enemies=[enemy])
        command, policy = Explorer().choose(arena)
        self.assertEqual({"id": "hero", "target": "enemy", "path": [[1, 0]]}, command["mice"][0])
        self.assertEqual("safe_one_hit_attack", policy["hero"]["reason"])

    def test_turns_to_reduce_immediate_lethal_back_hit(self):
        enemy = {"id": "attacker", "position": [2, 0], "facing": "left", "hp": 100,
                 "dashCooldown": 0, "immunityTurns": 0, "seenBy": ["hero"],
                 "equipment": {"armor": 0}, "pocket": {"coins": 0, "cheese": 0}}
        arena = state(mouse(hp=35, facing="left"), [(0, 0), (1, 0), (2, 0)], enemies=[enemy])
        command, policy = Explorer().choose(arena)
        self.assertEqual({"id": "hero", "facing": "right"}, command["mice"][0])
        self.assertEqual("turn_to_reduce_hit", policy["hero"]["reason"])

    def test_returns_before_round_end_with_partial_pocket(self):
        arena = state(mouse((0, 5), coins=1), [(x, 5) for x in range(6)],
                      turn=895, size=(11, 11), coins=[(1, 5, 2)])
        command, policy = Explorer().choose(arena)
        self.assertEqual([5, 5], command["mice"][0]["path"][-1])
        self.assertEqual("bank_coins", policy["hero"]["reason"])

    def test_no_attack_on_immune_target(self):
        enemy = {"id": "enemy", "position": [1, 0], "facing": "right", "hp": 40,
                 "dashCooldown": 0, "immunityTurns": 2, "seenBy": ["hero"],
                 "equipment": {"armor": 0}, "pocket": {"coins": 0, "cheese": 0}}
        arena = state(mouse(), [(0, 0), (1, 0), (0, 1)], enemies=[enemy])
        command, _ = Explorer().choose(arena)
        self.assertFalse(any(action.get("target") for action in command["mice"]))

    def test_only_one_mouse_gets_smart_policy(self):
        arena = state(mouse(), [(x, 0) for x in range(7)] + [(x, 1) for x in range(7)],
                      coins=[(5, 0, 1)])
        second = mouse((0, 1))
        second["id"] = "second"
        arena["mice"].append(second)
        command, policy = Explorer().choose(arena)
        self.assertEqual(1, sum(p.get("role") == "smart_collector" for p in policy.values()))
        by_id = {action["id"]: action for action in command["mice"]}
        self.assertGreater(len(by_id["hero"]["path"]), 1)
        self.assertLessEqual(len(by_id["second"].get("path", [])), 1)

    def test_smart_mouse_can_pass_through_teammate(self):
        arena = state(mouse(), [(x, 0) for x in range(4)], coins=[(3, 0, 1)])
        teammate = mouse((1, 0))
        teammate["id"] = "teammate"
        arena["mice"].append(teammate)
        command, _ = Explorer().choose(arena)
        hero_action = next(action for action in command["mice"] if action["id"] == "hero")
        self.assertEqual([[1, 0], [2, 0], [3, 0]], hero_action["path"])


if __name__ == "__main__":
    unittest.main()
