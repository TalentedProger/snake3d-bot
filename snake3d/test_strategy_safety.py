"""Offline regressions for the two recorded Snake3D traps and tick budget."""

import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import snake_state
from curl_cffi.requests.exceptions import Timeout
from strategy import (PlanningDeadline, choose_moves, continuation_depth,
                      fast_safe_moves, neighbors)


def recorded_loss(turn):
    fixture = Path(__file__).with_name("fixtures") / f"trap_{turn}.json"
    state = json.loads(fixture.read_text(encoding="utf-8"))
    return state, state["snakes"][0]


class SafetyTests(unittest.TestCase):
    def test_recorded_traps_are_detected(self):
        for turn in (1072, 3583):
            with self.subTest(turn=turn):
                state, snake = recorded_loss(turn)
                head = tuple(snake["geometry"][0])
                other = {tuple(c) for s in state["snakes"] + state["enemies"]
                         if s is not snake for c in s["geometry"]}
                obstacles = {tuple(c) for c in state["fences"]} | other
                self.assertEqual(0, max(continuation_depth(
                    snake, cell, state["mapSize"], obstacles)
                    for cell in neighbors(head, state["mapSize"])))
                _, safety = fast_safe_moves(state)
                self.assertFalse(safety[snake["id"]])

    def test_moving_tail_allows_exit_but_neck_does_not(self):
        snake = {"geometry": [[1, 0, 0], [0, 0, 0], [0, 1, 0]]}
        self.assertEqual(2, continuation_depth(snake, (1, 1, 0), (2, 2, 1), (), depth=2))
        self.assertEqual(0, continuation_depth(snake, (0, 0, 0), (2, 2, 1), ()))
        self.assertEqual(1, continuation_depth(snake, (1, 1, 0), (2, 2, 1),
                                               {(0, 1, 0)}, depth=2))

    def test_expired_planner_uses_prepared_command(self):
        state = {"turn": 10, "mapSize": [5, 5, 1], "snakes": [
            {"id": "mine", "status": "alive", "geometry": [[2, 2, 0], [1, 2, 0]],
             "direction": [1, 0, 0], "oldDirection": [1, 0, 0], "deathCount": 0}],
            "enemies": [], "fences": [], "food": [], "specialFood": {}}
        fallback, safety = fast_safe_moves(state, stop_at=time.monotonic() - 0.001)
        self.assertIn("snakes", fallback)
        self.assertTrue(safety["mine"])
        with self.assertRaises(PlanningDeadline):
            choose_moves(state, stop_at=time.monotonic() - 0.001, safety=safety)

    def test_attractive_dead_end_is_rejected(self):
        snake = {"id": "mine", "status": "alive", "geometry": [[1, 1, 0], [0, 1, 0]],
                 "direction": [1, 0, 0], "oldDirection": [1, 0, 0], "deathCount": 0}
        state = {"turn": 10, "mapSize": [4, 3, 1], "snakes": [snake], "enemies": [],
                 "fences": [[3, 1, 0], [2, 0, 0], [2, 2, 0]],
                 "food": [{"c": [2, 1, 0], "points": 100}], "specialFood": {}}
        fallback, safety = fast_safe_moves(state)
        self.assertEqual(1, safety["mine"][(2, 1, 0)])
        self.assertNotEqual([1, 0, 0], fallback["snakes"][0]["direction"])
        planned = choose_moves(state, safety=safety)
        self.assertNotEqual([1, 0, 0], planned["snakes"][0]["direction"])

    def test_play_limits_command_request_to_tick(self):
        state = {"turn": 10, "tickRemainMs": 280, "points": 100,
                 "mapSize": [5, 5, 1], "snakes": [{"id": "mine", "status": "alive",
                 "geometry": [[2, 2, 0], [1, 2, 0]], "direction": [1, 0, 0],
                 "oldDirection": [1, 0, 0], "deathCount": 0}], "enemies": [],
                 "fences": [], "food": [{"c": [4, 2, 0], "points": 10}],
                 "specialFood": {}, "errors": []}

        class Reply:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return state

        class Session:
            def __init__(self):
                self.headers = {}
                self.calls = []

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def post(self, url, json, timeout):
                self.calls.append((json, timeout))
                return Reply()

        session = Session()
        with patch.object(snake_state.requests, "Session", return_value=session), \
             patch.object(snake_state, "TickJournal"), \
             patch.object(snake_state, "ReplayArchive"), \
             patch.object(snake_state, "save_snapshot"), \
             patch.object(snake_state, "save_deaths"), \
             patch.object(snake_state, "getpass", return_value="test-token"), \
             patch.object(snake_state.time, "sleep", side_effect=KeyboardInterrupt), \
             patch.object(sys, "argv", ["snake_state.py", "--play"]):
            with self.assertRaises(KeyboardInterrupt):
                snake_state.main()
        self.assertEqual(2, len(session.calls))
        self.assertEqual(snake_state.POLL_TIMEOUT_S, session.calls[0][1])
        self.assertTrue(session.calls[1][0]["snakes"])
        self.assertLess(session.calls[1][1], 0.28)

    def test_play_recovers_from_initial_transport_timeouts(self):
        state = {"turn": 10, "tickRemainMs": 800, "points": 0,
                 "mapSize": [5, 5, 1], "snakes": [], "enemies": [],
                 "fences": [], "food": [], "specialFood": {}, "errors": []}

        class Reply:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return state

        class EmptyResponse:
            status_code = 0
            headers = {}

        class Session:
            def __init__(self):
                self.headers = {}
                self.calls = []

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def post(self, url, json, timeout):
                self.calls.append((json, timeout))
                if len(self.calls) <= 2:
                    raise Timeout("Connection timed out", 28, EmptyResponse())
                return Reply()

        session = Session()
        sleeps = []

        def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > 2:
                raise KeyboardInterrupt

        with patch.object(snake_state.requests, "Session", return_value=session), \
             patch.object(snake_state, "TickJournal") as journal_class, \
             patch.object(snake_state, "ReplayArchive"), \
             patch.object(snake_state, "save_snapshot"), \
             patch.object(snake_state, "save_deaths"), \
             patch.object(snake_state, "getpass", return_value="test-token"), \
             patch.object(snake_state.time, "sleep", side_effect=fake_sleep), \
             patch.object(sys, "argv", ["snake_state.py", "--play"]):
            with self.assertRaises(KeyboardInterrupt):
                snake_state.main()
        self.assertEqual([0.25, 0.5], sleeps[:2])
        self.assertEqual(3, len(session.calls))
        self.assertTrue(all(timeout == snake_state.POLL_TIMEOUT_S
                            for _, timeout in session.calls))
        row = journal_class.return_value.record.call_args.args[0]
        self.assertEqual(2, len(row["errors"]))
        self.assertTrue(all(error["type"] == "Timeout" for error in row["errors"]))

    def test_real_curl_session_recovers_against_delayed_local_server(self):
        state = {"turn": 10, "tickRemainMs": 800, "points": 0,
                 "mapSize": [5, 5, 1], "snakes": [{"id": "mine", "status": "alive",
                 "geometry": [[2, 2, 0], [1, 2, 0]], "direction": [1, 0, 0],
                 "oldDirection": [1, 0, 0], "deathCount": 0}], "enemies": [],
                 "fences": [], "food": [{"c": [4, 2, 0], "points": 10}],
                 "specialFood": {}, "errors": []}

        class Handler(BaseHTTPRequestHandler):
            calls = 0

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                type(self).calls += 1
                if type(self).calls == 1:
                    time.sleep(0.18)
                body = json.dumps(state).encode("utf-8")
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/api/move"
        try:
            with patch.object(snake_state, "API_URL", url), \
                 patch.object(snake_state, "POLL_TIMEOUT_S", 0.05), \
                 patch.object(snake_state, "TickJournal") as journal_class, \
                 patch.object(snake_state, "ReplayArchive"), \
                 patch.object(snake_state, "save_snapshot", side_effect=KeyboardInterrupt), \
                 patch.object(snake_state, "save_deaths"), \
                 patch.object(snake_state, "getpass", return_value="test-token"), \
                 patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost",
                                         "no_proxy": "127.0.0.1,localhost"}), \
                 patch.object(sys, "argv", ["snake_state.py", "--play"]):
                with self.assertRaises(KeyboardInterrupt):
                    snake_state.main()
        finally:
            server.shutdown()
            server.server_close()
        self.assertGreaterEqual(Handler.calls, 3)
        row = journal_class.return_value.record.call_args.args[0]
        self.assertTrue(row["command_sent"])
        self.assertTrue(any(error["type"] == "Timeout" and error["http_status"] == 0
                            for error in row["errors"]))


if __name__ == "__main__":
    unittest.main()
