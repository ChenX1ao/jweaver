from pathlib import Path

import pytest

from jweaver.scriptgen import generate_script
from jweaver.session import RecordingSession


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
