from __future__ import annotations

import json
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import report
from .locators import suggest_locators

_SAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f\s]+')


def now_ms() -> int:
    return int(time.time() * 1000)


def safe_name(label: object) -> str:
    cleaned = _SAFE.sub("_", str(label or "")).strip("._")
    return cleaned[:40]


def new_session_dir(recordings_dir: str | Path, name: str | None = None, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    slug = safe_name(name)
    base = f"{stamp}_{slug}" if slug else stamp
    directory = Path(recordings_dir) / base
    suffix = 2
    while directory.exists():
        directory = Path(recordings_dir) / f"{base}_{suffix}"
        suffix += 1
    return directory


class RecordingSession:
    def __init__(self, session_dir: str | Path, port: int | None = None):
        self.dir = Path(session_dir)
        self.shots_dir = self.dir / "screenshots"
        self.dom_dir = self.dir / "dom"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self.dom_dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.dir / report.EVENTS_FILE
        self.evidence_path = self.dir / "evidence.jsonl"
        self.port = port
        self.seq = self._last_seq()
        self.counts: Counter[str] = Counter()
        self.started_ms = now_ms()
        self._file = open(self.events_path, "a", encoding="utf-8")

    def _last_seq(self) -> int:
        last = 0
        if self.events_path.is_file():
            with open(self.events_path, encoding="utf-8") as f:
                for line in f:
                    try:
                        last = max(last, int(json.loads(line).get("seq", 0)))
                    except (ValueError, AttributeError):
                        continue
        return last

    @property
    def session_id(self) -> str:
        return self.dir.name

    def emit(self, kind: str, **data) -> dict:
        timestamp = data.pop("t", None)
        self.seq += 1
        event = {"seq": self.seq, "t": timestamp or now_ms(), "type": kind, **data}
        if isinstance(event.get("el"), dict):
            event["locators"] = suggest_locators(event)
        self._file.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        self._file.flush()
        self.counts[kind] += 1
        return event

    def write_evidence(self, seq: int, **data) -> None:
        with open(self.evidence_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": seq, **data}, ensure_ascii=False) + "\n")

    def shot_path(self, index: int, label: str) -> Path:
        name = f"checkpoint_{index:02d}_{safe_name(label) or 'checkpoint'}_{datetime.now().strftime('%H%M%S')}.png"
        path = self.shots_dir / name
        suffix = 2
        while path.exists():
            path = self.shots_dir / f"{name[:-4]}_{suffix}.png"
            suffix += 1
        return path

    def step_paths(self, seq: int, kind: str) -> tuple[Path, Path]:
        stem = f"step_{seq:04d}_{safe_name(kind) or 'event'}"
        return self.shots_dir / f"{stem}.png", self.dom_dir / f"{stem}.html"

    def close(self) -> None:
        if not self._file.closed:
            self._file.flush()
            self._file.close()

    def __enter__(self) -> "RecordingSession":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


__all__ = ["RecordingSession", "new_session_dir", "now_ms", "safe_name"]
