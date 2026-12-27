import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import NamedTuple

import pytest

from jweaver.platform import PlatformError, chrome_executable

_CHROME_MISSING = "需要本机安装 Google Chrome（无头模式真跑脚本）"


class HeadlessChrome(NamedTuple):
    port: int
    profile: Path


@pytest.fixture
def headless_chrome(tmp_path: Path):
    try:
        executable = chrome_executable()
    except PlatformError as exc:
        pytest.skip(f"{_CHROME_MISSING}：{exc}")
    port = _free_port()
    profile = tmp_path / "profile"
    profile.mkdir()
    proc = subprocess.Popen(
        [
            str(executable),
            "--headless=new",
            f"--user-data-dir={profile}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    ready = False
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
                ready = True
                break
            except Exception:
                time.sleep(0.1)
        if not ready:
            pytest.skip(f"{_CHROME_MISSING}：调试端口没有响应")
        yield HeadlessChrome(port=port, profile=profile)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
