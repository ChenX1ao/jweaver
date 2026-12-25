"""轻量 CDP 探测：不依赖 Playwright。

- 用 Chrome 的 HTTP 接口查「通没通、有哪些标签页」
- 用进程表确认「这个端口上跑的是不是 jweaver 启动的那台浏览器」
  （退出、聚焦只对确认归属的进程动手，日常 Chrome 永远安全）
"""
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
    """调试端口对应的浏览器主进程。"""

    pid: int
    user_data_dir: str
    port: int


def fetch(port: int, path: str, timeout: float = 1.0):
    """请求 Chrome 调试接口；没响应返回 None。"""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}{path}", timeout=timeout
        ) as response:
            return json.load(response)
    except Exception:
        return None


def version(port: int) -> dict | None:
    """/json/version；浏览器没就绪时返回 None。"""
    data = fetch(port, "/json/version")
    return data if isinstance(data, dict) else None


def list_pages(port: int) -> list[dict]:
    """列出标签页（只含 type=page 的目标）。"""
    data = fetch(port, "/json/list")
    if not isinstance(data, list):
        return []
    return [
        {"title": t.get("title", ""), "url": t.get("url", "")}
        for t in data
        if isinstance(t, dict) and t.get("type") == "page"
    ]


def port_open(port: int, timeout: float = 0.5) -> bool:
    """端口上是否有程序在监听。"""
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


def find_browser_process(
    port: int, user_data_dir: str | Path | None = None
) -> BrowserProcess | None:
    """找到带 ``--remote-debugging-port=<port>`` 的浏览器主进程。

    指定 user_data_dir 时要求完全匹配——这是「归属校验」：
    端口上若是别的工具启动的浏览器，返回 None，调用方就不会去动它。
    """
    try:
        output = subprocess.run(
            ["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in output.splitlines():
        line = line.strip()
        pid, _, cmd = line.partition(" ")
        if "/Contents/MacOS/" not in cmd or " --type=" in cmd:
            continue  # 只认主进程；渲染/工具子进程都带 --type=
        match = _PORT_ARG.search(cmd)
        if not match or int(match.group(1)) != port:
            continue
        dir_match = _DATA_DIR_ARG.search(cmd)
        data_dir = dir_match.group(1) if dir_match else ""
        if user_data_dir is not None and not _same_path(data_dir, user_data_dir):
            return None
        if not pid.isdigit():
            return None
        return BrowserProcess(pid=int(pid), user_data_dir=data_dir, port=port)
    return None


__all__ = [
    "BrowserProcess",
    "fetch",
    "find_browser_process",
    "list_pages",
    "port_open",
    "version",
]
