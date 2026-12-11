"""Map memory and local API checks for the DatsEscape viewer."""

import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from api_client import GameClient
from dashboard import ArenaStore, handler_for, watch_bot_file


def arena(round_id, turn, own=(10, 10), enemy=None):
    result = {"roundId": round_id, "turnNo": turn,
              "cells": [[10, 10], [11, 10]], "walls": [[12, 10]],
              "mice": [{"id": "mine", "position": list(own), "hp": 100}],
              "nextTurnIn": 0.6}
    if enemy is not None:
        result["enemy"] = [{"id": "other", "position": list(enemy)}]
    return result


class DashboardTests(unittest.TestCase):
    def test_bot_file_updates_map_without_api_requests(self):
        with tempfile.TemporaryDirectory() as folder, patch("dashboard.HERE", Path(folder)):
            path = Path(folder) / "arena_live.json"
            path.write_text(json.dumps(arena("round-1", 1)), encoding="utf-8")
            store = ArenaStore()
            stopped = threading.Event()
            thread = threading.Thread(target=watch_bot_file, args=(store, stopped), daemon=True)
            thread.start()
            try:
                for _ in range(20):
                    if store.view()["turnNo"] == 1:
                        break
                    time.sleep(.05)
                self.assertEqual(1, store.view()["turnNo"])
                path.write_text(json.dumps(arena("round-1", 2, own=(11, 10))), encoding="utf-8")
                for _ in range(20):
                    if store.view()["turnNo"] == 2:
                        break
                    time.sleep(.05)
                self.assertEqual(2, store.view()["turnNo"])
                self.assertEqual("bot", store.view()["source"])
            finally:
                stopped.set()
                thread.join(timeout=2)

    def test_upstream_connection_is_reused(self):
        class FakeResponse:
            status = 200

            def read(self):
                return b'{"roundId":"round-1","turnNo":1}'

        class FakeConnection:
            def __init__(self):
                self.requests = []

            def request(self, method, path, body=None, headers=None):
                self.requests.append((method, path, headers))

            def getresponse(self):
                return FakeResponse()

            def close(self):
                pass

        connection = FakeConnection()
        with patch("api_client.http.client.HTTPSConnection", return_value=connection) as factory:
            client = GameClient("private-test-token")
            self.assertEqual(200, client.arena()[0])
            self.assertEqual(200, client.arena()[0])
            client.close()
        factory.assert_called_once()
        self.assertEqual(2, len(connection.requests))
        self.assertEqual("private-test-token", connection.requests[0][2]["X-Auth-Token"])

    def test_map_memory_trails_and_enemy_visibility(self):
        store = ArenaStore()
        store.apply(arena("round-1", 1, enemy=(11, 10)), 25)
        store.apply(arena("round-1", 2, own=(11, 10)), 30)
        view = store.view()
        self.assertEqual(2, view["turnNo"])
        self.assertEqual(2, len(view["knownCells"]))
        self.assertEqual(2, len(view["trails"]["mine"]))
        self.assertEqual([], view["enemy"])
        self.assertEqual(1, len(view["enemyGhosts"]))
        self.assertEqual(1, view["enemyGhosts"][0]["lastSeenTurn"])
        store.apply(arena("round-2", 0), 20)
        self.assertEqual(1, len(store.view()["trails"]["mine"]))
        self.assertEqual([], store.view()["enemyGhosts"])

    def test_score_distinguishes_carried_value_from_server_total(self):
        store = ArenaStore()
        first = arena("round-1", 1)
        first["mice"][0]["pocket"] = {"coins": 3}
        first["coins"] = [[12, 12, 4], [13, 12, 1]]
        store.apply(first)
        self.assertEqual({"server": None, "carriedCoins": 3, "carriedPoints": 45,
                          "visibleCoins": 5}, store.view()["score"])
        second = arena("round-1", 2)
        second["score"] = 31
        store.apply(second)
        self.assertEqual(31, store.view()["score"]["server"])
        store.apply(arena("round-2", 0))
        self.assertIsNone(store.view()["score"]["server"])

    def test_leader_id_is_forwarded_to_map(self):
        store = ArenaStore()
        frame = arena("round-1", 1)
        frame["heroId"] = "mine"
        store.apply(frame)
        self.assertEqual("mine", store.view()["heroId"])

    def test_local_api_serves_state_without_exposing_files(self):
        store = ArenaStore()
        store.apply(arena("round-1", 1), source="snapshot")
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(store))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with urlopen(base + "/api/state", timeout=3) as response:
                payload = json.load(response)
            self.assertEqual("round-1", payload["roundId"])
            self.assertEqual("snapshot", payload["source"])
            with urlopen(base + "/", timeout=3) as response:
                self.assertIn(b"DatsEscape", response.read())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
