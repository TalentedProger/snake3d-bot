"""Map memory and local API checks for the DatsEscape viewer."""

import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.request import urlopen

from dashboard import ArenaClient, ArenaStore, handler_for


def arena(round_id, turn, own=(10, 10), enemy=None):
    result = {"roundId": round_id, "turnNo": turn,
              "cells": [[10, 10], [11, 10]], "walls": [[12, 10]],
              "mice": [{"id": "mine", "position": list(own), "hp": 100}],
              "nextTurnIn": 0.6}
    if enemy is not None:
        result["enemy"] = [{"id": "other", "position": list(enemy)}]
    return result


class DashboardTests(unittest.TestCase):
    def test_upstream_connection_is_reused(self):
        class FakeResponse:
            status = 200

            def read(self):
                return b'{"roundId":"round-1","turnNo":1}'

        class FakeConnection:
            def __init__(self):
                self.requests = []

            def request(self, method, path, headers):
                self.requests.append((method, path, headers))

            def getresponse(self):
                return FakeResponse()

            def close(self):
                pass

        connection = FakeConnection()
        with patch("dashboard.http.client.HTTPSConnection", return_value=connection) as factory:
            client = ArenaClient("private-test-token")
            self.assertEqual(200, client.get()[0])
            self.assertEqual(200, client.get()[0])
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
