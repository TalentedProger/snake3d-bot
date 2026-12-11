"""Persistent connection to the DatsEscape test API."""

from __future__ import annotations

import http.client
import json


API_HOST = "games-test.datsteam.dev"


class GameClient:
    def __init__(self, token: str, timeout: float = 3.0, host: str = API_HOST):
        self.token = token
        self.timeout = timeout
        self.host = host
        self.connection = http.client.HTTPSConnection(host, timeout=timeout)

    def request(self, method: str, path: str, body: dict | None = None):
        headers = {
            "Accept": "application/json",
            "X-Auth-Token": self.token,
            "User-Agent": "datsescape-bot/1.0",
        }
        encoded = None
        if body is not None:
            encoded = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            self.connection.request(method, path, body=encoded, headers=headers)
            response = self.connection.getresponse()
            raw = response.read()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"rawResponse": raw.decode("utf-8", errors="replace")[:300]}
            return response.status, payload
        except (OSError, http.client.HTTPException):
            self.connection.close()
            self.connection = http.client.HTTPSConnection(self.host, timeout=self.timeout)
            raise

    def arena(self):
        return self.request("GET", "/api/arena")

    def move(self, command: dict):
        return self.request("POST", "/api/move", command)

    def close(self):
        self.connection.close()
