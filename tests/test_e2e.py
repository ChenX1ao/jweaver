import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import tempfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("JWEAVER_E2E") != "1",
    reason="需要真实 Chrome；设置 JWEAVER_E2E=1 才运行",
)

FIXTURES = Path(__file__).parent / "fixtures" / "site"


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def site_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(FIXTURES)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def chrome():
    home = Path(tempfile.mkdtemp(prefix="jweaver-e2e-"))
    port = int(os.environ.get("JWEAVER_E2E_PORT", "9821"))
    yield home, port
    shutil.rmtree(home, ignore_errors=True)


def _cli(home: Path, port: int, *args: str, timeout: float = 150) -> dict:
    command = [sys.executable, "-m", "jweaver.cli", "--home", str(home), "--port", str(port), *args]
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise AssertionError(f"命令失败 {args}：{result.stderr.strip()}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def _events(session_dir: Path) -> list[dict]:
    return [json.loads(line) for line in (session_dir / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]


def _evidence(session_dir: Path) -> list[dict]:
    path = session_dir / "evidence.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_full_recording_to_generated_script(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    assert launched["ready"] and launched["cdp_endpoint"] == f"http://127.0.0.1:{port}"
    pid = launched["pid"]
    try:
        started = _cli(home, port, "record", "start", "--name", "e2e")
        assert started["started"] is True

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(site_server)
            page.wait_for_selector("#btn")
            page.click("#btn")
            page.fill("#name", "小明")
            page.check("#agree")
            page.select_option("#city", label="上海")
            page.click("#lnk")
            page.wait_for_selector("#btn2")
            page.click("#btn2")
            page.wait_for_selector("#__jweaver_ui button")
            page.locator("#__jweaver_ui span").nth(1).click()
            page.click("#__jweaver_ui button")
            page.wait_for_timeout(600)

        time.sleep(1.5)
        live = _cli(home, port, "record", "status")
        assert live["recording"] is True
        assert live["counts"].get("click", 0) == 4
        assert live["counts"].get("input", 0) >= 1
        assert live["counts"].get("change", 0) >= 2
        assert live["counts"].get("checkpoint", 0) >= 1

        stopped = _cli(home, port, "record", "stop")
        session_dir = Path(stopped["session_dir"])
        for name in ("events.jsonl", "manifest.json", "timeline.md", "timeline.html"):
            assert (session_dir / name).is_file(), name

        events = _events(session_dir)
        checkpoints = [event for event in events if event["type"] == "checkpoint"]
        assert checkpoints and checkpoints[0]["label"].startswith("关键节点")
        checkpoint_shot = session_dir / checkpoints[0]["screenshot"]
        assert checkpoint_shot.is_file()
        assert checkpoint_shot.stat().st_size > 0

        evidence = _evidence(session_dir)
        assert evidence
        click_evidence = [item for item in evidence if "click" in item.get("screenshot", "")]
        assert click_evidence
        assert (session_dir / click_evidence[0]["screenshot"]).is_file()
        assert (session_dir / click_evidence[0]["dom"]).is_file()

        timeline = (session_dir / "timeline.md").read_text(encoding="utf-8")
        assert "关键节点" in timeline and checkpoints[0]["label"] in timeline

        generated = _cli(
            home,
            port,
            "generate",
            str(session_dir),
            "--cdp-endpoint",
            f"http://127.0.0.1:{port}",
            "--wait-min",
            "0.05",
            "--wait-max",
            "0.15",
        )
        script = Path(generated["script"])
        assert script.is_file() and generated["steps"] >= 5
        run = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "JWEAVER_INPUT_1": "not-used"},
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "完成：" in run.stdout
        artifacts = list((session_dir / "artifacts").glob("*/*.png"))
        assert artifacts
    finally:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        time.sleep(0.8)
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
