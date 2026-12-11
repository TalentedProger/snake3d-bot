"""Local, read-only DatsEscape map and telemetry server."""

from __future__ import annotations

import argparse
import getpass
import http.client
import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
HERE = Path(__file__).resolve().parent
API_HOST = "games-test.datsteam.dev"
COLLECTIONS = ("coins", "cheese", "bags", "armors", "belts", "boots", "caps", "traps", "trapEvents")


class ArenaStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.round_id = None
        self.turn = None
        self.known_cells = {}
        self.known_walls = {}
        self.trails = {}
        self.enemy_memory = {}
        self.mice = []
        self.enemy = []
        self.items = {name: [] for name in COLLECTIONS}
        self.moves = []
        self.next_turn_in = None
        self.updated_at = None
        self.latency_ms = None
        self.error = None
        self.source = "waiting"
        self.samples = 0

    def apply(self, arena: dict, latency_ms: float | None = None, source: str = "live"):
        if not isinstance(arena, dict):
            raise ValueError("Arena response must be an object")
        turn = arena.get("turnNo")
        round_id = arena.get("roundId")
        if not isinstance(turn, int) or not isinstance(round_id, str):
            raise ValueError("Arena response lacks roundId or turnNo")
        with self.lock:
            if round_id != self.round_id:
                self.known_cells.clear()
                self.known_walls.clear()
                self.trails.clear()
                self.enemy_memory.clear()
                self.samples = 0
            self.round_id, self.turn = round_id, turn
            for position in arena.get("cells") or []:
                if len(position) >= 2:
                    key = (position[0], position[1])
                    self.known_cells[key] = turn
                    self.known_walls.pop(key, None)
            for position in arena.get("walls") or []:
                if len(position) >= 2:
                    key = (position[0], position[1])
                    self.known_walls[key] = turn
                    self.known_cells.pop(key, None)
            self.mice = arena.get("mice") or []
            self.enemy = arena.get("enemy") or []
            for mouse in self.mice + self.enemy:
                mouse_id, position = mouse.get("id"), mouse.get("position")
                if not mouse_id or not isinstance(position, list) or len(position) < 2:
                    continue
                trail = self.trails.setdefault(mouse_id, [])
                point = [position[0], position[1], turn]
                if not trail or trail[-1][:2] != point[:2]:
                    trail.append(point)
                    del trail[:-120]
            for mouse in self.enemy:
                if mouse.get("id"):
                    self.enemy_memory[mouse["id"]] = {"mouse": mouse, "lastSeenTurn": turn}
            self.items = {name: arena.get(name) or [] for name in COLLECTIONS}
            self.moves = arena.get("moves") or []
            self.next_turn_in = arena.get("nextTurnIn")
            self.updated_at = datetime.now(timezone.utc).isoformat()
            self.latency_ms = latency_ms
            self.error = None
            self.source = source
            self.samples += 1

    def set_error(self, message: str):
        with self.lock:
            self.error = message[:300]

    def view(self):
        with self.lock:
            visible_ids = {mouse.get("id") for mouse in self.enemy}
            ghosts = [dict(record, id=mouse_id) for mouse_id, record in self.enemy_memory.items()
                      if mouse_id not in visible_ids]
            return {
                "roundId": self.round_id,
                "turnNo": self.turn,
                "nextTurnIn": self.next_turn_in,
                "updatedAt": self.updated_at,
                "latencyMs": self.latency_ms,
                "error": self.error,
                "source": self.source,
                "samples": self.samples,
                "knownCells": [[x, y, seen] for (x, y), seen in self.known_cells.items()],
                "knownWalls": [[x, y, seen] for (x, y), seen in self.known_walls.items()],
                "mice": self.mice,
                "enemy": self.enemy,
                "enemyGhosts": ghosts,
                "trails": self.trails,
                "moves": self.moves,
                **self.items,
            }


class ArenaClient:
    """Keep one TLS connection open across arena polls."""

    def __init__(self, token: str, timeout: float = 3.0):
        self.token = token
        self.timeout = timeout
        self.connection = http.client.HTTPSConnection(API_HOST, timeout=timeout)

    def get(self):
        try:
            self.connection.request("GET", "/api/arena", headers={
                "Accept": "application/json",
                "X-Auth-Token": self.token,
                "User-Agent": "datsescape-map/1.0",
            })
            response = self.connection.getresponse()
            raw = response.read()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"rawResponse": raw.decode("utf-8", errors="replace")[:300]}
            return response.status, payload
        except (OSError, http.client.HTTPException):
            self.connection.close()
            self.connection = http.client.HTTPSConnection(API_HOST, timeout=self.timeout)
            raise

    def close(self):
        self.connection.close()


def poll_arena(store: ArenaStore, token: str, stopped: threading.Event):
    client = ArenaClient(token)
    while not stopped.is_set():
        started = time.monotonic()
        try:
            status, payload = client.get()
            elapsed_ms = (time.monotonic() - started) * 1000
            if status == 200:
                store.apply(payload, elapsed_ms)
            else:
                if isinstance(payload, dict):
                    detail = payload.get("error") or payload.get("errors") or payload.get("rawResponse") or payload.get("code")
                else:
                    detail = payload
                store.set_error(f"Game API HTTP {status}: {str(detail).replace(token, '[redacted]')[:220]}")
        except (OSError, http.client.HTTPException, ValueError) as error:
            store.set_error(f"Connection: {str(error).replace(token, '[redacted]')}")
        stopped.wait(max(0.7, 1.2 - (time.monotonic() - started)))
    client.close()


def handler_for(store: ArenaStore):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body = (HERE / "index.html").read_bytes()
                mime = "text/html; charset=utf-8"
            elif path == "/app.js":
                body = (HERE / "app.js").read_bytes()
                mime = "text/javascript; charset=utf-8"
            elif path == "/api/state":
                body = json.dumps(store.view(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                mime = "application/json; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    return Handler


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="poll the authenticated test arena")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    store = ArenaStore()
    snapshot = HERE / "arena_snapshot.json"
    if snapshot.exists():
        try:
            store.apply(json.loads(snapshot.read_text(encoding="utf-8-sig")), source="snapshot")
            print(f"Loaded local snapshot: {snapshot}")
        except (OSError, ValueError) as error:
            store.set_error(f"Cannot load local snapshot: {error}")
    token = None
    if args.live:
        token = getpass.getpass("DatsEscape token (hidden): ").strip()
        if not token:
            parser.error("token is required for --live")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(store))
    stopped = threading.Event()
    if token:
        threading.Thread(target=poll_arena, args=(store, token, stopped), daemon=True).start()
    print(f"Map: http://127.0.0.1:{args.port}/", flush=True)
    print("Read-only viewer; press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        server.server_close()


if __name__ == "__main__":
    main()
