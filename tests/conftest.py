import json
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


_SHARED: dict = {}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _reset_pages(port: int) -> None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
            targets = json.loads(response.read())
    except Exception:
        return
    for target in targets:
        if target.get("type") != "page":
            continue
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json/close/{target['id']}", timeout=5
            ).read()
        except Exception:
            pass
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT"
        )
        urllib.request.urlopen(request, timeout=5).read()
    except Exception:
        pass


@pytest.fixture
def headless_chrome(tmp_path_factory: pytest.TempPathFactory):
    if "proc" not in _SHARED:
        try:
            executable = chrome_executable()
        except PlatformError as exc:
            pytest.skip(f"{_CHROME_MISSING}：{exc}")
        profile = tmp_path_factory.mktemp("chrome-profile") / "profile"
        profile.mkdir()
        port = _free_port()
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
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).read()
                ready = True
                break
            except Exception:
                time.sleep(0.1)
        if not ready:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            pytest.skip(f"{_CHROME_MISSING}：调试端口没有响应")
        _SHARED.update(proc=proc, port=port, profile=profile)
    yield HeadlessChrome(port=_SHARED["port"], profile=_SHARED["profile"])
    _reset_pages(_SHARED["port"])


@pytest.fixture(scope="session", autouse=True)
def _exit_headless_chrome():
    yield
    proc = _SHARED.get("proc")
    if proc is None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
