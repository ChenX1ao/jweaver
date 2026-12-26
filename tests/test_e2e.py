import json
import os
import shutil
import signal
import socket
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


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
    port = int(os.environ.get("JWEAVER_E2E_PORT") or _free_port())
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
        name_changes = [
            event
            for event in events
            if event["type"] == "change" and (event.get("el") or {}).get("id") == "name"
        ]
        assert name_changes
        assert any(item["seq"] == name_changes[0]["seq"] for item in evidence)

        timeline = (session_dir / "timeline.md").read_text(encoding="utf-8")
        assert "关键节点" in timeline and checkpoints[0]["label"] in timeline
        assert "同一次输入" in timeline and "同一次点击" in timeline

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
        assert script.is_file() and generated["steps"] == 8
        code = script.read_text(encoding="utf-8")
        assert "# 步骤 3：在「用户名」输入 小明" in code
        assert "在「用户名」改动" not in code
        assert "# 步骤 4：点击「同意条款」" in code
        assert "勾选「同意条款」" not in code
        assert "# 步骤 5：在「城市」选择 上海" in code
        run = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "JWEAVER_INPUT_1": "not-used"},
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "完成：8 步" in run.stdout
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


def test_human_typing_and_label_click_generate_one_step_each(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    assert launched["ready"] and launched["cdp_endpoint"] == f"http://127.0.0.1:{port}"
    pid = launched["pid"]
    try:
        started = _cli(home, port, "record", "start", "--name", "human")
        assert started["started"] is True

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(site_server)
            page.wait_for_selector("#name")
            page.focus("#name")
            cdp = context.new_cdp_session(page)
            for char in "小明":
                cdp.send("Input.insertText", {"text": char})
                time.sleep(0.08)
            page.wait_for_timeout(700)
            label = page.locator("label").filter(has_text="同意条款")
            box = label.bounding_box()
            assert box is not None
            page.mouse.click(box["x"] + box["width"] - 8, box["y"] + box["height"] / 2)
            page.wait_for_timeout(300)
            page.click("#btn")
            page.wait_for_selector("#__jweaver_ui button")
            page.locator("#__jweaver_ui span").nth(1).click()
            page.click("#__jweaver_ui button")
            page.wait_for_timeout(600)

        time.sleep(1.5)
        live = _cli(home, port, "record", "status")
        assert live["recording"] is True
        assert live["counts"].get("input", 0) == 1
        assert live["counts"].get("change", 0) == 2
        assert live["counts"].get("click", 0) == 3
        assert live["counts"].get("checkpoint", 0) >= 1

        stopped = _cli(home, port, "record", "stop")
        session_dir = Path(stopped["session_dir"])
        events = _events(session_dir)
        name_changes = [
            event
            for event in events
            if event["type"] == "change" and (event.get("el") or {}).get("id") == "name"
        ]
        assert name_changes
        evidence = _evidence(session_dir)
        assert any(item["seq"] == name_changes[0]["seq"] for item in evidence)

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
        assert script.is_file() and generated["steps"] == 5
        code = script.read_text(encoding="utf-8")
        assert "# 步骤 2：在「用户名」输入 小明" in code
        assert "在「用户名」改动" not in code
        assert "# 步骤 3：点击「同意条款」" in code
        assert "勾选「同意条款」" not in code
        run = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "JWEAVER_INPUT_1": "not-used"},
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "完成：5 步" in run.stdout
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


def test_page_buttons_record_generate_and_replay(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    assert launched["ready"] and launched["resident"] is True
    pid = launched["pid"]
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(site_server)
            page.wait_for_selector("#__jweaver_idle button")
            assert page.locator("#__jweaver_idle").is_visible()
            assert not (home / "recordings").exists()

            page.click("#__jweaver_idle button")
            page.wait_for_selector("#__jweaver_ui")
            page.wait_for_timeout(300)
            assert not page.locator("#__jweaver_idle").is_visible()
            assert page.locator("#__jweaver_ui button").filter(has_text="停止").count() == 1

            page.click("#btn")
            page.fill("#name", "小明")
            page.select_option("#city", label="上海")
            page.click("#lnk")
            page.wait_for_selector("#btn2")
            page.click("#btn2")
            page.locator("#__jweaver_ui button").filter(has_text="关键节点").click()
            page.wait_for_timeout(300)
            page.locator("#__jweaver_ui button").filter(has_text="停止").click()
            page.wait_for_selector("#__jweaver_result")
            page.wait_for_timeout(300)
            result_text = page.locator("#__jweaver_result").inner_text()
            assert "已保存 7 步" in result_text
            assert "1 个关键节点" in result_text

            page.locator("#__jweaver_result button").filter(has_text="生成脚本").click()
            page.wait_for_function(
                "document.querySelector('#__jweaver_result')?.innerText.includes('generated_script.py')"
            )

            with context.expect_page() as timeline_info:
                page.locator("#__jweaver_result button").filter(has_text="打开时间线").click()
            timeline_page = timeline_info.value
            timeline_page.wait_for_url("**/timeline.html", timeout=10000)
            timeline_page.close()

            new_page = context.new_page()
            new_page.goto(site_server)
            new_page.wait_for_selector("#__jweaver_idle button")
            assert new_page.locator("#__jweaver_idle").is_visible()

            chrome_page = context.new_page()
            chrome_page.goto("chrome://version/")
            chrome_page.wait_for_selector("#__jweaver_idle button")
            assert chrome_page.locator("#__jweaver_idle").is_visible()

            ntp = context.new_page()
            ntp.goto("chrome://newtab/")
            ntp.wait_for_selector("#__jweaver_idle button")
            assert ntp.locator("#__jweaver_idle").is_visible()

        session_dirs = sorted((home / "recordings").iterdir())
        assert len(session_dirs) == 1
        session_dir = session_dirs[0]
        for name in ("events.jsonl", "manifest.json", "timeline.md", "timeline.html"):
            assert (session_dir / name).is_file(), name
        assert list((session_dir / "screenshots").glob("*.png"))
        assert list((session_dir / "dom").glob("*.html"))

        events = _events(session_dir)
        counts: dict[str, int] = {}
        for event in events:
            counts[event["type"]] = counts.get(event["type"], 0) + 1
        assert counts.get("click") == 3
        assert counts.get("input") == 1
        assert counts.get("checkpoint") == 1
        assert not any(
            event["type"] == "click" and (event.get("el") or {}).get("id") == "__jweaver_idle"
            for event in events
        )

        script = session_dir / "generated_script.py"
        assert script.is_file()
        run = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "JWEAVER_INPUT_1": "not-used"},
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "完成：7 步" in run.stdout

        started = _cli(home, port, "record", "start", "--name", "cli")
        assert started["started"] is True
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = browser.contexts[0].pages[0]
            assert page.locator("#__jweaver_result").count() == 0
            assert page.locator("#__jweaver_ui").count() == 1

        ps = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
        residents = [
            line for line in ps.splitlines() if "jweaver.daemon" in line and f"--port {port}" in line
        ]
        assert len(residents) == 1
        stopped = _cli(home, port, "record", "stop")
        assert stopped["recording"] is False

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            browser.new_browser_cdp_session().send("Browser.close")
        for _ in range(50):
            if not (home / "run" / "record.json").exists():
                break
            time.sleep(0.1)
        assert not (home / "run" / "record.json").exists()
    finally:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                browser.new_browser_cdp_session().send("Browser.close")
        except Exception:
            pass
        time.sleep(1)
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def test_new_page_during_recording_is_recorded(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    pid = launched["pid"]
    try:
        assert _cli(home, port, "record", "start", "--name", "newtab")["started"] is True
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.new_page()
            page.goto(site_server)
            page.wait_for_selector("#btn")
            page.click("#btn")
            page.wait_for_timeout(500)

        stopped = _cli(home, port, "record", "stop")
        events = _events(Path(stopped["session_dir"]))
        pages = {event.get("page") for event in events if event.get("page")}
        assert "p2" in pages
        assert any(
            event["type"] == "click"
            and event.get("page") == "p2"
            and (event.get("el") or {}).get("id") == "btn"
            for event in events
        )
    finally:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                browser.new_browser_cdp_session().send("Browser.close")
        except Exception:
            pass
        time.sleep(1)
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
