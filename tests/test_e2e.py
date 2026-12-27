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

from jweaver import cdp
from jweaver import recorder
from jweaver.config import Config
from jweaver.platform import PlatformError, chrome_executable
from jweaver.scriptgen import generate_script

pytestmark = pytest.mark.skipif(
    os.environ.get("JWEAVER_E2E") != "1",
    reason="需要真实 Chrome；设置 JWEAVER_E2E=1 才运行",
)

FIXTURES = Path(__file__).parent / "fixtures" / "site"


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self) -> None:
        if not self.path.startswith("/slow-data"):
            super().do_GET()
            return
        time.sleep(3)
        body = "慢数据已加载".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
    if os.environ.get("JWEAVER_E2E_HEADLESS") == "1":
        try:
            executable = chrome_executable()
        except PlatformError as exc:
            pytest.skip(f"需要本机安装 Google Chrome：{exc}")
        profile = home / "chrome-profile"
        profile.mkdir()
        wrapper = home / "chrome-headless.sh"
        wrapper.write_text(
            f'#!/bin/sh\nexec "{executable}" --headless=new --window-size=1600,1200 "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        (home / "config.toml").write_text(
            f'chrome_app = "{wrapper}"\nuser_data_dir = "{profile}"\n', encoding="utf-8"
        )
        port = _free_port()
    else:
        port = int(os.environ.get("JWEAVER_E2E_PORT") or _free_port())
    try:
        yield home, port
    finally:
        _kill_browser(port)
        shutil.rmtree(home, ignore_errors=True)
        assert not home.exists()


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
        _kill_browser(port)


def test_human_typing_and_label_click_generate_one_step_each(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    assert launched["ready"] and launched["cdp_endpoint"] == f"http://127.0.0.1:{port}"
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
        _kill_browser(port)


def test_dialog_choices_are_replayed(chrome, tmp_path: Path) -> None:
    home, port = chrome
    site_copy = tmp_path / "site"
    shutil.copytree(FIXTURES, site_copy)
    site_server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(site_copy)))
    threading.Thread(target=site_server.serve_forever, daemon=True).start()
    site_url = f"http://127.0.0.1:{site_server.server_address[1]}/"
    launched = _cli(home, port, "launch", site_url)
    assert launched["ready"]
    try:
        started = _cli(home, port, "record", "start", "--name", "dialogs")
        assert started["started"] is True

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(site_url)
            page.wait_for_selector("#confirm-btn")

            def answer(dialog):
                if dialog.type == "prompt":
                    dialog.accept("小明")
                else:
                    dialog.accept()

            page.on("dialog", answer)
            page.click("#confirm-btn")
            page.wait_for_timeout(300)
            assert page.locator("#dialog-out").inner_text() == "已确认"
            page.click("#prompt-btn")
            page.wait_for_timeout(300)
            assert page.locator("#dialog-out").inner_text() == "姓名：小明"

        stopped = _cli(home, port, "record", "stop")
        session_dir = Path(stopped["session_dir"])
        events = _events(session_dir)
        closes = [event for event in events if event["type"] == "dialog_close"]
        assert len(closes) == 2
        assert closes[0]["accepted"] is True
        assert closes[1]["accepted"] is True and closes[1]["userInput"] == "小明"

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
        code = script.read_text(encoding="utf-8")
        assert "DIALOGS = [" in code
        assert "'message': '确定提交？'" in code
        assert "'input': '小明'" in code

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            for page in list(browser.contexts[0].pages):
                page.close()

        run = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "完成：" in run.stdout
        assert "[弹窗] confirm: 确定提交？ → 确定" in run.stdout
        assert "[弹窗] prompt: 请输入姓名 → 确定" in run.stdout

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#dialog-out").count())
            assert page.locator("#dialog-out").inner_text() == "姓名：小明"

        html = (site_copy / "index.html").read_text(encoding="utf-8")
        html = html.replace(
            "</body>",
            "<script>document.addEventListener('click', (event) => {"
            "if (event.target && event.target.id === 'confirm-btn') confirm('多余弹窗');"
            "}, true);</script></body>",
        )
        (site_copy / "index.html").write_text(html, encoding="utf-8")
        generated_extra = _cli(
            home,
            port,
            "generate",
            str(session_dir),
            "--output",
            str(session_dir / "generated_script_extra.py"),
            "--cdp-endpoint",
            f"http://127.0.0.1:{port}",
            "--wait-min",
            "0.05",
            "--wait-max",
            "0.15",
        )
        extra_script = Path(generated_extra["script"])
        run_extra = subprocess.run(
            [sys.executable, str(extra_script)],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
        )
        assert run_extra.returncode != 0
        assert "录制里没有这个弹窗" in run_extra.stderr and "多余弹窗" in run_extra.stderr
        assert list((session_dir / "artifacts").glob("*/failed_*.png"))
    finally:
        site_server.shutdown()
        site_server.server_close()
        _kill_browser(port)


def test_icon_buttons_and_label_clicks(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    assert launched["ready"]
    try:
        started = _cli(home, port, "record", "start", "--name", "icons")
        assert started["started"] is True

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(site_server)
            page.wait_for_selector("#icon-save-btn use")
            page.locator("#icon-save-btn use").click()
            page.wait_for_timeout(200)
            page.locator("[aria-label='删除'] use").click()
            page.wait_for_timeout(200)
            page.locator(".css-1q2w3e rect").click()
            page.wait_for_timeout(200)
            page.get_by_text("Development Mode", exact=True).click()
            page.wait_for_timeout(200)
            assert page.locator("#icon-out").inner_text() == "copied"
            assert page.locator("input[value=dev]").is_checked()

        time.sleep(1.5)
        stopped = _cli(home, port, "record", "stop")
        session_dir = Path(stopped["session_dir"])
        events = _events(session_dir)
        clicks = [event for event in events if event["type"] == "click"]
        assert len(clicks) == 5
        assert sum(1 for event in clicks if event.get("owner")) == 3

        from jweaver.echoes import find_echoes

        assert sorted(find_echoes(events).values()) == ["同一次点击", "同一次点击"]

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
        assert generated["steps"] == 5
        assert generated["unstable_steps"] == [4]
        code = Path(generated["script"]).read_text(encoding="utf-8")
        assert "# 步骤 2：点击「保存」" in code
        assert "# 步骤 3：点击「删除」" in code
        assert "# 步骤 4：点击「图标按钮」" in code
        assert "# 步骤 5：点击「Development Mode」" in code
        assert code.count("# ⚠ 定位不稳：只靠临时浮层或页面位置定位") == 1
        assert "定位不稳，靠临时浮层或页面位置查找" in (session_dir / "timeline.md").read_text(encoding="utf-8")

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            for page in list(browser.contexts[0].pages):
                page.close()

        run = subprocess.run(
            [sys.executable, str(generated["script"])],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
        )
        assert run.returncode == 0, run.stdout + run.stderr
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#icon-out").count())
            assert page.locator("#icon-out").inner_text() == "copied"
            assert page.locator("input[value=dev]").is_checked()
    finally:
        _kill_browser(port)


def test_row_items_and_slow_checkpoint(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    assert launched["ready"]
    try:
        started = _cli(home, port, "record", "start", "--name", "rows")
        assert started["started"] is True

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(site_server)
            page.wait_for_selector("#datasets li")
            page.locator("#datasets li").nth(1).locator(".ds-type").click()
            page.wait_for_timeout(200)
            assert page.locator("#detail").inner_text() == "已打开：数据集 B"
            page.click("#load-slow")
            page.wait_for_timeout(4500)
            assert page.locator("#slow-out").inner_text() == "慢数据已加载"
            page.wait_for_selector("#__jweaver_ui button")
            page.locator("#__jweaver_ui span").nth(1).click()
            page.click("#__jweaver_ui button")
            page.wait_for_timeout(600)

        time.sleep(1.5)
        stopped = _cli(home, port, "record", "stop")
        session_dir = Path(stopped["session_dir"])
        events = _events(session_dir)
        row_click = next(event for event in events if event["type"] == "click" and event.get("item"))
        assert row_click["item"]["text"] == "数据集 B" and row_click["item"]["tag"] == "li"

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
        assert generated["steps"] == 4 and generated["checkpoints"] == 1
        assert generated["unstable_steps"] == []
        code = Path(generated["script"]).read_text(encoding="utf-8")
        assert "# 步骤 2：在「数据集 B」这一行点击「PostgreSQL」" in code
        assert "# 步骤 3：点击「加载慢数据」" in code
        assert "# 步骤 4：关键节点「关键节点 1」" in code
        step_2 = code[code.index("def step_02"):code.index("def step_03")]
        assert step_2.index("('item', {'row': '#datasets > li', 'text': '数据集 B'") < step_2.index("('role', 'link', 'PostgreSQL')")

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            for page in list(browser.contexts[0].pages):
                page.close()

        replay_started = time.time()
        run = subprocess.run(
            [sys.executable, str(generated["script"])],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "[关键节点] 关键节点 1" in run.stdout
        shot = next((session_dir / "artifacts").glob("*/01_*.png"))
        assert shot.stat().st_mtime - replay_started < 2.5
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#detail").count())
            assert page.locator("#detail").inner_text() == "已打开：数据集 B"
            page.wait_for_function("document.getElementById('slow-out').textContent === '慢数据已加载'", timeout=5_000)
            assert page.locator("#slow-out").inner_text() == "慢数据已加载"
    finally:
        _kill_browser(port)


def _run_pointer_fallback_flow(cfg: Config, site_server: str, port: int) -> None:
    started = recorder.start(cfg, name="pointer")
    assert started["started"] is True
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(site_server)
            page.wait_for_selector("#task-node")
            page.click("#task-node")
            page.wait_for_function("document.getElementById('task-out').textContent === '任务已打开'")
            page.wait_for_timeout(200)
            page.wait_for_selector("#entry")
            page.click("#entry")
            page.wait_for_selector("#btn2")
            page.wait_for_timeout(300)

        stopped = recorder.stop(cfg)
        session_dir = Path(stopped["session_dir"])
        events = _events(session_dir)
        pointer_click = next(
            event for event in events if event["type"] == "click" and event.get("pointer") is True
        )
        assert (pointer_click.get("el") or {}).get("id") == "task-node"
        entry_click = next(
            event
            for event in events
            if event["type"] == "click" and (event.get("el") or {}).get("id") == "entry"
        )
        assert "pointer" not in entry_click
        navigation = next(
            event for event in events if event["type"] == "navigation" and event["url"].endswith("next.html")
        )
        assert 0 <= navigation["t"] - entry_click["t"] <= 5_000

        generated = generate_script(
            session_dir,
            cdp_endpoint=f"http://127.0.0.1:{port}",
            wait_min=0.05,
            wait_max=0.15,
        )
        code = Path(generated["script"]).read_text(encoding="utf-8")
        assert "# 步骤 2：点击「打开任务」" in code
        assert "# 步骤 3：点击「完整名称的入口」" in code
        assert "# 点击后页面会跳转；目标找不到时直接打开" in code
        step_3 = code[code.index("def step_03"):code.index("STEPS = [")]
        assert "直接打开跳转后的地址" in step_3

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            for page in list(browser.contexts[0].pages):
                page.close()

        run = subprocess.run(
            [sys.executable, str(generated["script"])],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "直接打开跳转后的地址" in run.stdout
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.url.endswith("next.html"))
            assert page.title() == "第二页"
            assert page.locator("#btn2").count() == 1
    finally:
        try:
            recorder.stop(cfg)
        except Exception:
            pass


def test_pointer_press_and_navigation_fallback_headless(site_server: str, headless_chrome) -> None:
    home = Path(tempfile.mkdtemp(prefix="jweaver-e2e-"))
    cfg = Config(home=home, port=headless_chrome.port, user_data_dir=headless_chrome.profile)
    try:
        _run_pointer_fallback_flow(cfg, site_server, headless_chrome.port)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_first_visible_match_clicks_the_visible_duplicate_headless(site_server: str, headless_chrome) -> None:
    from jweaver.session import RecordingSession

    home = Path(tempfile.mkdtemp(prefix="jweaver-e2e-"))
    try:
        session = RecordingSession(home / "sessions" / "visible", port=headless_chrome.port)
        session.emit("session_start", port=headless_chrome.port, t=1_000)
        session.emit("page_open", page="p1", url=site_server, title="jweaver 实验页", t=1_100)
        session.emit("click", page="p1", url=site_server, el={"tag": "span", "text": "Scheduled Task", "attrs": {}}, t=1_200)
        session.emit("checkpoint", page="p1", url=site_server, title="jweaver 实验页", label="打开任务", t=1_300)
        session.close()

        generated = generate_script(
            session.dir,
            cdp_endpoint=f"http://127.0.0.1:{headless_chrome.port}",
            wait_min=0.05,
            wait_max=0.15,
        )
        code = Path(generated["script"]).read_text(encoding="utf-8")
        assert generated["unstable_steps"] == []
        assert "('text', 'Scheduled Task', '')" in code
        assert "filter(visible=True).first" in code

        run = subprocess.run(
            [sys.executable, str(generated["script"])],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "元素未出现" not in run.stdout + run.stderr
        assert "[步骤 2] 点击「Scheduled Task」" in run.stdout

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{headless_chrome.port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#dup-out").count())
            assert page.locator("#dup-out").inner_text() == "visible clicked"
            assert page.locator("#menu-templates span").is_hidden()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_hash_route_navigation_replays_to_the_right_view_headless(site_server: str, headless_chrome) -> None:
    from jweaver.session import RecordingSession

    home = Path(tempfile.mkdtemp(prefix="jweaver-e2e-"))
    try:
        session = RecordingSession(home / "sessions" / "route", port=headless_chrome.port)
        session.emit("session_start", port=headless_chrome.port, t=1_000)
        session.emit("page_open", page="p1", url=site_server + "#/tasks", title="jweaver 实验页", t=1_100)
        session.emit("click", page="p1", url=site_server + "#/tasks", el={"tag": "button", "role": "button", "text": "点我", "attrs": {}}, t=1_200)
        session.emit("navigation", page="p1", url=site_server + "#/datasets", t=5_000)
        session.emit("checkpoint", page="p1", url=site_server + "#/datasets", title="jweaver 实验页", label="数据集视图", t=5_100)
        session.close()

        generated = generate_script(
            session.dir,
            cdp_endpoint=f"http://127.0.0.1:{headless_chrome.port}",
            wait_min=0.05,
            wait_max=0.15,
        )
        code = Path(generated["script"]).read_text(encoding="utf-8")
        assert generated["start_url"] == site_server + "#/tasks"
        assert f"START_URL = '{site_server}#/tasks'" in code
        assert f"target_url = '{site_server}#/datasets'" in code
        assert "if page_route(page.url) != page_route(target_url):" in code

        run = subprocess.run(
            [sys.executable, str(generated["script"])],
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "[步骤 3] 导航到" in run.stdout

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{headless_chrome.port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#route-view").count())
            assert page.url == site_server + "#/datasets"
            assert page.locator("#route-view").inner_text() == "数据集视图"
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_pointer_press_and_navigation_fallback_headed(site_server: str, chrome) -> None:
    home, port = chrome
    launched = _cli(home, port, "launch", site_server)
    assert launched["ready"]
    cfg = Config(home=home, port=port, user_data_dir=home / "chrome-profile")
    try:
        _run_pointer_fallback_flow(cfg, site_server, port)
    finally:
        _kill_browser(port)
