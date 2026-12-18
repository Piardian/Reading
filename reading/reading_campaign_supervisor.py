"""Single-instance campaign supervisor with frozen hash check, exponential backoff, and circuit breaker."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List

from reading_recovery_manager import sha256_file


BACKOFF_SECONDS = [5, 15, 30, 60, 300]


class CampaignSupervisor:
    def __init__(self, reading_dir: Path | str, manifest_path: Path | str, lock_path: Path | str):
        self.reading_dir = Path(reading_dir)
        self.manifest_path = Path(manifest_path)
        self.lock_path = Path(lock_path)
        self.crash_timestamps: Dict[str, List[float]] = {a: [] for a in ["A", "B", "C", "D"]}
        self.arm_status: Dict[str, str] = {a: "INIT" for a in ["A", "B", "C", "D"]}

    def verify_frozen_hashes(self) -> Dict[str, Any]:
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        mismatches = []
        for fname, expected in manifest.get("frozen_hashes", {}).items():
            p = self.reading_dir / fname
            if not p.exists() or sha256_file(p) != expected:
                mismatches.append(fname)
        return {"ok": len(mismatches) == 0, "mismatches": mismatches}

    def acquire_lock(self, pid: int, creation_time: str) -> Dict[str, Any]:
        if self.lock_path.exists():
            try:
                existing = json.loads(self.lock_path.read_text(encoding="utf-8"))
                if existing.get("pid") == pid and existing.get("creation_time") == creation_time:
                    return {"status": "LOCK_ALREADY_HELD"}
                return {"status": "DUPLICATE_SUPERVISOR_BLOCKED", "holder": existing}
            except Exception:
                return {"status": "STALE_OR_CORRUPT_LOCK"}
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text(json.dumps({"pid": pid, "creation_time": creation_time}), encoding="utf-8")
        return {"status": "LOCK_ACQUIRED"}

    def release_lock(self) -> None:
        if self.lock_path.exists():
            self.lock_path.unlink()

    def record_worker_crash(self, arm: str, now_ts: float) -> Dict[str, Any]:
        window = [t for t in self.crash_timestamps[arm] if now_ts - t <= 1800]
        window.append(now_ts)
        self.crash_timestamps[arm] = window
        if len(window) >= 5:
            self.arm_status[arm] = "WORKER_CRASH_LOOP"
            return {"action": "CIRCUIT_BREAKER_OPEN", "status": "WORKER_CRASH_LOOP"}
        backoff = BACKOFF_SECONDS[min(len(window) - 1, len(BACKOFF_SECONDS) - 1)]
        self.arm_status[arm] = "RESTARTING"
        return {"action": "RESTART_WITH_BACKOFF", "backoff_sec": backoff}
