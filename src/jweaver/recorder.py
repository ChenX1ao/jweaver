"""录制客户端：`jweaver record start / status / checkpoint / stop` 背后的实现。

start 负责把守护进程拉到后台并等它就绪；其余命令只是通过控制通道递话。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import report
from .cdp import version
from .config import Config
from .control import ControlError, send_command
from .session import new_session_dir

START_TIMEOUT = 20.0


class RecordError(Exception):
    """录制相关操作失败（给用户看的错误）。"""


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _forget(cfg: Config) -> None:
    """清掉过期的状态：守护进程已不在，状态文件和 socket 却留了下来。"""
    cfg.state_path.unlink(missing_ok=True)
    cfg.socket_path.unlink(missing_ok=True)


def active(cfg: Config) -> dict | None:
    """当前是否有录制在进行。返回 {"state":…, "stats":…}，没有则返回 None。"""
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


def start(cfg: Config, name: str | None = None, lang: str = "zh", timeout: float = START_TIMEOUT) -> dict:
    """后台拉起录制守护进程，等它就绪后返回实时状态。"""
    if version(cfg.port) is None:
        raise RecordError(
            f"调试端口 {cfg.port} 没有响应：请先用 `jweaver launch` 启动 jweaver 浏览器"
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
        "--lang",
        lang,
    ]
    with open(log_path, "w", encoding="utf-8") as log:
        child = subprocess.Popen(  # 独立会话：终端关了它也继续录
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            break  # 守护进程自己退出了：多半是浏览器连不上
        try:
            stats = send_command(cfg.socket_path, {"cmd": "ping"}, timeout=2)
        except ControlError:
            time.sleep(0.2)
            continue
        return {"started": True, "log": str(log_path), **stats}
    raise RecordError(f"录制守护进程没能启动。日志（{log_path}）：\n{_tail(log_path)}")


def status(cfg: Config, limit: int = 5) -> dict:
    """正在录制的实时状态；没在录制时顺便列出最近的会话。"""
    current = active(cfg)
    if current is not None:
        return {**current["stats"], "log": str(cfg.log_dir / f"record-{current['stats'].get('session_id')}.log")}
    return {
        "recording": False,
        "port": cfg.port,
        "browser_ready": version(cfg.port) is not None,
        "recent": sessions(cfg, limit=limit),
    }


def checkpoint(cfg: Config, label: str, note: str = "", page: str | None = None) -> dict:
    """给「用户当前正在操作的标签页」截一张图，记为关键节点。"""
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
    """结束录制：清理网页里的脚本 → 生成证据链 → 返回汇总。"""
    current = _require_active(cfg)
    try:
        return send_command(
            current["state"].get("socket") or cfg.socket_path, {"cmd": "stop"}, timeout=timeout
        )
    except ControlError as e:
        raise RecordError(str(e)) from e


def sessions(cfg: Config, limit: int = 5) -> list[dict]:
    """最近的会话列表（按时间倒序）。"""
    root = cfg.recordings_dir
    if not root.is_dir():
        return []
    found = []
    for directory in root.iterdir():
        events = directory / report.EVENTS_FILE
        if not directory.is_dir() or not events.is_file():
            continue
        manifest_path = directory / report.MANIFEST_FILE
        info: dict = {"session_id": directory.name, "session_dir": str(directory)}
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                info["events"] = manifest.get("event_count")
                info["checkpoints"] = len(manifest.get("checkpoints", []))
                info["started_at"] = manifest.get("started_at")
                info["duration_ms"] = manifest.get("duration_ms")
            except (OSError, ValueError):
                pass
        if "events" not in info:
            with open(events, encoding="utf-8") as f:
                info["events"] = sum(1 for _ in f)
        info["finished"] = manifest_path.is_file()
        found.append((events.stat().st_mtime, info))
    found.sort(reverse=True)
    return [info for _, info in found[:limit]]


def regenerate(session_dir: str | Path, lang: str = "zh") -> dict:
    """根据 events.jsonl 重新生成清单和时间线（守护进程异常退出后用来补救）。"""
    directory = Path(session_dir).expanduser()
    if not (directory / report.EVENTS_FILE).is_file():
        raise RecordError(f"{directory} 里没有 {report.EVENTS_FILE}，这不是一个录制会话目录")
    return report.write_reports(directory, lang=lang)


__all__ = [
    "RecordError",
    "active",
    "checkpoint",
    "regenerate",
    "sessions",
    "start",
    "status",
    "stop",
]
