"""定位建议、时间线报告、会话落盘——录制器里「不碰浏览器」的部分。"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jweaver import report
from jweaver.locators import suggest_locators
from jweaver.session import RecordingSession, new_session_dir, safe_name


# ---------------------------------------------------------------- 定位建议
def _event(**el) -> dict:
    base = {"tag": "button", "role": "button", "text": "提交订单", "attrs": {}}
    base.update(el)
    return {"type": "click", "el": base}


def test_locators_prefer_test_id_then_role_then_text() -> None:
    event = _event(attrs={"data-testid": "submit-order"})
    assert suggest_locators(event)[:3] == [
        '[data-testid="submit-order"]',
        'role=button[name="提交订单"]',
        'text="提交订单"',
    ]


def test_locators_use_labels_for_form_controls() -> None:
    event = {"type": "input", "el": {"tag": "input", "type": "text", "role": "textbox", "label": "用户名", "placeholder": "请输入", "attrs": {}}}
    assert suggest_locators(event)[:3] == ['label="用户名"', 'placeholder="请输入"', 'role=textbox[name="用户名"]']


def test_locators_skip_auto_generated_ids_and_keep_fallback() -> None:
    event = _event(id=":r5:", css="", path="#app > div:nth-of-type(2) > button:nth-of-type(3)", attrs={})
    locators = suggest_locators(event)
    assert "#:r5:" not in locators
    assert locators[-1] == "css=#app > div:nth-of-type(2) > button:nth-of-type(3)"


def test_locators_keep_stable_ids_and_fall_back_to_css() -> None:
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


# ---------------------------------------------------------------- 摘要与报告
def _events() -> list[dict]:
    el = {"tag": "button", "role": "button", "text": "提交"}
    rows = [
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
    return rows


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_every_event_type_has_a_summary(lang: str) -> None:
    for event in _events():
        action, detail = report.summarize(event, lang)
        assert action, event
    assert report.summarize({"type": "click", "el": {"tag": "input", "role": "textbox", "label": "用户名"}}, "zh") == ("点击", '输入框「用户名」')
    assert report.summarize({"type": "input", "el": {"tag": "input", "label": "用户名"}, "value": ""}, "zh")[1] == '用户名 = ""'


def test_masked_and_dialog_summaries() -> None:
    masked = {"type": "input", "el": {"tag": "input", "label": "密码"}, "value": "******", "masked": True}
    assert "已打码" in report.summarize(masked, "zh")[1]
    assert "masked" in report.summarize(masked, "en")[1]
    assert report.summarize({"type": "dialog_close", "accepted": False}, "zh") == ("用户选择", "取消")
    assert report.summarize({"type": "change", "el": {"label": "同意"}, "checked": True}, "zh") == ("改动", "同意 → 勾选")
    assert report.summarize({"type": "change", "el": {"label": "城市"}, "selectedText": "上海"}, "zh") == ("选择", "城市 → 上海")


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


def test_reports_are_written_and_fingerprints_detect_tampering(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s1", port=9821)
    for event in _events():
        session.emit(event["type"], **{k: v for k, v in event.items() if k not in ("seq", "t", "type")}, t=event["t"])
    session.close()
    manifest = report.write_reports(tmp_path / "s1", {"port": 9821})
    assert {f["path"] for f in manifest["files"]} == {"events.jsonl", "timeline.md", "timeline.html"}
    assert report.verify_manifest(tmp_path / "s1") == {"ok": True, "problems": [], "checked": 3}

    markdown = (tmp_path / "s1" / "timeline.md").read_text(encoding="utf-8")
    assert markdown.count("| 1 | 01:01 | 确认订单 | p1 |") == 1
    assert "| 4 | 00:01 | p1 | 输入 | 密码（已打码） |" in markdown
    assert "page_leave" not in markdown  # 纯技术标记不进时间线

    (tmp_path / "s1" / "timeline.md").write_text("被改过了\n", encoding="utf-8")
    problems = report.verify_manifest(tmp_path / "s1")
    assert problems["ok"] is False and any("被改动" in p for p in problems["problems"])
    (tmp_path / "s1" / "timeline.md").unlink()
    assert any("缺失" in p for p in report.verify_manifest(tmp_path / "s1")["problems"])


def test_html_report_escapes_page_text(tmp_path: Path) -> None:
    events = [{"seq": 1, "t": 5_000, "type": "click", "page": "p1", "url": "https://x.test/", "el": {"tag": "button", "text": "<script>alert(1)</script>"}}]
    page = report.render_html({"session_id": "s", "duration_ms": 0, "pages": [], "event_count": 1, "checkpoints": []}, events)
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    markdown = report.render_markdown({"session_id": "s", "duration_ms": 0, "pages": [], "event_count": 1, "checkpoints": []}, events)
    assert "<script>alert(1)</script>" not in markdown  # 文本以「角色「文案」」形式出现，尖括号被转义
    assert "没有记录到任何操作" in report.render_markdown({"session_id": "s", "duration_ms": 0, "pages": [], "event_count": 0, "checkpoints": []}, [])


def test_time_formatting() -> None:
    assert report.fmt_elapsed(0) == "00:00"
    assert report.fmt_elapsed(61_500) == "01:01"
    assert report.fmt_elapsed(3_661_000) == "1:01:01"


# ---------------------------------------------------------------- 会话落盘
def test_session_dir_naming_and_sanitizing(tmp_path: Path) -> None:
    from datetime import datetime

    now = datetime(2026, 12, 25, 14, 1, 2)
    assert new_session_dir(tmp_path, now=now).name == "20261225_140102"
    named = new_session_dir(tmp_path, name="下单/流程: 完成?", now=now)
    assert named.name == "20261225_140102_下单_流程_完成"  # 结尾多余的 _ 被去掉
    named.parent.mkdir(parents=True)
    named.mkdir()
    assert new_session_dir(tmp_path, now=now).name == "20261225_140102_2"
    assert safe_name(None) == "" and safe_name("   ") == ""


def test_session_writes_line_by_line_and_continues_numbering(tmp_path: Path) -> None:
    with RecordingSession(tmp_path / "s", port=9821) as session:
        first = session.emit("session_start", port=9821, t=5)
        session.emit("click", page="p1", el={"tag": "button", "role": "button", "text": "提交"}, t=6)
    lines = (tmp_path / "s" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2  # 每条都立刻落盘
    stored = [json.loads(line) for line in lines]
    assert stored[0]["type"] == "session_start" and stored[0]["t"] == 5 and first["seq"] == 1
    assert stored[1]["locators"] == ['role=button[name="提交"]', 'text="提交"']
    assert "locators" not in stored[0]

    with RecordingSession(tmp_path / "s") as resumed:  # 守护进程重启：接着上次的序号
        assert resumed.emit("scroll", y=100, t=7)["seq"] == 3
    assert session.counts["click"] == 1


def test_screenshot_names_are_safe_and_unique(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s")
    first = session.shot_path(1, "确认/订单:提交前")
    second = session.shot_path(2, "完成")
    assert first.parent == tmp_path / "s" / "screenshots"
    assert first.name.startswith("01_确认_订单_提交前_") and first.suffix == ".png"
    assert "/" not in first.name and ":" not in first.name
    assert second.name.startswith("02_完成_")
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

    dialog = SimpleNamespace(type="confirm", message="请输入密码", page=SimpleNamespace(url="https://x.test/"))
    asyncio.run(daemon._keep_dialog(dialog))
    daemon._on_dialog_closed("p1", {"result": True, "userInput": "s3cret"})
    kinds = [e["type"] for e in report.read_events(tmp_path / "s")]
    assert kinds == ["navigation", "navigation", "page_close", "dialog_open", "dialog_close"]
    stored = report.read_events(tmp_path / "s")
    assert stored[1]["frame"] == {"name": "fr", "url": "https://x.test/frame"}
    assert stored[0]["frame"] not in stored[0]
    assert stored[-1] == {"seq": 5, "t": stored[-1]["t"], "type": "dialog_close", "page": "p1", "accepted": True, "userInput": "******"}
    assert daemon.stats()["recording"] is True and daemon.stats()["events"] == 5

    daemon.closing = True  # 收尾阶段：不再往会话里写任何事件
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
    assert asyncio.run(daemon._pick_page()) is None  # 一个标签页都没有：返回 None，由调用方报错
    session.close()
