"""Read-only connection check for the DatsEscape test API."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


BASE_URL = "https://games-test.datsteam.dev"
ENDPOINTS = {"health": "rounds", "rounds": "rounds", "arena": "arena", "logs": "logs"}


def get_json(endpoint: str, token: str | None, timeout: float = 10.0,
             attempts: int = 4):
    headers = {"Accept": "application/json", "User-Agent": "datsescape-probe/1.0"}
    if token:
        headers["X-Auth-Token"] = token
    request = Request(f"{BASE_URL}/api/{endpoint}", headers=headers)
    for attempt in range(1, attempts + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            raw = error.read(2048)
            try:
                body = json.loads(raw)
            except (ValueError, UnicodeError):
                detail = raw.decode("utf-8", errors="replace")[:500]
                if token:
                    detail = detail.replace(token, "[redacted]")
                detail = "".join(char for char in detail if char.isprintable() or char in "\r\n\t")
                body = {"rawResponse": detail or "(empty response body)"}
            if isinstance(body, dict):
                body.setdefault("contentType", error.headers.get("Content-Type", "unknown"))
            return error.code, body
        except (URLError, TimeoutError, OSError) as error:
            if attempt == attempts:
                raise
            delay = min(2.0, 0.5 * attempt)
            print(f"Network error: {error}. Retrying {attempt + 1}/{attempts} "
                  f"in {delay:g}s...", file=sys.stderr)
            time.sleep(delay)
    raise RuntimeError("No response from test server")


def summarize_rounds(payload: dict):
    print("Server time (UTC):", payload.get("now", "unknown"))
    print("Event:", payload.get("eventId", "unknown"))
    rounds = payload.get("rounds") or []
    print("Rounds:", len(rounds))
    for round_info in rounds:
        print("-", round_info.get("name"), round_info.get("status"),
              round_info.get("startAt"), "to", round_info.get("endAt"))


def summarize_arena(payload: dict):
    print("Round:", payload.get("roundId", "unknown"),
          "turn:", payload.get("turnNo", "unknown"),
          "next turn in:", payload.get("nextTurnIn", "unknown"), "s")
    for field in ("mice", "enemy", "cells", "walls", "coins", "cheese",
                  "bags", "armors", "belts", "boots", "caps", "traps", "trapEvents"):
        print(field + ":", len(payload.get(field) or []))
    for mouse in payload.get("mice") or []:
        print("mouse", str(mouse.get("id", "?"))[:8],
              "at", mouse.get("position"), "HP", mouse.get("hp"),
              "coins", (mouse.get("pocket") or {}).get("coins"),
              "cheese", (mouse.get("pocket") or {}).get("cheese"))
    for move in payload.get("moves") or []:
        print("last move", str(move.get("mouseId", "?"))[:8],
              move.get("action"), move.get("steps"), "/",
              move.get("requested"), move.get("reason", ""))
    for field in ("coins", "cheese"):
        entries = payload.get(field) or []
        if entries:
            print(field + " entry format:", len(entries[0]), "numbers")


def save_arena(payload: dict, token: str) -> Path:
    target = Path(__file__).with_name("arena_snapshot.json")
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    serialized = serialized.replace(token, "[redacted]")
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(serialized + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=ENDPOINTS)
    parser.add_argument("--json", action="store_true", help="print the complete API response")
    parser.add_argument("--save", action="store_true",
                        help="save an authenticated arena response locally, without the token")
    parser.add_argument("--timeout", type=float, default=10.0,
                        help="timeout for one connection attempt in seconds (default: 10)")
    parser.add_argument("--attempts", type=int, default=4,
                        help="maximum attempts for transport errors (default: 4)")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.attempts < 1:
        parser.error("--attempts must be at least 1")
    if args.save and args.command != "arena":
        parser.error("--save is only available for arena")

    token = None if args.command == "health" else getpass.getpass("DatsEscape token (hidden): ").strip()
    if args.command != "health" and not token:
        print("Token is required.", file=sys.stderr)
        return 2
    try:
        status, payload = get_json(ENDPOINTS[args.command], token,
                                   args.timeout, args.attempts)
    except (URLError, TimeoutError, OSError) as error:
        print("Connection failed:", error, file=sys.stderr)
        return 1
    if args.command == "health":
        if status == 400 and isinstance(payload, dict) and payload.get("error") == "token is required":
            print("Test API is reachable; authentication is required (HTTP 400, errCode 1).")
            return 0
        print("Test API responded with HTTP", status)
        return 0 if status == 200 else 1
    if status != 200:
        print("Test API returned HTTP", status, file=sys.stderr)
        if isinstance(payload, dict):
            for key in ("code", "errCode", "error", "errors", "message", "rawResponse", "contentType"):
                if key in payload:
                    print(key + ":", payload[key], file=sys.stderr)
        else:
            print("Response:", str(payload)[:500], file=sys.stderr)
        return 1
    if args.save:
        print("Arena snapshot saved to:", save_arena(payload, token))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.command == "rounds":
        summarize_rounds(payload)
    elif args.command == "arena":
        summarize_arena(payload)
    else:
        logs = payload if isinstance(payload, list) else []
        print("Log events:", len(logs))
        for event in logs[-10:]:
            print(event.get("time", ""), event.get("message", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
