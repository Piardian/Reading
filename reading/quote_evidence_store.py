"""Permanent append-only raw quote retention, data-gap logging, and research evidence gate.

Designed for Reading Shadow trades without modifying strategy/signal logic.
"""
from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


ALLOWED_EVENTS = {
    "DATA_GAP_START",
    "DATA_GAP_END",
    "FEED_DISCONNECTED",
    "FEED_RECONNECTED",
    "QUOTE_STALE",
    "RECORDER_WRITE_FAILURE",
    "ARCHIVE_FAILURE",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class QuoteEvidenceStore:
    """Append-only per-trade quote and gap-event store with lossless archival."""

    def __init__(self, base_dir: Path | str, retention_days: int = 90, stale_threshold_ms: int = 5000):
        self.base_dir = Path(base_dir)
        self.active_dir = self.base_dir / "active"
        self.archive_dir = self.base_dir / "archive"
        self.events_dir = self.base_dir / "events"
        self.manifest_path = self.base_dir / "retention_manifest.json"
        self.retention_days = retention_days
        self.stale_threshold_ms = stale_threshold_ms

        self.active_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.events_dir.mkdir(parents=True, exist_ok=True)

        self._seen_keys: Dict[str, set] = {}
        self._last_ts: Dict[str, int] = {}
        self._write_failures: List[Dict[str, Any]] = []
        self._load_existing_index()

    def _load_existing_index(self) -> None:
        """Rebuild duplicate and timestamp-ordering index on restart."""
        for p in self.active_dir.glob("*.jsonl"):
            tid = p.stem
            seen = set()
            last_ts = None
            with p.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    key = (rec.get("quote_seq"), rec.get("utc_ms"), rec.get("bid"), rec.get("ask"))
                    seen.add(key)
                    ts = rec.get("utc_ms")
                    if isinstance(ts, int):
                        last_ts = ts if last_ts is None else max(last_ts, ts)
            self._seen_keys[tid] = seen
            if last_ts is not None:
                self._last_ts[tid] = last_ts

    def _trade_path(self, trade_id: str) -> Path:
        return self.active_dir / f"{trade_id}.jsonl"

    def _event_path(self, trade_id: str) -> Path:
        return self.events_dir / f"{trade_id}_events.jsonl"

    def record_quote(
        self,
        *,
        trade_id: str,
        setup_id: str,
        arm: str,
        run_id: str,
        capture_session_id: str,
        utc_ms: int,
        symbol: str,
        venue: str,
        bid: Optional[float],
        ask: Optional[float],
        quote_seq: Optional[int] = None,
        freshness_ms: int = 0,
    ) -> Dict[str, Any]:
        """Append a quote observation for an active trade. Never fabricates missing prices."""
        seen = self._seen_keys.setdefault(trade_id, set())
        key = (quote_seq, utc_ms, bid, ask)
        if key in seen:
            return {"status": "DUPLICATE_SKIPPED", "trade_id": trade_id, "utc_ms": utc_ms}

        quality_flags: List[str] = []
        if bid is None or ask is None or bid <= 0 or ask <= 0:
            quality_flags.append("MISSING_BID_OR_ASK")
        if freshness_ms > self.stale_threshold_ms:
            quality_flags.append("QUOTE_STALE")
        last_ts = self._last_ts.get(trade_id)
        if last_ts is not None and utc_ms < last_ts:
            quality_flags.append("OUT_OF_ORDER")

        quality_status = "OK" if not quality_flags else "|".join(quality_flags)
        record = {
            "utc_ms": utc_ms,
            "symbol": symbol,
            "venue": venue,
            "bid": bid,
            "ask": ask,
            "quote_seq": quote_seq,
            "trade_id": trade_id,
            "setup_id": setup_id,
            "arm": arm,
            "run_id": run_id,
            "capture_session_id": capture_session_id,
            "freshness_ms": freshness_ms,
            "quality_status": quality_status,
        }

        try:
            with self._trade_path(trade_id).open("a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
                f.flush()
        except OSError as exc:
            err = {"event": "RECORDER_WRITE_FAILURE", "trade_id": trade_id, "utc_ms": utc_ms, "error": str(exc)}
            self._write_failures.append(err)
            return {"status": "RECORDER_WRITE_FAILURE", "error": str(exc)}

        seen.add(key)
        self._last_ts[trade_id] = utc_ms if last_ts is None else max(last_ts, utc_ms)
        return {"status": "RECORDED", "quality_status": quality_status}

    def log_event(self, event_type: str, trade_id: str, utc_ms: int, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if event_type not in ALLOWED_EVENTS:
            raise ValueError(f"Unsupported event_type: {event_type}")
        payload = {"event": event_type, "trade_id": trade_id, "utc_ms": utc_ms, "details": details or {}}
        try:
            with self._event_path(trade_id).open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload) + "\n")
                f.flush()
            return {"status": "LOGGED", "event": event_type}
        except OSError as exc:
            self._write_failures.append({"event": "RECORDER_WRITE_FAILURE", "trade_id": trade_id, "error": str(exc)})
            return {"status": "RECORDER_WRITE_FAILURE", "error": str(exc)}

    def read_quotes(self, trade_id: str) -> List[Dict[str, Any]]:
        """Read quotes from active JSONL or compressed archive."""
        active_p = self._trade_path(trade_id)
        arch_p = self.archive_dir / f"{trade_id}.jsonl.gz"
        lines: List[str] = []
        if active_p.exists():
            lines = active_p.read_text(encoding="utf-8", errors="replace").splitlines()
        elif arch_p.exists():
            with gzip.open(arch_p, "rt", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        out = []
        for ln in lines:
            ln = ln.strip()
            if ln:
                out.append(json.loads(ln))
        return out

    def rotate_and_archive(self, trade_id: str, is_closed: bool, arm: str, run_id: str, now_ms: int) -> Dict[str, Any]:
        """Archive closed trade quotes losslessly; never delete or rotate open trades."""
        if not is_closed:
            return {"status": "SKIPPED_OPEN_TRADE", "trade_id": trade_id}
        src = self._trade_path(trade_id)
        if not src.exists():
            return {"status": "NO_ACTIVE_FILE", "trade_id": trade_id}

        raw_bytes = src.read_bytes()
        raw_hash = sha256_bytes(raw_bytes)
        gz_path = self.archive_dir / f"{trade_id}.jsonl.gz"
        tmp_path = self.archive_dir / f"{trade_id}.jsonl.gz.tmp"

        try:
            with gzip.open(tmp_path, "wb", compresslevel=1) as gz:
                gz.write(raw_bytes)
            with gzip.open(tmp_path, "rb") as chk:
                if sha256_bytes(chk.read()) != raw_hash:
                    raise RuntimeError("ARCHIVE_HASH_MISMATCH")
            tmp_path.replace(gz_path)
            src.unlink()
        except Exception as exc:
            self.log_event("ARCHIVE_FAILURE", trade_id, now_ms, {"error": str(exc)})
            return {"status": "ARCHIVE_FAILURE", "error": str(exc)}

        manifest = self._load_manifest()
        retention_until_ms = now_ms + self.retention_days * 86400 * 1000
        manifest[trade_id] = {
            "trade_id": trade_id,
            "arm": arm,
            "run_id": run_id,
            "archive_file": gz_path.name,
            "raw_sha256": raw_hash,
            "raw_bytes": len(raw_bytes),
            "compressed_bytes": gz_path.stat().st_size,
            "archived_utc_ms": now_ms,
            "retention_until_utc_ms": retention_until_ms,
        }
        self.manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {"status": "ARCHIVED", "raw_sha256": raw_hash, "retention_until_utc_ms": retention_until_ms}

    def _load_manifest(self) -> Dict[str, Any]:
        if self.manifest_path.exists():
            return json.loads(self.manifest_path.read_text(encoding="utf-8"))
        return {}

    def verify_archive_hash(self, trade_id: str) -> bool:
        manifest = self._load_manifest()
        entry = manifest.get(trade_id)
        if not entry:
            return False
        gz_path = self.archive_dir / entry["archive_file"]
        if not gz_path.exists():
            return False
        with gzip.open(gz_path, "rb") as f:
            return sha256_bytes(f.read()) == entry["raw_sha256"]

    def evaluate_evidence_gate(
        self,
        *,
        trade_id: str,
        expected_arm: str,
        expected_run_id: str,
        entry_verified: bool,
        exit_verified: bool,
    ) -> Dict[str, Any]:
        """Research Evidence Gate: separates evidence completeness from strategy logic."""
        reasons: List[str] = []
        if not entry_verified:
            reasons.append("ENTRY_NOT_VERIFIED")
        if not exit_verified:
            reasons.append("EXIT_NOT_VERIFIED")

        quotes = self.read_quotes(trade_id)
        if not quotes:
            reasons.append("NO_POST_ENTRY_QUOTES")
        else:
            prev_ts = None
            for q in quotes:
                if q.get("arm") != expected_arm or q.get("run_id") != expected_run_id:
                    reasons.append("ARM_OR_RUN_ID_MISMATCH")
                    break
                if q.get("quality_status") != "OK":
                    reasons.append(f"QUOTE_QUALITY_{q.get('quality_status')}")
                    break
                ts = q.get("utc_ms")
                if prev_ts is not None and ts < prev_ts:
                    reasons.append("TIMESTAMP_ORDER_INCONSISTENT")
                    break
                prev_ts = ts

        if (self.archive_dir / f"{trade_id}.jsonl.gz").exists() and not self.verify_archive_hash(trade_id):
            reasons.append("ARCHIVE_HASH_MISMATCH")

        status = "EVIDENCE_COMPLETE_PENDING_COST_VALIDATION" if not reasons else "EVIDENCE_INCOMPLETE"
        return {"trade_id": trade_id, "evidence_status": status, "reasons": reasons}
