import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from jweaver import report
from jweaver.locators import locator_candidates, suggest_locators
from jweaver.session import RecordingSession, new_session_dir, safe_name


def _event(**el) -> dict:
    base = {"tag": "button", "role": "button", "text": "提交订单", "attrs": {}}
    base.update(el)
    return {"type": "click", "el": base}


def test_locators_prefer_accessible_name_then_test_id_then_text() -> None:
    event = _event(attrs={"data-testid": "submit-order"})
    assert suggest_locators(event)[:3] == [
        'role=button[name="提交订单"]',
        '[data-testid="submit-order"]',
        'text="提交订单"',
    ]


def test_locators_use_labels_for_form_controls() -> None:
    event = {"type": "input", "el": {"tag": "input", "type": "text", "role": "textbox", "label": "用户名", "placeholder": "请输入", "attrs": {}}}
    assert suggest_locators(event)[:3] == [
        'role=textbox[name="用户名"]',
        'label="用户名"',
        'placeholder="请输入"',
    ]


def test_locators_skip_auto_generated_ids_and_keep_xpath_fallback() -> None:
    event = _event(id=":r5:", css="", path="#app > div:nth-of-type(2) > button:nth-of-type(3)", attrs={})
    locators = suggest_locators(event)
    assert "#:r5:" not in locators
    assert locators[-1] == "xpath=//*[@id=\"app\"]/div[2]/button[3]"


def test_locators_translate_inline_svg_paths_namespace_aware() -> None:
    event = _event(tag="rect", text="", path="html > body:nth-of-type(1) > button:nth-of-type(6) > svg:nth-of-type(1) > rect:nth-of-type(1)", attrs={})
    assert suggest_locators(event)[-1] == 'xpath=//html/body[1]/button[6]/*[name()="svg"][1]/*[name()="rect"][1]'
    event = _event(tag="use", text="", path="#save > svg:nth-of-type(1) > use:nth-of-type(1)", attrs={})
    assert suggest_locators(event)[-1] == 'xpath=//*[@id="save"]/*[name()="svg"][1]/*[name()="use"][1]'


def test_locators_keep_stable_ids_and_css() -> None:
    assert "#submit-btn" in suggest_locators(_event(id="submit-btn"))
    assert suggest_locators(_event(css="button.primary"))[-1] == "css=button.primary"


def test_locators_quote_text_safely_and_limit_count() -> None:
    event = _event(text='说"你好"', id="a", role="button", attrs={"data-testid": "x", "data-test": "y", "data-test-id": "z"})
    locators = suggest_locators(event)
    assert 'text="说\\"你好\\""' in locators
    assert len(locators) <= 5
    assert len(locators) == len(set(locators))


def test_locators_empty_without_element() -> None:
    assert suggest_locators({"type": "scroll"}) == []
    assert suggest_locators({"type": "click", "el": "oops"}) == []
    assert locator_candidates({"type": "scroll"}) == []


def _events() -> list[dict]:
    el = {"tag": "button", "role": "button", "text": "提交"}
    return [
        {"seq": 1, "t": 1_000, "type": "session_start", "port": 9821},
        {"seq": 2, "t": 1_100, "type": "page_open", "page": "p1", "url": "https://shop.test/", "title": "商城"},
        {"seq": 3, "t": 1_200, "type": "click", "page": "p1", "url": "https://shop.test/", "el": el},
        {"seq": 4, "t": 2_000, "type": "input", "page": "p1", "url": "https://shop.test/", "el": {"tag": "input", "type": "password", "label": "密码"}, "value": "******", "masked": True},
        {"seq": 5, "t": 3_000, "type": "dialog_open", "page": "p1", "url": "https://shop.test/", "dialogType": "confirm", "message": "确定吗？"},
        {"seq": 6, "t": 3_500, "type": "dialog_close", "page": "p1", "url": "https://shop.test/", "accepted": True},
        {"seq": 7, "t": 62_000, "type": "checkpoint", "page": "p1", "url": "https://shop.test/", "label": "确认订单", "note": "提交前", "screenshot": "screenshots/01_确认订单.png"},
        {"seq": 8, "t": 63_000, "type": "page_leave", "page": "p1", "url": "https://shop.test/"},
        {"seq": 9, "t": 64_000, "type": "session_end"},
    ]


def test_every_event_type_has_a_summary() -> None:
    for event in _events():
        action, detail = report.summarize(event)
        assert action, event
    assert report.summarize({"type": "click", "el": {"tag": "input", "role": "textbox", "label": "用户名"}}) == ("点击", "输入框「用户名」")
    assert report.summarize({"type": "input", "el": {"tag": "input", "label": "用户名"}, "value": ""})[1] == '用户名 = ""'


def test_masked_and_dialog_summaries() -> None:
    masked = {"type": "input", "el": {"tag": "input", "label": "密码"}, "value": "******", "masked": True}
    assert "已打码" in report.summarize(masked)[1]
    assert report.summarize({"type": "dialog_close", "accepted": False}) == ("用户选择", "取消")
    assert report.summarize({"type": "change", "el": {"label": "同意"}, "checked": True}) == ("改动", "同意 → 勾选")
    assert report.summarize({"type": "change", "el": {"label": "城市"}, "selectedText": "上海"}) == ("选择", "城市 → 上海")


def test_manifest_summarizes_the_session(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s1", port=9821)
    for event in _events():
        session.emit(event["type"], **{k: v for k, v in event.items() if k not in ("seq", "t", "type")}, t=event["t"])
    session.close()
    manifest = report.build_manifest(tmp_path / "s1", {"port": 9821})
    assert manifest["event_count"] == 9
    assert manifest["duration_ms"] == 63_000
    assert manifest["counts"]["click"] == 1
    assert manifest["pages"][0]["id"] == "p1" and manifest["pages"][0]["title"] == "商城"
    assert manifest["checkpoints"][0]["label"] == "确认订单"


def test_reports_are_written_and_link_step_evidence(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s1", port=9821)
    for event in _events():
        session.emit(event["type"], **{k: v for k, v in event.items() if k not in ("seq", "t", "type")}, t=event["t"])
    session.write_evidence(3, screenshot="screenshots/step_0003_click.png", dom="dom/step_0003_click.html")
    session.close()
    manifest = report.write_reports(tmp_path / "s1", {"port": 9821})
    assert manifest["event_count"] == 9
    assert (tmp_path / "s1" / "manifest.json").is_file()
    markdown = (tmp_path / "s1" / "timeline.md").read_text(encoding="utf-8")
    assert "| 1 | 01:01 | 确认订单 | p1 |" in markdown
    assert "[截图](screenshots/step_0003_click.png)" in markdown
    assert "[DOM](dom/step_0003_click.html)" in markdown
    assert "page_leave" not in markdown
    html = (tmp_path / "s1" / "timeline.html").read_text(encoding="utf-8")
    assert 'href="screenshots/step_0003_click.png"' in html


def test_timeline_marks_echo_events_without_dropping_evidence(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s1", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="https://shop.test/", title="商城", t=1_100)
    name = {"tag": "input", "id": "name", "type": "text", "role": "textbox", "label": "用户名", "attrs": {}}
    session.emit("input", page="p1", url="https://shop.test/", el=name, value="小明", t=2_000)
    change = session.emit("change", page="p1", url="https://shop.test/", el=name, value="小明", t=3_000)
    session.write_evidence(change["seq"], screenshot="screenshots/step_0004_change.png", dom="dom/step_0004_change.html")
    session.emit("session_end", t=4_000)
    session.close()

    manifest = report.write_reports(tmp_path / "s1", {"port": 9821})
    assert manifest["event_count"] == 5
    markdown = (tmp_path / "s1" / "timeline.md").read_text(encoding="utf-8")
    assert (
        '| 4 | 00:02 | p1 | 改动 | 输入框「用户名」 = "小明" | 同一次输入 | '
        "[截图](screenshots/step_0004_change.png) [DOM](dom/step_0004_change.html) |"
    ) in markdown
    assert "原始事件、截图和 DOM 都保留" in markdown
    html = (tmp_path / "s1" / "timeline.html").read_text(encoding="utf-8")
    assert 'class="echo"' in html
    assert "同一次输入" in html


def test_select_label_excludes_option_text() -> None:
    event = {
        "type": "change",
        "el": {"tag": "select", "role": "combobox", "label": "城市 北京 上海", "text": "北京 上海"},
        "selectedText": "上海",
    }
    assert report.summarize(event) == ("选择", "下拉框「城市」 → 上海")


def test_html_report_escapes_page_text(tmp_path: Path) -> None:
    events = [{"seq": 1, "t": 5_000, "type": "click", "page": "p1", "url": "https://x.test/", "el": {"tag": "button", "text": "<script>alert(1)</script>"}}]
    page = report.render_html({"session_id": "s", "duration_ms": 0, "pages": [], "event_count": 1, "checkpoints": []}, events)
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    markdown = report.render_markdown({"session_id": "s", "duration_ms": 0, "pages": [], "event_count": 1, "checkpoints": []}, events)
    assert "<script>alert(1)</script>" not in markdown
    assert "没有记录到任何操作" in report.render_markdown({"session_id": "s", "duration_ms": 0, "pages": [], "event_count": 0, "checkpoints": []}, [])


def test_time_formatting() -> None:
    assert report.fmt_elapsed(0) == "00:00"
    assert report.fmt_elapsed(61_500) == "01:01"
    assert report.fmt_elapsed(3_661_000) == "1:01:01"


def test_session_dir_naming_and_sanitizing(tmp_path: Path) -> None:
    now = datetime(2026, 12, 25, 14, 1, 2)
    assert new_session_dir(tmp_path, now=now).name == "20261225_140102"
    named = new_session_dir(tmp_path, name="下单/流程: 完成?", now=now)
    assert named.name == "20261225_140102_下单_流程_完成"
    base = new_session_dir(tmp_path, now=now)
    base.mkdir()
    assert new_session_dir(tmp_path, now=now).name == "20261225_140102_2"
    assert safe_name(None) == "" and safe_name("   ") == ""


def test_session_writes_line_by_line_and_continues_numbering(tmp_path: Path) -> None:
    with RecordingSession(tmp_path / "s", port=9821) as session:
        first = session.emit("session_start", port=9821, t=5)
        session.emit("click", page="p1", el={"tag": "button", "role": "button", "text": "提交"}, t=6)
    lines = (tmp_path / "s" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    stored = [json.loads(line) for line in lines]
    assert stored[0]["type"] == "session_start" and stored[0]["t"] == 5 and first["seq"] == 1
    assert stored[1]["locators"] == ['role=button[name="提交"]', 'text="提交"']
    assert "locators" not in stored[0]
    with RecordingSession(tmp_path / "s") as resumed:
        assert resumed.emit("scroll", y=100, t=7)["seq"] == 3
    assert session.counts["click"] == 1


def test_evidence_merges_into_events(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    event = session.emit("click", page="p1", el={"tag": "button", "role": "button", "text": "提交"}, t=6)
    session.write_evidence(event["seq"], screenshot="screenshots/step_0001_click.png", dom="dom/step_0001_click.html")
    session.close()
    stored = report.read_events(tmp_path / "s")
    assert stored[0]["screenshot"] == "screenshots/step_0001_click.png"
    assert stored[0]["dom"] == "dom/step_0001_click.html"


def test_screenshot_names_are_safe_and_unique(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s")
    first = session.shot_path(1, "确认/订单:提交前")
    second = session.shot_path(2, "完成")
    assert first.parent == tmp_path / "s" / "screenshots"
    assert first.name.startswith("checkpoint_01_确认_订单_提交前_") and first.suffix == ".png"
    assert "/" not in first.name and ":" not in first.name
    assert second.name.startswith("checkpoint_02_完成_")
    first.write_bytes(b"x")
    third = session.shot_path(3, "确认/订单:提交前")
    assert third.name != first.name


def test_daemon_event_helpers_without_a_browser(tmp_path: Path) -> None:
    from jweaver.daemon import RecorderDaemon

    session = RecordingSession(tmp_path / "s", port=9821)
    daemon = RecorderDaemon(session, 9821)
    main_frame, child = SimpleNamespace(url="https://x.test/", name="", page=None), SimpleNamespace(url="https://x.test/frame", name="fr", page=None)
    host = SimpleNamespace(main_frame=main_frame)
    main_frame.page = child.page = host

    daemon._on_navigated("p1", main_frame)
    daemon._on_navigated("p1", SimpleNamespace(url="about:blank", name="", page=host))
    daemon._on_navigated("p1", child)
    daemon._on_page_close("p1")

    class FakePage:
        def __init__(self, url: str) -> None:
            self.url = url

        def is_closed(self) -> bool:
            return False

    dialog = SimpleNamespace(type="confirm", message="请输入密码", page=FakePage("https://x.test/"))
    asyncio.run(daemon._keep_dialog(dialog))
    daemon._on_dialog_closed("p1", {"result": True, "userInput": "s3cret"})
    kinds = [e["type"] for e in report.read_events(tmp_path / "s")]
    assert kinds == ["navigation", "navigation", "page_close", "dialog_open", "dialog_close"]
    stored = report.read_events(tmp_path / "s")
    assert stored[1]["frame"] == {"name": "fr", "url": "https://x.test/frame"}
    assert "frame" not in stored[0]
    assert stored[-1] == {"seq": 5, "t": stored[-1]["t"], "type": "dialog_close", "page": "p1", "accepted": True, "userInput": "******"}
    assert daemon.stats()["recording"] is True and daemon.stats()["events"] == 5

    daemon.closing = True
    daemon._on_navigated("p1", main_frame)
    daemon._on_page_close("p1")
    daemon._on_dialog_closed("p1", {"result": False})
    asyncio.run(daemon._keep_dialog(dialog))
    assert len(report.read_events(tmp_path / "s")) == 5
    assert daemon.stats()["recording"] is False

    async def unknown() -> None:
        await daemon.handle_command({"cmd": "explode"})

    with pytest.raises(ValueError, match="未知命令"):
        asyncio.run(unknown())
    daemon.pages.clear()
    assert asyncio.run(daemon._pick_page()) is None
    session.close()


def test_timeline_marks_positional_clicks_and_names_icon_buttons(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s1", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="https://bi.test/", title="ETL", t=1_100)
    session.emit(
        "click",
        page="p1",
        url="https://bi.test/",
        el={"tag": "use", "attrs": {"href": "#icon-save"}, "path": "body > button > svg > use", "rect": {}},
        owner={"tag": "button", "role": "button", "title": "保存", "attrs": {}},
        t=1_200,
    )
    session.emit(
        "click",
        page="p1",
        url="https://bi.test/",
        el={"tag": "rect", "attrs": {}, "path": "body > div > svg > rect", "rect": {"x": 1, "y": 2, "width": 3, "height": 4}},
        owner={"tag": "button", "role": "button", "cls": "css-1q2w3e", "attrs": {}},
        t=1_300,
    )
    session.emit("session_end", t=1_400)
    session.close()

    report.write_reports(tmp_path / "s1", {"port": 9821})
    markdown = (tmp_path / "s1" / "timeline.md").read_text(encoding="utf-8")
    assert "| 点击 | 保存 | - |" in markdown
    assert f"| 点击 | 图标按钮 | {report.UNSTABLE_NOTE} |" in markdown
    assert "unstable_steps" in markdown
    html = (tmp_path / "s1" / "timeline.html").read_text(encoding="utf-8")
    assert 'class="unstable"' in html and report.UNSTABLE_NOTE in html


def test_highlight_box_expands_tiny_targets() -> None:
    from jweaver.daemon import _highlight_box

    assert _highlight_box({"x": 10, "y": 20, "width": 100, "height": 30}) == {
        "x": 7, "y": 17, "width": 106, "height": 36,
    }
    tiny = _highlight_box({"x": 10, "y": 20, "width": 3, "height": 4})
    assert tiny["width"] == 24 and tiny["height"] == 24
    zero = _highlight_box({"x": 10, "y": 20, "width": 0, "height": 0})
    assert zero == {"x": -2, "y": 8, "width": 24, "height": 24}
    assert _highlight_box({}) is None
    assert _highlight_box("bad") is None


class _FakeShotPage:
    def __init__(self, content: str = "<html><body><p>文本</p></body></html>") -> None:
        self.calls: list[tuple] = []
        self.content = content

    async def evaluate(self, script: str, arg=None) -> str | None:
        self.calls.append((script, arg))
        if "cloneNode" in script:
            return self.content
        return None

    async def screenshot(self, path=None) -> None:
        self.calls.append(("screenshot", path))

    def is_closed(self) -> bool:
        return False


def test_screenshot_highlight_is_removed_after_the_shot(tmp_path: Path) -> None:
    from jweaver.daemon import _CLEAR_HIGHLIGHT_JS, _HIGHLIGHT_JS, _screenshot_hidden

    page = _FakeShotPage()
    box = {"x": 1, "y": 2, "width": 24, "height": 24}
    asyncio.run(_screenshot_hidden(page, tmp_path / "shot.png", 1, box))
    scripts = [call[0] for call in page.calls]
    assert scripts.count(_HIGHLIGHT_JS) == 1
    assert scripts.count(_CLEAR_HIGHLIGHT_JS) == 1
    assert scripts.index(_HIGHLIGHT_JS) < scripts.index("screenshot") < scripts.index(_CLEAR_HIGHLIGHT_JS)

    checkpoint_page = _FakeShotPage()
    asyncio.run(_screenshot_hidden(checkpoint_page, tmp_path / "checkpoint.png", 1))
    assert all(_HIGHLIGHT_JS not in call[0] for call in checkpoint_page.calls)


def test_capture_step_highlights_clicks_but_not_inputs(tmp_path: Path) -> None:
    from jweaver.daemon import RecorderDaemon, _CLEAR_HIGHLIGHT_JS, _HIGHLIGHT_JS

    session = RecordingSession(tmp_path / "s", port=9821)
    daemon = RecorderDaemon(session, 9821)
    page = _FakeShotPage()
    rect = {"x": 10, "y": 20, "width": 3, "height": 4}
    click = session.emit("click", page="p1", url="https://x.test/", el={"tag": "rect", "rect": rect})
    asyncio.run(daemon._capture_step(page, click))
    fill = session.emit("input", page="p1", url="https://x.test/", el={"tag": "input", "rect": rect})
    asyncio.run(daemon._capture_step(page, fill))
    session.close()

    scripts = [call[0] for call in page.calls]
    assert scripts.count(_HIGHLIGHT_JS) == 1
    assert scripts.count(_CLEAR_HIGHLIGHT_JS) == 1
    shot = next(call for call in page.calls if call[0] == "screenshot")
    assert str(shot[1]).endswith("step_0001_click.png")
    assert (tmp_path / "s" / "dom" / "step_0001_click.html").read_text(encoding="utf-8") == page.content
    assert (tmp_path / "s" / "dom" / "step_0002_input.html").read_text(encoding="utf-8") == page.content
