from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from .browser import is_ready
from .config import Config
from .control import ControlError, send_command
from .session import new_session_dir

START_TIMEOUT = 20.0


class RecordError(Exception):
    pass


def _forget(cfg: Config) -> None:
    cfg.state_path.unlink(missing_ok=True)
    cfg.socket_path.unlink(missing_ok=True)


def active(cfg: Config) -> dict | None:
    if not cfg.state_path.is_file():
        return None
    try:
        state = json.loads(cfg.state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _forget(cfg)
        return None
    try:
        stats = send_command(state.get("socket") or cfg.socket_path, {"cmd": "ping"}, timeout=5)
    except ControlError:
        _forget(cfg)
        return None
    return {"state": state, "stats": stats}


def _require_active(cfg: Config) -> dict:
    current = active(cfg)
    if current is None:
        raise RecordError(
            "当前没有在录制。开始录制：jweaver record start（需要 jweaver 浏览器已在运行）"
        )
    return current


def _tail(path: Path, lines: int = 8) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-lines:])
    except OSError:
        return "(没有日志)"


def start(cfg: Config, name: str | None = None, timeout: float = START_TIMEOUT) -> dict:
    if not is_ready(cfg):
        raise RecordError(
            f"调试端口 {cfg.port} 上没有 jweaver 浏览器：请先用 `jweaver launch` 启动"
        )
    current = active(cfg)
    if current is not None:
        raise RecordError(
            f"已经在录制中（会话 {current['stats'].get('session_id')}）。"
            "先 `jweaver record stop` 再开始新的录制。"
        )
    cfg.run_dir.mkdir(parents=True, exist_ok=True)
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    session_dir = new_session_dir(cfg.recordings_dir, name)
    log_path = cfg.log_dir / f"record-{session_dir.name}.log"
    command = [
        sys.executable,
        "-m",
        "jweaver.daemon",
        "--port",
        str(cfg.port),
        "--session-dir",
        str(session_dir),
        "--socket",
        str(cfg.socket_path),
        "--state",
        str(cfg.state_path),
    ]
    with open(log_path, "w", encoding="utf-8") as log:
        child = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            break
        try:
            stats = send_command(cfg.socket_path, {"cmd": "ping"}, timeout=2)
        except ControlError:
            time.sleep(0.2)
            continue
        return {"started": True, "log": str(log_path), **stats}
    raise RecordError(f"录制守护进程没能启动。日志（{log_path}）：\n{_tail(log_path)}")


def status(cfg: Config) -> dict:
    current = active(cfg)
    if current is not None:
        return {**current["stats"], "log": str(cfg.log_dir / f"record-{current['stats'].get('session_id')}.log")}
    return {
        "recording": False,
        "port": cfg.port,
        "browser_ready": is_ready(cfg),
    }


def checkpoint(cfg: Config, label: str, note: str = "", page: str | None = None) -> dict:
    current = _require_active(cfg)
    try:
        return send_command(
            current["state"].get("socket") or cfg.socket_path,
            {"cmd": "checkpoint", "label": label, "note": note or "", "page": page},
            timeout=40,
        )
    except ControlError as e:
        raise RecordError(str(e)) from e


def stop(cfg: Config, timeout: float = 90.0) -> dict:
    current = _require_active(cfg)
    try:
        return send_command(
            current["state"].get("socket") or cfg.socket_path, {"cmd": "stop"}, timeout=timeout
        )
    except ControlError as e:
        raise RecordError(str(e)) from e


__all__ = ["RecordError", "active", "checkpoint", "start", "status", "stop"]
