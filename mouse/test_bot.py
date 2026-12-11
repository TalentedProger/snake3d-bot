"""Offline safety checks for the first mouse movement policy and replay data."""

import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bot
from api_client import GameClient


def arena(turn, mice, cells, walls=(), coins=(), moves=()):
    return {"roundId": "test-round", "turnNo": turn, "nextTurnIn": 1.0,
            "mice": [{"id": name, "position": list(position), "hp": 100,
                      "pocket": {"coins": 0, "cheese": 0}, "equipment": {}}
                     for name, position in mice],
            "cells": [list(cell) for cell in cells],
            "walls": [list(cell) for cell in walls],
            "coins": [list(coin) for coin in coins], "moves": list(moves)}


class BotTests(unittest.TestCase):
    def test_play_sends_once_per_turn_and_saves_live_arena(self):
        frames = [arena(0, [("mine", (0, 0))], [(0, 0), (0, -1)]),
                  arena(0, [("mine", (0, 0))], [(0, 0), (0, -1)]),
                  arena(1, [("mine", (0, -1))], [(0, 0), (0, -1), (0, -2)])]
        frames[2]["nextTurnIn"] = 3.0

        class FakeClient:
            def __init__(self):
                self.commands = []

            def arena(self):
                return 200, frames.pop(0)

            def move(self, command):
                self.commands.append(command)
                return 200, {"code": 0, "errors": []}

            def close(self):
                pass

        client = FakeClient()
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(bot, "HERE", Path(folder)), \
             patch.object(bot, "GameClient", return_value=client), \
             patch.object(bot.getpass, "getpass", return_value="private-test-token"), \
             patch.object(bot.time, "sleep"):
            self.assertEqual(0, bot.main(["--play", "--max-turns", "2"]))
            live = json.loads((Path(folder) / "arena_live.json").read_text(encoding="utf-8"))
        self.assertEqual([0, 1], [command["turnNo"] for command in client.commands])
        self.assertEqual(1, live["turnNo"])

    def test_followers_enter_vacated_cells_with_distinct_destinations(self):
        state = arena(1, [("lead", (0, 1)), ("follow", (1, 1))],
                      [(0, 0), (0, 1), (1, 1)])
        command, _ = bot.Explorer().choose(state)
        destinations = [tuple(action["path"][0]) for action in command["mice"]]
        self.assertEqual([(0, 0), (0, 1)], destinations)
        self.assertEqual(2, len(set(destinations)))

    def test_visible_coin_uses_legal_multistep_path(self):
        state = arena(1, [("mine", (0, 0))],
                      [(0, 0), (1, 0), (2, 0), (0, 1)],
                      walls=[(1, 1)], coins=[(2, 0, 2)])
        command, policy = bot.Explorer().choose(state)
        self.assertEqual([[1, 0], [2, 0]], command["mice"][0]["path"])
        self.assertEqual("coin_cluster", policy["mine"]["reason"])
        self.assertEqual([2, 0], policy["mine"]["target"])

    def test_wall_result_blocks_repeated_probe(self):
        explorer = bot.Explorer()
        first = arena(1, [("mine", (0, 0))], [(0, 0)])
        command, _ = explorer.choose(first)
        explorer.command_sent(first, command)
        blocked = tuple(command["mice"][0]["path"][0])
        second = arena(2, [("mine", (0, 0))], [(0, 0)],
                       moves=[{"mouseId": "mine", "steps": 0, "reason": "wall"}])
        next_command, _ = explorer.choose(second)
        self.assertIn(blocked, explorer.walls)
        self.assertNotEqual(list(blocked), next_command["mice"][0]["path"][0])

    def test_replay_does_not_store_token(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(bot, "HERE", Path(folder)):
            recorder = bot.Recorder("private-test-token")
            state = arena(1, [("mine", (0, 0))], [(0, 0)])
            state["note"] = "private-test-token"
            recorder.record(state, {"mice": []}, {}, {"status": 200}, {})
            archive = recorder.path
            recorder.close()
            with gzip.open(archive, "rt", encoding="utf-8") as source:
                row = json.loads(source.readline())
            self.assertEqual("[redacted]", row["arena"]["note"])

    def test_map_memory_restores_from_previous_replay(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(bot, "HERE", Path(folder)):
            data = Path(folder) / "data"
            data.mkdir()
            archived = arena(7, [("mine", (3, 4))], [(3, 4), (4, 4)],
                             walls=[(5, 4)], coins=[(4, 4, 2)])
            with gzip.open(data / "run-old.jsonl.gz", "wt", encoding="utf-8") as target:
                target.write(json.dumps({"arena": archived, "command": {"mice": []},
                                         "response": {"status": 200}}) + "\n")
            explorer = bot.Explorer()
            self.assertEqual(1, bot.warm_explorer_from_replay(explorer))
        self.assertIn((4, 4), explorer.floors)
        self.assertIn((5, 4), explorer.walls)
        self.assertEqual((2, 7), explorer.smart.remembered_coins[(4, 4)])

    def test_api_move_uses_round_and_turn_payload(self):
        class FakeResponse:
            status = 200

            def read(self):
                return b'{"code":0,"errors":[]}'

        class FakeConnection:
            def __init__(self):
                self.calls = []

            def request(self, method, path, body, headers):
                self.calls.append((method, path, body, headers))

            def getresponse(self):
                return FakeResponse()

            def close(self):
                pass

        connection = FakeConnection()
        with patch("api_client.http.client.HTTPSConnection", return_value=connection):
            client = GameClient("private-test-token")
            payload = {"roundId": "test-round", "turnNo": 0,
                       "mice": [{"id": "mine", "path": [[1, 0]]}]}
            status, response = client.move(payload)
            client.close()
        self.assertEqual(200, status)
        self.assertEqual(0, response["code"])
        method, path, body, headers = connection.calls[0]
        self.assertEqual(("POST", "/api/move"), (method, path))
        self.assertEqual(payload, json.loads(body))
        self.assertEqual("application/json", headers["Content-Type"])


if __name__ == "__main__":
    unittest.main()
