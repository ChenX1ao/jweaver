import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jweaver import report
from jweaver.scriptgen import generate_script
from jweaver.scriptgen import build_steps
from jweaver.session import RecordingSession


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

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


def _serve(directory: Path) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(directory)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _run(script: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        env={**os.environ, **(env or {})},
    )


def _out_text(context) -> str:
    for page in context.pages:
        try:
            if page.locator("#out").count():
                return page.locator("#out").inner_text()
        except Exception:
            pass
    return ""


def _write_session(directory: Path) -> RecordingSession:
    session = RecordingSession(directory, port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "button", "role": "button", "text": "点我", "attrs": {"data-testid": "submit"}},
        t=1_200,
    )
    session.emit(
        "input",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "input", "type": "text", "role": "textbox", "label": "用户名", "attrs": {}},
        value="小明",
        t=1_300,
    )
    session.emit(
        "input",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "input", "type": "password", "label": "密码", "attrs": {}},
        value="******",
        masked=True,
        t=1_400,
    )
    session.emit("checkpoint", page="p1", url="http://127.0.0.1:8000/", label="填写完成", t=1_500)
    session.emit("session_end", t=1_600)
    session.close()
    return session


def test_generate_script_builds_a_runnable_script(tmp_path: Path) -> None:
    session = _write_session(tmp_path / "s")
    result = generate_script(session.dir)
    script = Path(result["script"])
    code = script.read_text(encoding="utf-8")
    compile(code, str(script), "exec")
    assert result["steps"] == 5 and result["checkpoints"] == 1
    assert "CDP_ENDPOINT = 'http://127.0.0.1:9821'" in code
    assert "BASE_URL = 'http://127.0.0.1:8000/'" in code
    assert "# 步骤 2：点击「点我」" in code
    assert "('role', 'button', '点我')" in code
    assert "('testid', 'submit', 'data-testid')" in code
    assert "SECRET_ENV = {'密码': 'JWEAVER_INPUT_1'}" in code
    assert "checkpoint(page, '填写完成'" in code
    assert "CHECKPOINTS = [" in code and "'texts': []" in code
    assert "DESCRIPTIONS = {}" in code
    assert "wait_for_selector(page, [" in code
    assert "human_wait(page)" in code


def test_generate_script_handles_tabs_navigation_and_scroll(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    session.emit("page_open", page="p2", url="http://127.0.0.1:8000/next", title="第二页", t=1_200)
    session.emit("click", page="p2", url="http://127.0.0.1:8000/next", el={"tag": "button", "role": "button", "text": "第二页按钮", "attrs": {}}, t=1_300)
    session.emit("page_close", page="p2", t=1_400)
    session.emit("scroll", page="p1", x=0, y=600, t=1_500)
    session.emit("navigation", page="p1", url="http://127.0.0.1:8000/next", t=5_000)
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    compile(code, "x", "exec")
    assert "ensure_page(pages, context, 'p2', 'http://127.0.0.1:8000/next')" in code
    assert "pages.pop('p2', None)" in code
    assert "window.scrollTo(0, 600)" in code
    assert "page.goto(target_url" in code


def test_generate_script_adds_fallback_for_click_that_navigates(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "a", "role": "link", "text": "完整名称的入口", "attrs": {}},
        t=1_200,
    )
    session.emit("navigation", page="p1", url="http://127.0.0.1:8000/next.html", t=1_300)
    session.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/next.html",
        el={"tag": "button", "id": "btn2", "role": "button", "text": "第二页按钮", "attrs": {}},
        t=1_400,
    )
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    compile(code, "x", "exec")
    steps, _, _ = build_steps(report.read_events(session.dir), "http://127.0.0.1:8000/")
    assert steps[1].fallback_url == "http://127.0.0.1:8000/next.html"
    assert steps[2].fallback_url == ""
    assert "# 点击后页面会跳转；目标找不到时直接打开 http://127.0.0.1:8000/next.html" in code
    step_2 = code[code.index("def step_02"):code.index("def step_03")]
    step_3 = code[code.index("def step_03"):code.index("STEPS = [")]
    assert "直接打开跳转后的地址" in step_2
    assert "page.goto('http://127.0.0.1:8000/next.html'" in step_2
    assert "直接打开跳转后的地址" not in step_3


def test_generate_script_fallback_when_click_url_already_changed(tmp_path: Path) -> None:
    changed = RecordingSession(tmp_path / "changed", port=9821)
    changed.emit("session_start", port=9821, t=1_000)
    changed.emit("page_open", page="p1", url="chrome://new-tab-page/", title="新标签页", t=1_100)
    changed.emit(
        "click",
        page="p1",
        url="https://system.example/home",
        el={"tag": "a", "role": "link", "text": "快捷方式", "attrs": {}},
        t=1_200,
    )
    changed.close()

    result = generate_script(changed.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    compile(code, "x", "exec")
    steps, _, _ = build_steps(report.read_events(changed.dir), "https://system.example/home")
    assert steps[1].fallback_url == "https://system.example/home"
    assert "# 点击后页面会跳转；目标找不到时直接打开 https://system.example/home" in code
    step_2 = code[code.index("def step_02"):code.index("STEPS = [")]
    assert "直接打开跳转后的地址" in step_2
    assert "page.goto('https://system.example/home'" in step_2

    same = RecordingSession(tmp_path / "same", port=9821)
    same.emit("session_start", port=9821, t=1_000)
    same.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    same.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "a", "role": "link", "text": "快捷方式", "attrs": {}},
        t=1_200,
    )
    same.close()

    result = generate_script(same.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "直接打开跳转后的地址" not in code
    steps, _, _ = build_steps(report.read_events(same.dir), "http://127.0.0.1:8000/")
    assert all(not step.fallback_url for step in steps)


def test_generate_script_navigation_fallback_conditions(tmp_path: Path) -> None:
    def session_with(name: str, nav_t: int, nav_url: str, nav_page: str = "p1") -> RecordingSession:
        session = RecordingSession(tmp_path / name, port=9821)
        session.emit("session_start", port=9821, t=1_000)
        session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
        session.emit(
            "click",
            page="p1",
            url="http://127.0.0.1:8000/",
            el={"tag": "a", "role": "link", "text": "入口", "attrs": {}},
            t=1_200,
        )
        session.emit("navigation", page=nav_page, url=nav_url, t=nav_t)
        session.close()
        return session

    cases = [
        session_with("slow", 6_201, "http://127.0.0.1:8000/next.html"),
        session_with("same", 1_300, "http://127.0.0.1:8000/"),
        session_with("tab", 1_300, "http://127.0.0.1:8000/next.html", "p2"),
    ]
    for session in cases:
        result = generate_script(session.dir)
        code = Path(result["script"]).read_text(encoding="utf-8")
        compile(code, "x", "exec")
        assert "直接打开跳转后的地址" not in code, session.dir
        steps, _, _ = build_steps(report.read_events(session.dir), "http://127.0.0.1:8000/")
        assert all(not step.fallback_url for step in steps), session.dir

    old = RecordingSession(tmp_path / "old", port=9821)
    old.emit("session_start", port=9821, t=1_000)
    old.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    old.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "button", "role": "button", "text": "点我", "attrs": {}},
        t=1_200,
    )
    old.close()
    result = generate_script(old.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "直接打开跳转后的地址" not in code


def test_generate_script_fallback_uses_timestamps_not_file_order(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=900)
    session.emit("page_enter", page="p1", url="http://127.0.0.1:8000/", title="起始页", t=1_000)
    session.emit("page_open", page="p2", url="chrome://new-tab-page/", title="新标签页", t=1_100)
    session.emit("page_enter", page="p2", url="chrome://new-tab-page/", title="新标签页", t=1_200)
    session.emit("navigation", page="p2", url="https://system.example/", t=2_000)
    session.emit("page_enter", page="p2", url="https://system.example/", title="站点首页", t=2_100)
    session.emit("navigation", page="p2", url="https://system.example/home", t=2_200)
    session.emit("navigation", page="p2", url="https://system.example/home", t=2_300)
    session.emit("page_enter", page="p2", url="https://system.example/home", title="系统", t=2_400)
    session.emit(
        "click",
        page="p2",
        url="https://system.example/home",
        el={"tag": "a", "role": "link", "text": "快捷方式", "attrs": {}},
        t=1_500,
    )
    session.emit("checkpoint", page="p2", url="https://system.example/home", label="进入系统", t=2_500)
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    compile(code, "x", "exec")
    steps, _, _ = build_steps(report.read_events(session.dir), result["base_url"])
    click_steps = [step for step in steps if step.kind == "click"]
    assert len(click_steps) == 1
    assert click_steps[0].fallback_url == "https://system.example/home"
    assert "# 点击后页面会跳转；目标找不到时直接打开 https://system.example/home" in code
    assert "page.goto('https://system.example/home'" in code


def test_generate_script_fallback_for_late_click_and_bounded_window(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=900)
    session.emit("page_open", page="p2", url="chrome://new-tab-page/", title="新标签页", t=2_500)
    session.emit("page_enter", page="p2", url="chrome://new-tab-page/", title="新标签页", t=2_600)
    session.emit("navigation", page="p2", url="https://system.example/", t=2_680)
    session.emit("page_enter", page="p2", url="https://system.example/", title="站点首页", t=2_700)
    session.emit("navigation", page="p2", url="https://system.example/home", t=4_400)
    session.emit("navigation", page="p2", url="https://system.example/home", t=4_430)
    session.emit("page_enter", page="p2", url="https://system.example/home", title="系统", t=4_450)
    session.emit(
        "click",
        page="p2",
        url="https://system.example/home",
        el={"tag": "a", "role": "link", "text": "快捷方式", "attrs": {}},
        t=6_000,
    )
    session.emit("checkpoint", page="p2", url="https://system.example/home", title="系统", label="关键节点 1", t=7_640)
    session.emit(
        "click",
        page="p2",
        url="https://system.example/home",
        el={"tag": "a", "role": "link", "text": "下一步", "attrs": {}},
        t=10_000,
    )
    session.emit("navigation", page="p2", url="https://system.example/next", t=10_960)
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    compile(code, "x", "exec")
    steps, _, _ = build_steps(report.read_events(session.dir), result["base_url"])
    assert [step.fallback_url for step in steps if step.kind == "click"] == [
        "https://system.example/home",
        "https://system.example/next",
    ]
    assert all(not step.fallback_url for step in steps if step.kind == "checkpoint")
    step_3 = code[code.index("def step_03"):code.index("def step_04")]
    step_5 = code[code.index("def step_05"):code.index("STEPS = [")]
    assert "# 点击后页面会跳转；目标找不到时直接打开 https://system.example/home" in step_3
    assert "page.goto('https://system.example/home'" in step_3
    assert "system.example/next" not in step_3
    assert "page.goto('https://system.example/next'" in step_5


def test_generate_script_keeps_hash_route_in_urls(tmp_path: Path) -> None:
    base = "http://127.0.0.1:8000/index.html"
    session = RecordingSession(tmp_path / "routed", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=base + "#/tasks", title="任务", t=1_100)
    session.emit("click", page="p1", url=base + "#/tasks", el={"tag": "button", "role": "button", "text": "点我", "attrs": {}}, t=1_200)
    session.emit("navigation", page="p1", url=base + "#/tasks", t=1_300)
    session.emit("navigation", page="p1", url=base + "#/datasets", t=5_000)
    session.emit("checkpoint", page="p1", url=base + "#/datasets", title="数据集", label="数据集", t=5_100)
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    compile(code, "x", "exec")
    assert result["start_url"] == base + "#/tasks"
    assert result["base_url"] == base
    assert "BASE_URL = 'http://127.0.0.1:8000/index.html'" in code
    assert "START_URL = 'http://127.0.0.1:8000/index.html#/tasks'" in code
    step_1 = code[code.index("def step_01"):code.index("def step_02")]
    assert "ensure_page(pages, context, 'p1', START_URL)" in step_1
    steps, _, _ = build_steps(report.read_events(session.dir), result["base_url"], result["start_url"])
    assert [step.kind for step in steps] == ["open", "click", "navigation", "checkpoint"]
    assert steps[2].title == "导航到 http://127.0.0.1:8000/index.html#/datasets"
    step_3 = code[code.index("def step_03"):code.index("def step_04")]
    assert "target_url = 'http://127.0.0.1:8000/index.html#/datasets'" in step_3
    assert "if page_route(page.url) != page_route(target_url):" in step_3
    assert "checkpoint(page, '数据集', expected_url='http://127.0.0.1:8000/index.html#/datasets'" in code

    quick = RecordingSession(tmp_path / "quick", port=9821)
    quick.emit("session_start", port=9821, t=1_000)
    quick.emit("page_open", page="p1", url=base + "#/tasks", title="任务", t=1_100)
    quick.emit("click", page="p1", url=base + "#/tasks", el={"tag": "a", "role": "link", "text": "任务 42", "attrs": {}}, t=1_200)
    quick.emit("navigation", page="p1", url=base + "#/tasks/42", t=1_400)
    quick.emit("checkpoint", page="p1", url=base + "#/tasks/42", title="任务 42", label="任务 42", t=1_500)
    quick.close()
    result = generate_script(quick.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    steps, _, _ = build_steps(report.read_events(quick.dir), result["base_url"], result["start_url"])
    assert [step.kind for step in steps] == ["open", "click", "checkpoint"]
    assert steps[1].fallback_url == base + "#/tasks/42"
    assert f"page.goto('{base}#/tasks/42'" in code
    assert "导航到" not in code

    old = RecordingSession(tmp_path / "old", port=9821)
    old.emit("session_start", port=9821, t=1_000)
    old.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    old.emit("click", page="p1", url="http://127.0.0.1:8000/", el={"tag": "button", "role": "button", "text": "点我", "attrs": {}}, t=1_200)
    old.close()
    result = generate_script(old.dir)
    assert result["start_url"] == result["base_url"] == "http://127.0.0.1:8000/"
    assert "START_URL = 'http://127.0.0.1:8000/'" in Path(result["script"]).read_text(encoding="utf-8")


def test_pointer_trace_events_are_ignored_everywhere(tmp_path: Path) -> None:
    from jweaver import report

    url = "http://127.0.0.1:8000/"
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
    session.emit("pointer_trace", page="p1", url=url, phase="down", x=1, y=2, el="div", t=1_150)
    session.emit("click", page="p1", url=url, el={"tag": "button", "role": "button", "text": "点我", "attrs": {}}, t=1_200)
    session.emit(
        "pointer_trace",
        page="p1",
        url=url,
        phase="up",
        x=1,
        y=2,
        el="div",
        connected=True,
        under="div",
        selection=False,
        click=True,
        t=1_210,
    )
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["steps"] == 2 and result["skipped"] == {}
    assert "pointer_trace" not in code and "未生成动作的事件" not in code
    assert "# 步骤 2：点击「点我」" in code

    report.write_reports(session.dir, {"port": 9821})
    markdown = (session.dir / "timeline.md").read_text(encoding="utf-8")
    html = (session.dir / "timeline.html").read_text(encoding="utf-8")
    assert "pointer_trace" not in markdown and "pointer_trace" not in html
    assert "| 点击 | 点我 | - |" in markdown


def test_generate_script_deduplicates_echo_events(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "button", "role": "button", "text": "点我", "attrs": {}},
        t=1_200,
    )
    name = {"tag": "input", "id": "name", "type": "text", "role": "textbox", "label": "用户名", "attrs": {}}
    session.emit("input", page="p1", url="http://127.0.0.1:8000/", el=name, value="小明", t=1_300)
    session.emit("change", page="p1", url="http://127.0.0.1:8000/", el=name, value="小明", t=1_400)
    agree = {"tag": "input", "id": "agree", "type": "checkbox", "role": "checkbox", "label": "同意条款", "attrs": {}}
    session.emit("click", page="p1", url="http://127.0.0.1:8000/", el=agree, t=1_500)
    session.emit("change", page="p1", url="http://127.0.0.1:8000/", el=agree, checked=True, value="on", t=1_600)
    city = {
        "tag": "select",
        "id": "city",
        "type": "select-one",
        "role": "combobox",
        "label": "城市 北京 上海",
        "text": "北京 上海",
        "attrs": {},
    }
    session.emit(
        "change",
        page="p1",
        url="http://127.0.0.1:8000/",
        el=city,
        value="sh",
        selectedText="上海",
        t=1_700,
    )
    session.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "a", "id": "lnk", "role": "link", "text": "去第二页", "attrs": {}},
        t=1_800,
    )
    session.emit("checkpoint", page="p1", url="http://127.0.0.1:8000/", label="关键节点 1", t=1_900)
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    compile(code, "x", "exec")
    assert result["steps"] == 7
    assert result["skipped"] == {"change": 2}
    assert "# 步骤 3：在「用户名」输入 小明" in code
    assert "在「用户名」改动" not in code
    assert "# 步骤 4：点击「同意条款」" in code
    assert "勾选「同意条款」" not in code
    assert "# 步骤 5：在「城市」选择 上海" in code
    assert "('role', 'combobox', '城市')" in code


def test_generate_script_merges_select_click_into_change(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    city = {"tag": "select", "id": "city", "type": "select-one", "role": "combobox", "label": "城市", "attrs": {}}
    session.emit("click", page="p1", url="http://127.0.0.1:8000/", el=city, t=1_200)
    session.emit(
        "change",
        page="p1",
        url="http://127.0.0.1:8000/",
        el=city,
        value="sh",
        selectedText="上海",
        t=1_300,
    )
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["steps"] == 2
    assert result["skipped"] == {"click": 1}
    assert "# 步骤 2：点击「城市」" not in code
    assert "# 步骤 2：在「城市」选择 上海" in code


def test_generate_script_keeps_keyboard_checkbox_change(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    agree = {"tag": "input", "id": "agree", "type": "checkbox", "role": "checkbox", "label": "同意条款", "attrs": {}}
    session.emit(
        "change",
        page="p1",
        url="http://127.0.0.1:8000/",
        el=agree,
        checked=True,
        value="on",
        t=1_200,
    )
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["steps"] == 2
    assert "# 步骤 2：勾选「同意条款」" in code
    assert "target.set_checked(True)" in code


def test_generate_script_collapses_label_and_input_clicks(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    label = {"tag": "label", "text": "同意条款", "attrs": {"for": "agree"}}
    agree = {"tag": "input", "id": "agree", "type": "checkbox", "role": "checkbox", "label": "同意条款", "attrs": {}}
    session.emit("click", page="p1", url="http://127.0.0.1:8000/", el=label, t=1_200)
    session.emit("click", page="p1", url="http://127.0.0.1:8000/", el=agree, t=1_201)
    session.emit("change", page="p1", url="http://127.0.0.1:8000/", el=agree, checked=True, value="on", t=1_202)
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["steps"] == 2
    assert result["skipped"] == {"click": 1, "change": 1}
    assert "# 步骤 2：点击「同意条款」" in code
    assert "set_checked" not in code


def test_generate_script_ignores_failed_navigation_for_base_url(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("navigation", page="p1", url="chrome-error://chromewebdata/", t=1_050)
    session.emit("page_enter", page="p1", url="chrome-error://chromewebdata/", title="", t=1_060)
    session.emit("navigation", page="p1", url="http://127.0.0.1:8000/", t=1_100)
    session.emit("click", page="p1", url="http://127.0.0.1:8000/", el={"tag": "button", "role": "button", "text": "点我", "attrs": {}}, t=1_200)
    session.emit("session_end", t=1_300)
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["base_url"] == "http://127.0.0.1:8000/"
    assert "chrome-error://" not in code


def test_generate_script_rejects_invalid_sessions(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="没有 events.jsonl"):
        generate_script(tmp_path)


def test_generate_script_uses_output_path(tmp_path: Path) -> None:
    session = _write_session(tmp_path / "s")
    target = tmp_path / "out" / "demo.py"
    result = generate_script(session.dir, output=target)
    assert result["script"] == str(target)
    assert target.is_file()
    result_dir = generate_script(session.dir, output=tmp_path / "out")
    assert result_dir["script"] == str(tmp_path / "out" / "generated_script.py")


def test_generate_script_lists_dialog_choices(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "button", "id": "b", "role": "button", "text": "go", "attrs": {}},
        t=1_200,
    )
    session.emit(
        "dialog_open",
        page="p1",
        url="http://127.0.0.1:8000/",
        dialogType="confirm",
        message="确定提交？",
        t=1_210,
    )
    session.emit("dialog_close", page="p1", accepted=True, t=1_220)
    session.emit(
        "dialog_open",
        page="p1",
        url="http://127.0.0.1:8000/",
        dialogType="prompt",
        message="请输入姓名",
        t=1_230,
    )
    session.emit("dialog_close", page="p1", accepted=True, userInput="小明", t=1_240)
    session.emit(
        "dialog_open",
        page="p1",
        url="http://127.0.0.1:8000/",
        dialogType="prompt",
        message="请输入密码",
        t=1_250,
    )
    session.emit("dialog_close", page="p1", accepted=True, userInput="******", t=1_260)
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "DIALOGS = [" in code
    assert "'type': 'confirm'" in code
    assert "'message': '确定提交？'" in code
    assert "'accept': True" in code
    assert "'input': '小明'" in code
    assert "'input_label': '弹窗 3'" in code
    assert "SECRET_ENV = {'弹窗 3': 'JWEAVER_INPUT_DIALOG_3'}" in code


def test_generate_script_has_empty_dialog_list_without_dialogs(tmp_path: Path) -> None:
    session = _write_session(tmp_path / "s")
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "DIALOGS = []" in code


def _dialog_session(directory: Path, url: str, prompt_text: str = "小明") -> RecordingSession:
    session = RecordingSession(directory, port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "button", "id": "b", "role": "button", "text": "go", "attrs": {}},
        t=1_200,
    )
    session.emit(
        "dialog_open",
        page="p1",
        url=url,
        dialogType="prompt",
        message="请输入姓名",
        t=1_210,
    )
    session.emit("dialog_close", page="p1", accepted=True, userInput=prompt_text, t=1_220)
    session.close()
    return session


def test_generated_script_fills_prompt_input(headless_chrome, tmp_path: Path) -> None:
    port = headless_chrome.port
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        "<meta charset=\"utf-8\"><button id=\"b\" onclick=\"document.getElementById('out').textContent="
        "'姓名：'+prompt('请输入姓名')\">go</button><p id=\"out\"></p>",
        encoding="utf-8",
    )
    server = _serve(site)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    session = _dialog_session(tmp_path / "s", url)
    try:
        result = generate_script(
            session.dir,
            cdp_endpoint=f"http://127.0.0.1:{port}",
            wait_min=0.01,
            wait_max=0.02,
        )
        run = _run(Path(result["script"]))
        assert run.returncode == 0, run.stdout + run.stderr
        assert "[弹窗] prompt: 请输入姓名 → 确定" in run.stdout
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#out").count())
            assert page.locator("#out").inner_text() == "姓名：小明"
    finally:
        server.shutdown()
        server.server_close()


def test_generated_script_stops_on_unexpected_dialog(headless_chrome, tmp_path: Path) -> None:
    port = headless_chrome.port
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        "<meta charset=\"utf-8\"><button id=\"b\" onclick=\"confirm('多余弹窗')\">go</button>",
        encoding="utf-8",
    )
    server = _serve(site)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "button", "id": "b", "role": "button", "text": "go", "attrs": {}},
        t=1_200,
    )
    session.close()
    try:
        result = generate_script(
            session.dir,
            cdp_endpoint=f"http://127.0.0.1:{port}",
            wait_min=0.01,
            wait_max=0.02,
        )
        run = _run(Path(result["script"]))
        assert run.returncode != 0
        assert "录制里没有这个弹窗" in run.stderr and "多余弹窗" in run.stderr
        assert list((session.dir / "artifacts").glob("*/failed_*.png"))
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.url.startswith(url))
            page.wait_for_function("1 + 1 === 2", timeout=3_000)
    finally:
        server.shutdown()
        server.server_close()


def test_generated_script_reads_masked_prompt_from_env(headless_chrome, tmp_path: Path) -> None:
    port = headless_chrome.port
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        "<meta charset=\"utf-8\"><button id=\"b\" onclick=\"document.getElementById('out').textContent="
        "'密码：'+prompt('请输入密码')\">go</button><p id=\"out\"></p>",
        encoding="utf-8",
    )
    server = _serve(site)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "button", "id": "b", "role": "button", "text": "go", "attrs": {}},
        t=1_200,
    )
    session.emit(
        "dialog_open",
        page="p1",
        url=url,
        dialogType="prompt",
        message="请输入密码",
        t=1_210,
    )
    session.emit("dialog_close", page="p1", accepted=True, userInput="******", t=1_220)
    session.close()
    try:
        result = generate_script(
            session.dir,
            cdp_endpoint=f"http://127.0.0.1:{port}",
            wait_min=0.01,
            wait_max=0.02,
        )
        code = Path(result["script"]).read_text(encoding="utf-8")
        assert "'input_label': '弹窗 1'" in code
        assert "SECRET_ENV = {'弹窗 1': 'JWEAVER_INPUT_DIALOG_1'}" in code
        run = _run(Path(result["script"]), {"JWEAVER_INPUT_DIALOG_1": "秘密"})
        assert run.returncode == 0, run.stdout + run.stderr
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#out").count())
            assert page.locator("#out").inner_text() == "密码：秘密"
    finally:
        server.shutdown()
        server.server_close()


def _icon_session(directory: Path) -> RecordingSession:
    url = "http://127.0.0.1:8000/"
    session = RecordingSession(directory, port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "use", "attrs": {"href": "#icon-save"}, "path": "body > button > svg > use", "rect": {}, "attrs": {"href": "#icon-save"}},
        owner={"tag": "button", "role": "button", "title": "保存", "id": "icon-save-btn", "attrs": {}},
        t=1_200,
    )
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "use", "attrs": {"href": "#icon-trash"}, "path": "body > button:nth-of-type(2) > svg > use", "rect": {}},
        owner={"tag": "button", "role": "button", "ariaLabel": "删除", "attrs": {"data-action": "delete-row"}},
        t=1_400,
    )
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "rect", "attrs": {}, "path": "body > button:nth-of-type(3) > svg > rect", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
        owner={"tag": "button", "role": "button", "cls": "css-1q2w3e", "attrs": {}},
        t=1_600,
    )
    session.emit("click", page="p1", url=url, el={"tag": "div", "attrs": {}, "path": "body > div", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}}, t=1_800)
    session.close()
    return session


def test_generate_script_names_icon_buttons_and_marks_positional_steps(tmp_path: Path) -> None:
    session = _icon_session(tmp_path / "s")
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "# 步骤 2：点击「保存」" in code
    assert "# 步骤 3：点击「删除」" in code
    assert "# 步骤 4：点击「图标按钮」" in code
    assert "# 步骤 5：点击「图标按钮」" in code
    assert "「div」" not in code and "「rect」" not in code and "「use」" not in code
    assert "('role', 'button', '保存')" in code
    assert "('title', '保存', '')" in code
    assert "('css', '#icon-save-btn', '')" in code
    assert "('data', 'delete-row', 'data-action')" in code
    assert code.count("# ⚠ 定位不稳：只靠临时浮层或页面位置定位") == 2
    assert result["unstable_steps"] == [4, 5]
    assert result["unclear_steps"] == {}
    assert "# 录制截图：" not in code
    compile(code, "generated", "exec")


def test_step_name_priority_text_title_owner_then_icon() -> None:
    from jweaver.locators import element_name

    owner = {"tag": "button", "role": "button", "text": "所属按钮", "title": "提示"}
    assert element_name({"tag": "span", "text": "可见文字"}, owner) == "可见文字"
    assert element_name({"tag": "span", "title": "提示文字"}, owner) == "提示文字"
    assert element_name({"tag": "use", "attrs": {"href": "#icon-save"}}, owner) == "所属按钮"
    assert element_name({"tag": "use", "attrs": {"href": "#icon-save"}}, {"tag": "button", "title": "保存"}) == "保存"
    assert element_name({"tag": "rect", "attrs": {}}, owner) == "所属按钮"
    assert element_name({"tag": "rect", "attrs": {}}, {"tag": "div", "role": "tab", "title": "SQL"}) == "SQL"
    assert element_name({"tag": "use", "attrs": {"href": "#icon-save"}}) == "save"
    assert element_name({"tag": "use", "attrs": {"xlink:href": "#icon_trash"}}) == "trash"
    assert element_name({"tag": "rect", "attrs": {}}) == ""


def test_owner_locators_prefer_role_name_and_skip_unstable_classes() -> None:
    from jweaver.locators import click_specs, is_positional

    event = {
        "el": {"tag": "i", "attrs": {}, "path": "body > div > i"},
        "owner": {"tag": "div", "role": "tab", "text": "SQL 节点", "id": "tab-sql", "cls": "tab css-1q2w3e active", "attrs": {"data-testid": "tab-sql"}},
    }
    specs = [(candidate.kind, candidate.value, candidate.name) for candidate in click_specs(event)]
    assert specs[0] == ("role", "tab", "SQL 节点")
    assert ("testid", "tab-sql", "data-testid") in specs
    assert ("css", "#tab-sql", "") in specs
    assert ("css", ".tab.active", "") in specs
    assert ".css-1q2w3e" not in str(specs)
    assert specs[-1][0] == "xpath"
    assert not is_positional(click_specs(event))
    assert is_positional(click_specs({"el": {"tag": "rect", "attrs": {}, "path": "body > svg > rect"}, "owner": {"tag": "button", "cls": "css-1q2w3e"}}))


def test_generate_script_without_owner_field_keeps_old_names(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="http://127.0.0.1:8000/", title="实验页", t=1_100)
    session.emit("click", page="p1", url="http://127.0.0.1:8000/", el={"tag": "button", "id": "btn", "role": "button", "text": "点我", "attrs": {}}, t=1_200)
    session.emit("click", page="p1", url="http://127.0.0.1:8000/", el={"tag": "a", "role": "link", "text": "去第二页", "href": "next.html", "attrs": {}}, t=1_300)
    session.emit(
        "input",
        page="p1",
        url="http://127.0.0.1:8000/",
        el={"tag": "input", "type": "text", "role": "textbox", "attrs": {}},
        value="x",
        t=1_400,
    )
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "# 步骤 2：点击「点我」" in code
    assert "# 步骤 3：点击「去第二页」" in code
    assert "# 步骤 4：在「textbox」输入 x" in code
    assert "unstable_steps" in result and result["unstable_steps"] == []
    assert "# ⚠ 定位不稳" not in code
    assert "这一行" not in code and "('item'," not in code


def test_text_plus_xpath_click_is_not_marked_unstable(tmp_path: Path) -> None:
    url = "http://127.0.0.1:8000/"
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "div", "text": "Development Mode", "attrs": {}, "path": "#modes > div:nth-of-type(1)", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
        t=1_200,
    )
    session.emit(
        "click",
        page="p1",
        url=url,
        el={"tag": "div", "attrs": {}, "path": "#modes > div:nth-of-type(2)", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
        t=1_300,
    )
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["unstable_steps"] == [3]
    assert code.count("# ⚠ 定位不稳：只靠临时浮层或页面位置定位") == 1
    step_2 = code[code.index("def step_02"):code.index("def step_03")]
    assert step_2.index("('text', 'Development Mode'") < step_2.index("('xpath',")
    assert "定位不稳" not in step_2
    step_3 = code[code.index("def step_03"):code.index("STEPS = [")]
    assert "('xpath'," in step_3 and "定位不稳" in step_3


def test_overlay_class_candidates_are_marked_unstable(tmp_path: Path) -> None:
    from jweaver.locators import click_specs, is_positional, stable_css

    assert not stable_css(".ant-tooltip-inner")
    assert not stable_css(".el-dropdown-menu.is-visible")
    assert not stable_css(".modal-backdrop.drawer-open")
    assert stable_css(".toolbar-btn.primary")
    assert stable_css("#tooltip-trigger")
    tooltip_click = {
        "tag": "span",
        "attrs": {},
        "css": ".ant-tooltip-inner",
        "path": "#tip > span:nth-of-type(1)",
        "rect": {"x": 1, "y": 2, "width": 3, "height": 4},
    }
    assert is_positional(click_specs({"el": tooltip_click}))

    url = "http://127.0.0.1:8000/"

    def session_with(name: str, el: dict) -> RecordingSession:
        session = RecordingSession(tmp_path / name, port=9821)
        session.emit("session_start", port=9821, t=1_000)
        session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
        session.emit("click", page="p1", url=url, el=el, t=1_200)
        session.close()
        return session

    tooltip = session_with("tooltip", tooltip_click)
    result = generate_script(tooltip.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["unstable_steps"] == [2]
    assert "# ⚠ 定位不稳：只靠临时浮层或页面位置定位" in code
    assert "('.ant-tooltip-inner'" in code or "'.ant-tooltip-inner'" in code

    plain = session_with("plain", {"tag": "button", "attrs": {}, "css": ".toolbar-btn", "path": "body > button:nth-of-type(1)"})
    result = generate_script(plain.dir)
    assert result["unstable_steps"] == []
    assert "定位不稳" not in Path(result["script"]).read_text(encoding="utf-8")

    old = session_with("old", {"tag": "button", "role": "button", "text": "点我", "attrs": {}})
    result = generate_script(old.dir)
    assert result["unstable_steps"] == []
    assert "# 步骤 2：点击「点我」" in Path(result["script"]).read_text(encoding="utf-8")


def test_generated_wait_for_selector_takes_first_visible_match(tmp_path: Path) -> None:
    url = "http://127.0.0.1:8000/"
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="实验页", t=1_100)
    session.emit("click", page="p1", url=url, el={"tag": "span", "text": "Scheduled Task", "attrs": {}}, t=1_200)
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    namespace = {"__name__": "generated", "__file__": str(result["script"])}
    exec(compile(code, "generated", "exec"), namespace)

    class Locator:
        def __init__(self, visible_only: bool, findable: bool) -> None:
            self.visible_only = visible_only
            self.findable = findable

        def filter(self, **kwargs: object) -> "Locator":
            return Locator(kwargs.get("visible") is True, self.findable)

        @property
        def first(self) -> "Locator":
            return self

        def wait_for(self, **_kwargs: object) -> None:
            if not self.findable or not self.visible_only:
                raise RuntimeError("第一个匹配是隐藏的菜单模板" if self.findable else "没有可见的匹配")

    class Page:
        def __getattr__(self, name: str):
            return lambda *args, **kwargs: Locator(visible_only=False, findable=name != "locator")

    found = namespace["wait_for_selector"](Page(), [("css", ".only-hidden", ""), ("text", "Scheduled Task", "")])
    assert found.findable and found.visible_only
    with pytest.raises(RuntimeError, match="元素未出现"):
        namespace["wait_for_selector"](Page(), [("css", ".only-hidden", "")])


def test_placeholder_names_click_and_input_steps(tmp_path: Path) -> None:
    from jweaver.locators import element_name

    url = "http://127.0.0.1:8000/"
    account = {"tag": "input", "type": "text", "role": "textbox", "placeholder": "Account", "attrs": {}}
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="登录", t=1_100)
    session.emit("click", page="p1", url=url, el=account, t=1_200)
    session.emit("input", page="p1", url=url, el=account, value="chen", t=1_300)
    session.emit(
        "input",
        page="p1",
        url=url,
        el={"tag": "input", "type": "password", "placeholder": "Password", "attrs": {}},
        value="******",
        masked=True,
        t=1_400,
    )
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "# 步骤 2：点击「Account」" in code
    assert "# 步骤 3：在「Account」输入 chen" in code
    assert "# 步骤 4：在「Password」输入 （已打码）" in code
    assert "SECRET_ENV = {'Password': 'JWEAVER_INPUT_PASSWORD'}" in code

    owner = {"tag": "button", "role": "button", "title": "保存"}
    assert element_name({"tag": "input", "title": "提示", "placeholder": "Account"}, owner) == "提示"
    assert element_name({"tag": "input", "placeholder": "Account"}, owner) == "Account"
    assert element_name({"tag": "input", "placeholder": "   "}, owner) == "保存"
    assert element_name({"tag": "input"}) == ""


def test_generate_script_scopes_row_clicks_to_their_item(tmp_path: Path) -> None:
    from jweaver.locators import click_specs, is_positional

    url = "http://127.0.0.1:8000/"
    item = {"tag": "li", "attrs": {"data-id": "数据集 B"}, "text": "数据集 B", "path": "#datasets > li:nth-of-type(2)"}
    event = {
        "el": {"tag": "a", "role": "link", "text": "PostgreSQL", "href": "#", "attrs": {"data-ds": "数据集 B"}, "path": "#datasets > li:nth-of-type(2) > a:nth-of-type(1)", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
        "item": item,
    }
    specs = [(candidate.kind, candidate.value, candidate.name) for candidate in click_specs(event)]
    assert specs[0] == ("item", {"row": "#datasets > li", "text": "数据集 B", "target": ("role", "link", "PostgreSQL")}, "")
    assert specs[1] == ("role", "link", "PostgreSQL")
    assert ("text", "PostgreSQL", "") in specs and specs[-1][0] == "xpath"
    assert not is_positional(click_specs(event))

    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="数据集", t=1_100)
    session.emit("click", page="p1", url=url, el=event["el"], item=item, t=1_200)
    session.close()
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "# 步骤 2：在「数据集 B」这一行点击「PostgreSQL」" in code
    assert result["unstable_steps"] == []
    step_2 = code[code.index("def step_02"):code.index("STEPS = [")]
    assert step_2.index("('item', {'row': '#datasets > li'") < step_2.index("('role', 'link', 'PostgreSQL')")
    compile(code, "generated", "exec")

    class FakeRow:
        def get_by_role(self, role, name="", **_kwargs):
            return ("role", role, name)

    class FakePage:
        def locator(self, selector):
            assert selector == "#datasets > li"
            return self

        def filter(self, has_text):
            assert has_text == "数据集 B"
            return FakeRow()

    namespace: dict = {}
    exec(code[code.index("def make_locator"):code.index("\ndef ", code.index("def make_locator") + 1)], namespace)
    first = click_specs(event)[0]
    assert namespace["make_locator"](FakePage(), (first.kind, first.value, first.name)) == ("role", "link", "PostgreSQL")


def test_generated_script_checkpoint_waits_for_title_without_network_idle(headless_chrome, tmp_path: Path) -> None:
    port = headless_chrome.port
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        "<meta charset=\"utf-8\"><title>加载中</title><p id=\"slow-out\"></p><script>"
        "setTimeout(() => { document.title = '就绪'; }, 1000);"
        "fetch('/slow-data').then((r) => r.text()).then((t) => { document.getElementById('slow-out').textContent = t; });"
        "</script>",
        encoding="utf-8",
    )
    server = _serve(site)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url=url, title="加载中", t=1_100)
    session.emit("checkpoint", page="p1", url=url, title="就绪", label="加载完成", t=5_000)
    session.close()
    try:
        result = generate_script(
            session.dir,
            cdp_endpoint=f"http://127.0.0.1:{port}",
            wait_min=0.01,
            wait_max=0.02,
        )
        started = time.time()
        run = _run(Path(result["script"]))
        assert run.returncode == 0, run.stdout + run.stderr
        assert "[关键节点] 加载完成" in run.stdout
        shot = next((session.dir / "artifacts").glob("*/01_*.png"))
        assert 0.9 <= shot.stat().st_mtime - started < 2.5
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            page = next(p for p in browser.contexts[0].pages if p.locator("#slow-out").count())
            assert page.title() == "就绪"
            assert page.locator("#slow-out").inner_text() == ""
            page.wait_for_function("document.getElementById('slow-out').textContent !== ''")
            assert page.locator("#slow-out").inner_text() == "慢数据已加载"
    finally:
        server.shutdown()
        server.server_close()


def test_generate_script_links_unclear_steps_to_recording_screenshots(tmp_path: Path) -> None:
    session = _icon_session(tmp_path / "s")
    (session.dir / "screenshots" / "step_0005_click.png").write_bytes(b"")
    (session.dir / "screenshots" / "step_0006_click.png").write_bytes(b"")
    session.write_evidence(5, screenshot="screenshots/step_0005_click.png")
    session.write_evidence(6, screenshot="screenshots/step_0006_click.png")
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["unclear_steps"] == {
        4: "screenshots/step_0005_click.png",
        5: "screenshots/step_0006_click.png",
    }
    step_2 = code[code.index("def step_02"):code.index("def step_03")]
    step_4 = code[code.index("def step_04"):code.index("def step_05")]
    step_5 = code[code.index("def step_05"):code.index("STEPS = [")]
    assert "录制截图" not in step_2
    assert "# 录制截图：screenshots/step_0005_click.png" in step_4
    assert "# 录制截图：screenshots/step_0006_click.png" in step_5
    assert "(4, '点击「图标按钮」', step_04, 'screenshots/step_0005_click.png')" in code
    assert "(5, '点击「图标按钮」', step_05, 'screenshots/step_0006_click.png')" in code
    compile(code, "generated", "exec")


def test_generate_script_ignores_missing_screenshot_files(tmp_path: Path) -> None:
    session = _icon_session(tmp_path / "s")
    session.write_evidence(5, screenshot="screenshots/step_0005_click.png")
    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert result["unclear_steps"] == {}
    assert "# 录制截图：" not in code


def test_snapshot_texts_skip_dates_numbers_and_duplicates() -> None:
    from jweaver.scriptgen import extract_snapshot_texts

    html = """
    <html><head><title>预检页</title></head><body>
      <h1>订单已提交</h1>
      <p>2024-01-02 12:30</p>
      <p>42</p>
      <p>3 个订单</p>
      <p>客户名称</p>
      <p>订单已提交</p>
      <script>var x = "脚本内容";</script>
      <style>.a { color: red }</style>
      <input value="敏感值">
    </body></html>
    """
    assert extract_snapshot_texts(html) == ["预检页", "订单已提交", "客户名称"]


def test_checkpoint_key_texts_prefer_new_texts_fill_and_cap_at_eight(tmp_path: Path) -> None:
    from jweaver.scriptgen import checkpoint_key_texts

    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="https://x.test/", title="订单页", t=1_100)
    first = session.emit("click", page="p1", url="https://x.test/", el={"tag": "button", "text": "提交"}, t=1_200)
    _, dom = session.step_paths(first["seq"], "click")
    old_texts = [f"旧{chr(ord('A') + i)}" for i in range(10)]
    dom.write_text("<html><body>" + "".join(f"<p>{text}</p>" for text in old_texts) + "</body></html>", encoding="utf-8")
    session.write_evidence(first["seq"], dom=f"dom/{dom.name}")
    session.emit("checkpoint", page="p1", url="https://x.test/", title="订单页", label="第一个", t=1_300)
    second = session.emit("input", page="p1", url="https://x.test/", el={"tag": "input", "text": "输入"}, t=1_400)
    _, dom = session.step_paths(second["seq"], "input")
    dom.write_text(
        f"<html><body><p>{old_texts[1]}</p><p>新增一</p><p>新增二</p><p>2024-01-01</p><p>7</p></body></html>",
        encoding="utf-8",
    )
    session.write_evidence(second["seq"], dom=f"dom/{dom.name}")
    session.emit("checkpoint", page="p1", url="https://x.test/", title="订单页", label="第二个", t=1_500)
    session.close()

    items = checkpoint_key_texts(report.read_events(session.dir), session.dir)
    assert [item["label"] for item in items] == ["第一个", "第二个"]
    assert items[0]["texts"] == old_texts[:8]
    assert items[1]["texts"] == ["新增一", "新增二", old_texts[1]]
    assert items[0]["url"] == "https://x.test/" and items[0]["title"] == "订单页"


def test_checkpoint_key_texts_are_empty_without_snapshots(tmp_path: Path) -> None:
    from jweaver.scriptgen import checkpoint_key_texts

    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("checkpoint", page="p1", url="https://x.test/", title="页", label="节点", t=1_100)
    session.close()
    assert checkpoint_key_texts(report.read_events(session.dir), session.dir) == [
        {"label": "节点", "url": "https://x.test/", "title": "页", "texts": []}
    ]


def test_generate_script_writes_checkpoint_key_texts(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="https://x.test/", title="订单页", t=1_100)
    click = session.emit("click", page="p1", url="https://x.test/", el={"tag": "button", "text": "提交"}, t=1_200)
    _, dom = session.step_paths(click["seq"], "click")
    dom.write_text(
        "<html><body><h1>订单已提交</h1><p>共 3 单</p><p>客户名称</p></body></html>",
        encoding="utf-8",
    )
    session.write_evidence(click["seq"], dom=f"dom/{dom.name}")
    session.emit("checkpoint", page="p1", url="https://x.test/", title="订单页", label="提交完成", t=1_300)
    session.close()

    result = generate_script(session.dir)
    code = Path(result["script"]).read_text(encoding="utf-8")
    assert "CHECKPOINTS = [" in code
    assert "'label': '提交完成'" in code
    assert "'texts': ['订单已提交', '客户名称']" in code
    assert "CHECKPOINT_RUNS = []" in code
    compile(code, "generated", "exec")


def test_highlight_js_draws_a_fixed_red_box_in_headless_chrome(headless_chrome) -> None:
    from jweaver.daemon import _CLEAR_HIGHLIGHT_JS, _HIGHLIGHT_JS
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{headless_chrome.port}")
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()
        page.set_content("<body><button style='position:absolute;left:100px;top:80px;width:6px;height:6px'></button></body>")
        page.evaluate(_HIGHLIGHT_JS, {"x": 95, "y": 75, "width": 16, "height": 16})
        box = page.locator("#__jweaver_highlight")
        assert box.count() == 1
        style = box.evaluate(
            "el => { const s = getComputedStyle(el);"
            " return [s.position, s.left, s.top, s.width, s.height, s.borderTopWidth, s.borderTopColor]; }"
        )
        assert style == ["fixed", "95px", "75px", "16px", "16px", "2px", "rgb(255, 45, 45)"]
        page.evaluate(_CLEAR_HIGHLIGHT_JS)
        assert box.count() == 0


def test_headless_recording_links_unclear_step_and_checkpoint_texts(headless_chrome, tmp_path: Path) -> None:
    from jweaver import recorder
    from jweaver.config import Config

    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        '<meta charset="utf-8"><title>预检页</title>'
        "<h1>关键文字预检</h1><p>第一段关键文字</p>"
        '<button id="icon-btn" style="width:40px;height:40px">'
        '<svg width="16" height="16"><rect width="16" height="16"></rect></svg></button>'
        '<input id="name" placeholder="姓名"><div>第二段关键文字</div>',
        encoding="utf-8",
    )
    server = _serve(site)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    home = Path(tempfile.mkdtemp(prefix="jweaver-precheck-"))
    cfg = Config(home=home, port=headless_chrome.port, user_data_dir=headless_chrome.profile)
    started = recorder.start(cfg, name="precheck")
    assert started["started"] is True
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{headless_chrome.port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url)
            page.wait_for_selector("#__jweaver_ui button")
            page.click("#icon-btn")
            page.fill("#name", "小明")
            page.wait_for_timeout(800)
            page.locator("#__jweaver_ui button").click()
            page.wait_for_timeout(800)
        stopped = recorder.stop(cfg)
        session_dir = Path(stopped["session_dir"])
        result = generate_script(
            session_dir,
            cdp_endpoint=f"http://127.0.0.1:{headless_chrome.port}",
            wait_min=0.01,
            wait_max=0.02,
        )
        code = Path(result["script"]).read_text(encoding="utf-8")
        assert result["unclear_steps"], code
        assert "# 录制截图：screenshots/step_" in code
        assert "CHECKPOINTS = [" in code
        assert "关键文字预检" in code and "'texts': [" in code
        assert (session_dir / "screenshots").is_dir()
        compile(code, "generated", "exec")
    finally:
        if recorder.active(cfg) is not None:
            recorder.stop(cfg)
        server.shutdown()
        server.server_close()
        shutil.rmtree(home, ignore_errors=True)
