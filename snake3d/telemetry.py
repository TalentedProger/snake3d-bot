"""Compact, token-free tick history for the local Snake3D dashboard."""

import json
import gzip
import os
import tempfile
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


RECENT_TICKS = 300
PUBLISH_EVERY = 3


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def atomic_json(path: Path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, suffix=".tmp", delete=False, mode="w", encoding="utf-8"
        ) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
        for attempt in range(3):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.02)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class TickJournal:
    def __init__(self, folder: Path, secrets=()):
        self.path = folder / "telemetry.jsonl"
        self.recent_path = folder / "telemetry_recent.json"
        self.secrets = tuple(secret for secret in secrets if secret)
        self.run_id = uuid4().hex[:12]
        self.started_at = utc_timestamp()
        self.recent = deque(maxlen=RECENT_TICKS)
        self.unpublished = 0
        self.publish()

    def record(self, row):
        entry = self._redact({"run_id": self.run_id, "time": utc_timestamp(), **row})
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.recent.append(entry)
        self.unpublished += 1
        if (self.unpublished >= PUBLISH_EVERY or entry.get("errors") or
                entry.get("death_delta") or entry.get("turn_gap") or
                entry.get("missed_deadline") or entry.get("planning_fallback")):
            self.publish()

    def _redact(self, value):
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, "[redacted]")
            return value
        if isinstance(value, list):
            return [self._redact(item) for item in value]
        if isinstance(value, dict):
            return {key: self._redact(item) for key, item in value.items()}
        return value

    def publish(self):
        atomic_json(self.recent_path, {
            "version": 1,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "updated_at": utc_timestamp(),
            "rows": list(self.recent),
        })
        self.unpublished = 0

    def close(self):
        if self.unpublished:
            self.publish()


class ReplayArchive:
    """One compressed, independently readable record per observed game tick."""

    def __init__(self, folder: Path, run_id: str, secrets=()):
        replay_folder = folder / "replay"
        replay_folder.mkdir(exist_ok=True)
        self.path = replay_folder / f"{run_id}.jsonl.gz"
        self.run_id = run_id
        self.secrets = tuple(secret for secret in secrets if secret)
        self.fences = None

    def record(self, state, row):
        snapshot = dict(state)
        fences = snapshot.get("fences")
        if self.fences is not None and fences == self.fences:
            snapshot.pop("fences", None)
        replay_row = {"time": utc_timestamp(), **row}
        encoded = json.dumps({"state": snapshot, "telemetry": replay_row},
                             ensure_ascii=False, separators=(",", ":"))
        for secret in self.secrets:
            encoded = encoded.replace(secret, "[redacted]")
        with gzip.open(self.path, "ab", compresslevel=3) as stream:
            stream.write((encoded + "\n").encode("utf-8"))
        self.fences = fences
