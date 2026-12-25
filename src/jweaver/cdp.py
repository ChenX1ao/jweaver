from __future__ import annotations

import json
import re
import socket
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path

_PORT_ARG = re.compile(r"--remote-debugging-port=(\d+)(?:\s|$)")
_DATA_DIR_ARG = re.compile(r"--user-data-dir=(.*?)(?=\s--|\s*$)")


@dataclass(frozen=True)
class BrowserProcess:
    pid: int
    user_data_dir: str
    port: int | None = None


def fetch(port: int, path: str, timeout: float = 1.0):
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}{path}", timeout=timeout
        ) as response:
            return json.load(response)
    except Exception:
        return None


def version(port: int) -> dict | None:
    data = fetch(port, "/json/version")
    return data if isinstance(data, dict) else None


def port_open(port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _same_path(a: str, b: str | Path) -> bool:
    try:
        return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
    except (OSError, RuntimeError):
        return a == str(b)


def chrome_processes() -> list[BrowserProcess]:
    try:
        output = subprocess.run(
            ["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found: list[BrowserProcess] = []
    for line in output.splitlines():
        line = line.strip()
        pid, _, cmd = line.partition(" ")
        # Chrome 的渲染/工具子进程都带 --type=，只认主进程。
        if "/Contents/MacOS/" not in cmd or " --type=" in cmd:
            continue
        dir_match = _DATA_DIR_ARG.search(cmd)
        port_match = _PORT_ARG.search(cmd)
        if not pid.isdigit():
            continue
        found.append(
            BrowserProcess(
                pid=int(pid),
                user_data_dir=dir_match.group(1) if dir_match else "",
                port=int(port_match.group(1)) if port_match else None,
            )
        )
    return found


def find_browser_process(
    port: int, user_data_dir: str | Path | None = None
) -> BrowserProcess | None:
    for process in chrome_processes():
        if process.port != port:
            continue
        if user_data_dir is not None and not _same_path(process.user_data_dir, user_data_dir):
            return None
        return process
    return None


def find_process_using_data_dir(user_data_dir: str | Path) -> BrowserProcess | None:
    for process in chrome_processes():
        if _same_path(process.user_data_dir, user_data_dir):
            return process
    return None


__all__ = [
    "BrowserProcess",
    "chrome_processes",
    "fetch",
    "find_browser_process",
    "find_process_using_data_dir",
    "port_open",
    "version",
]
