"""Atomic crash recovery, idempotent event logging, and state snapshot manager."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class RecoveryManager:
    def __init__(self, state_dir: Path | str, campaign_id: str, arm_id: str):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.campaign_id = campaign_id
        self.arm_id = arm_id
        self.snapshot_path = self.state_dir / f"state_snapshot_{arm_id}.json"
        self.event_log_path = self.state_dir / f"event_log_{arm_id}.jsonl"
        self._seen_keys: set[str] = set()
        self._load_event_index()

    def _load_event_index(self) -> None:
        if not self.event_log_path.exists():
            return
        with self.event_log_path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                    k = ev.get("idempotency_key")
                    if k:
                        self._seen_keys.add(k)
                except json.JSONDecodeError:
                    # Partial trailing line from crash: ignore safely
                    continue

    def make_idempotency_key(self, event_id: str) -> str:
        return f"{self.campaign_id}|{self.arm_id}|{event_id}"

    def append_event(self, event_id: str, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        key = self.make_idempotency_key(event_id)
        if key in self._seen_keys:
            return {"status": "DUPLICATE_SKIPPED", "idempotency_key": key}
        rec = {
            "idempotency_key": key,
            "campaign_id": self.campaign_id,
            "arm_id": self.arm_id,
            "event_id": event_id,
            "event_type": event_type,
            "payload": payload,
        }
        try:
            with self.event_log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self._seen_keys.add(key)
            return {"status": "COMMITTED", "idempotency_key": key}
        except OSError as exc:
            return {"status": "DISK_WRITE_FAILURE", "error": str(exc)}

    def save_snapshot_atomic(self, state: Dict[str, Any]) -> Dict[str, Any]:
        tmp = self.snapshot_path.with_suffix(".json.tmp")
        try:
            data = json.dumps(state, indent=2)
            with tmp.open("w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(self.snapshot_path)
            return {"status": "SAVED"}
        except OSError as exc:
            return {"status": "DISK_WRITE_FAILURE", "error": str(exc)}

    def load_snapshot(self) -> Dict[str, Any]:
        if not self.snapshot_path.exists():
            return {"status": "NO_SNAPSHOT", "state": None}
        try:
            state = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
            if state.get("campaign_id") != self.campaign_id or state.get("arm_id") != self.arm_id:
                return {"status": "RECOVERY_STATE_CONFLICT", "state": None}
            return {"status": "OK", "state": state}
        except (json.JSONDecodeError, OSError):
            return {"status": "CORRUPT_SNAPSHOT", "state": None}
