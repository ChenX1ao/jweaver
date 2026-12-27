import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jweaver import browser, cdp, probe, recorder
from jweaver.config import Config
from jweaver.platform import chrome_executable
from jweaver.scriptgen import generate_script

pytestmark = pytest.mark.skipif(
    os.environ.get("JWEAVER_E2E") != "1",
    reason="需要真实 Chrome；设置 JWEAVER_E2E=1 才运行",
)

FIXTURES = Path(__file__).parent / "fixtures" / "replay"


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


@pytest.fixture
def replay_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(FIXTURES)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


def _kill_browser(port: int) -> None:
    process = cdp.find_browser_process(port)
    if process is None:
        return
    try:
        os.kill(process.pid, signal.SIGTERM)
    except OSError:
        return
    for _ in range(60):
        if cdp.find_browser_process(port) is None:
            return
        time.sleep(0.1)
    process = cdp.find_browser_process(port)
    if process is None:
        return
    try:
        os.kill(process.pid, signal.SIGKILL)
    except OSError:
        return
    for _ in range(20):
        if cdp.find_browser_process(port) is None:
            return
        time.sleep(0.05)


@pytest.fixture
def headless_env():
    try:
        executable = chrome_executable()
    except Exception as exc:
        pytest.skip(f"需要本机安装 Google Chrome：{exc}")
    home = Path(tempfile.mkdtemp(prefix="jw-replay-"))
    profile = home / "chrome-profile"
    profile.mkdir()
    wrapper = home / "chrome-headless.sh"
    wrapper.write_text(f'#!/bin/sh\nexec "{executable}" --headless=new "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    (home / "config.toml").write_text(
        f'chrome_app = "{wrapper}"\nuser_data_dir = "{profile}"\n', encoding="utf-8"
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = Config(home=home, port=port, user_data_dir=profile, chrome_app=str(wrapper))
    try:
        launched = browser.launch(cfg)
        assert launched["ready"], launched
        yield cfg
    finally:
        _kill_browser(port)
        shutil.rmtree(home, ignore_errors=True)
        assert not home.exists()


def _record(cfg: Config, url: str) -> Path:
    started = recorder.start(cfg, name="replay-e2e")
    assert started["started"] is True
    stopped = None
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            connected = pw.chromium.connect_over_cdp(cfg.cdp_url, no_defaults=True)
            context = connected.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url)
            page.wait_for_selector("#go", state="visible", timeout=5_000)
            page.wait_for_timeout(500)
            page.locator("#__jweaver_ui button").click()
            page.wait_for_timeout(700)
            page.click("#go")
            page.wait_for_selector("#result", state="visible", timeout=5_000)
            page.wait_for_timeout(500)
            page.locator("#__jweaver_ui button").click()
            page.wait_for_timeout(700)
    finally:
        if recorder.active(cfg) is not None:
            stopped = recorder.stop(cfg)
    assert stopped is not None
    session_dir = Path(stopped["session_dir"])
    generate_script(session_dir, cdp_endpoint=cfg.cdp_url, wait_min=0.01, wait_max=0.02)
    return session_dir


def _rewrite(session_dir: Path, mode: str, timeout_ms: int | None = None) -> None:
    script = session_dir / "generated_script.py"
    code = script.read_text(encoding="utf-8")
    assert "mode=record" in code
    code = code.replace("mode=record", f"mode={mode}")
    if timeout_ms is not None:
        code = code.replace("TIMEOUT_MS = 10_000", f"TIMEOUT_MS = {timeout_ms}")
    script.write_text(code, encoding="utf-8")


def _replay(
    home: Path, port: int, session_dir: Path, *, no_restart: bool = True,
    timeout: float = 240, time_limit: float | None = None,
):
    command = [
        sys.executable, "-m", "jweaver.cli", "--home", str(home), "--port", str(port),
        "replay", str(session_dir),
    ]
    if no_restart:
        command.append("--no-restart")
    if time_limit is not None:
        command.extend(["--time-limit", str(time_limit)])
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, encoding="utf-8")


def _stdout_json(text: str) -> dict:
    start = text.rfind("\n{")
    if start == -1:
        start = text.find("{")
    assert start >= 0, text
    return json.loads(text[start:])


def _report(result) -> tuple[dict, dict, str]:
    data = _stdout_json(result.stdout)
    report_json = json.loads(Path(data["report_json"]).read_text(encoding="utf-8"))
    markdown = Path(data["report"]).read_text(encoding="utf-8")
    return data, report_json, markdown


def _click_step(report_json: dict) -> dict:
    return next(step for step in report_json["steps"] if "开始处理" in step["title"])


def test_replay_passes_and_reports_side_by_side(replay_server: str, headless_env: Config) -> None:
    session_dir = _record(headless_env, replay_server + "?mode=record")
    result = _replay(headless_env.home, headless_env.port, session_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    data, report_json, markdown = _report(result)
    assert data["all_passed"] is True
    assert data["checkpoints_passed"] == 2 and data["checkpoints_total"] == 2
    assert data["time_limit_source"] == "recording_duration"
    assert data["time_limit_minutes"] == 5 and data["time_limit_multiplier"] == 5
    assert "录制时长" in markdown and "乘 5" in markdown
    assert [step["result"] for step in report_json["steps"]] == ["通过"] * 4
    assert markdown.count("| 录制 | 重放 |") == 2
    assert "../../screenshots/checkpoint_01" in markdown
    assert "../../screenshots/checkpoint_02" in markdown
    assert "checkpoints/checkpoint_01" not in markdown


def test_replay_retries_a_slow_target_once(replay_server: str, headless_env: Config) -> None:
    session_dir = _record(headless_env, replay_server + "?mode=record")
    _rewrite(session_dir, "slow", timeout_ms=1500)
    result = _replay(headless_env.home, headless_env.port, session_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    data, report_json, markdown = _report(result)
    assert data["all_passed"] is True
    click = _click_step(report_json)
    assert click["result"] == "通过"
    assert click["retry_count"] == 1
    assert "自动重试 1 次" in markdown


def test_replay_stops_when_target_never_appears(replay_server: str, headless_env: Config) -> None:
    session_dir = _record(headless_env, replay_server + "?mode=record")
    _rewrite(session_dir, "never", timeout_ms=200)
    started = time.monotonic()
    result = _replay(headless_env.home, headless_env.port, session_dir)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    assert result.returncode == 1, result.stdout + result.stderr
    data, report_json, markdown = _report(result)
    assert data["all_passed"] is False
    assert data["checkpoints_passed"] == 1 and data["checkpoints_total"] == 1
    click = _click_step(report_json)
    assert click["result"] == "失败" and click["retry_count"] == 1
    failed = report_json["failed_step"]
    assert failed["kind"] == "action"
    assert failed["number"] == click["number"]
    assert "开始处理" in failed["step_name"]
    assert failed["retry_count"] == 1
    assert failed["recorded_screenshot"].startswith("screenshots/step_")
    assert failed["failure_screenshot"]
    assert failed["recorded_dom"]
    assert "## 失败步骤" in markdown
    assert "已自动重试 1 次，仍失败" in markdown
    assert "已自动重试 1 次，仍失败" in result.stdout
    assert "../../screenshots/step_" in markdown and "failure_" in markdown
    assert "../../dom/step_" in markdown
    assert elapsed_ms < 10_000
    print(f"NEVER_TARGET_ELAPSED_MS={elapsed_ms} DURATION_MS={data['duration_ms']}")


def test_replay_restarts_an_isolated_browser(replay_server: str, headless_env: Config) -> None:
    cfg = headless_env
    before = cdp.find_browser_process(cfg.port, cfg.user_data_dir)
    assert before is not None
    session_dir = _record(cfg, replay_server + "?mode=record")
    result = _replay(cfg.home, cfg.port, session_dir, no_restart=False)
    assert result.returncode == 0, result.stdout + result.stderr
    data = _stdout_json(result.stdout)
    assert data["all_passed"] is True
    assert data["restart"]["restarted"] is True
    after = cdp.find_browser_process(cfg.port, cfg.user_data_dir)
    assert after is not None and after.pid != before.pid

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        connected = pw.chromium.connect_over_cdp(cfg.cdp_url, no_defaults=True)
        page = connected.contexts[0].pages[0]
        assert "mode=record" in page.url
        assert page.locator("#result").is_visible()


def test_replay_stops_at_the_total_time_limit(replay_server: str, headless_env: Config) -> None:
    session_dir = _record(headless_env, replay_server + "?mode=record")
    _rewrite(session_dir, "never", timeout_ms=200)
    result = _replay(headless_env.home, headless_env.port, session_dir, time_limit=0.001)
    assert result.returncode == 1, result.stdout + result.stderr
    data = _stdout_json(result.stdout)
    assert data["time_limit_exceeded"] is True
    assert data["time_limit_source"] == "override"
    assert data["time_limit_multiplier"] is None
    assert "超过总时限" in data["failed_step"] and "停在第" in data["failed_step"]
    report_json = json.loads(Path(data["report_json"]).read_text(encoding="utf-8"))
    assert report_json["time_limit_exceeded"] is True
    markdown = Path(data["report"]).read_text(encoding="utf-8")
    assert "超过总时限" in markdown and "停在第" in markdown


def test_probe_covers_five_conclusions_without_touching_the_page(replay_server: str, headless_env: Config) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        connected = pw.chromium.connect_over_cdp(headless_env.cdp_url, no_defaults=True)
        context = connected.contexts[0]
        for page in list(context.pages):
            page.close()
        page = context.new_page()
        page.goto(replay_server + "probe.html")
        page.wait_for_selector("#ok")
        before = page.evaluate(
            "() => ({url: location.href, html: document.body.innerHTML, clicked: window.clicked || 0})"
        )
    results = {
        "ok": probe.run_probe(headless_env, ["css", "#ok"], "probe.html"),
        "covered": probe.run_probe(headless_env, ["css", "#covered"], "probe.html"),
        "far": probe.run_probe(headless_env, ["css", "#far"], "probe.html"),
        "missing": probe.run_probe(headless_env, ["text", "不存在"], "probe.html"),
        "multiple": probe.run_probe(headless_env, ["css", ".multi"], "probe.html"),
    }
    with sync_playwright() as pw:
        connected = pw.chromium.connect_over_cdp(headless_env.cdp_url, no_defaults=True)
        page = next(p for p in connected.contexts[0].pages if "probe.html" in p.url)
        after = page.evaluate(
            "() => ({url: location.href, html: document.body.innerHTML, clicked: window.clicked || 0})"
        )
    assert results["ok"]["conclusion"] == "找得到，可以点"
    assert results["covered"]["conclusion"] == "找到了但被挡住"
    assert results["covered"]["blocked_by"] == "div.mask"
    assert results["far"]["conclusion"] == "找到了但在可视区域外"
    assert results["missing"]["conclusion"] == "没找到"
    assert results["multiple"]["conclusion"] == "匹配到多个可见的"
    assert after == before


def test_probe_errors_when_browser_is_not_running(tmp_path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(RuntimeError, match="请先 `jw launch`"):
        probe.run_probe(Config(home=tmp_path, port=port), ["text", "ods"])
