import json
from types import SimpleNamespace

import pytest

from jweaver import cli
from jweaver import probe
from jweaver.config import Config


class _Locator:
    def __init__(self, page, visible_only=False) -> None:
        self.page = page
        self.visible_only = visible_only

    def count(self) -> int:
        return self.page.visible_count if self.visible_only else self.page.matches

    def filter(self, **_kwargs):
        return _Locator(self.page, True)

    @property
    def first(self):
        return self

    def bounding_box(self):
        return self.page.box

    def evaluate(self, script, arg=None):
        return self.page.tag if "tagName" in script else self.page.text

    def element_handle(self):
        return object()

    def click(self, *args, **kwargs):
        raise AssertionError("probe 不应点击")

    def fill(self, *args, **kwargs):
        raise AssertionError("probe 不应输入")


class _Page:
    def __init__(self, *, matches=0, visible=None, box=None, hit=None, text="", tag="div") -> None:
        self.matches = matches
        self.visible_count = matches if visible is None else visible
        self.box = box
        self.hit = hit or {"tag": "", "class": "", "is_target": True}
        self.text = text
        self.tag = tag

    def get_by_text(self, value, **_kwargs):
        return _Locator(self)

    get_by_role = get_by_label = get_by_placeholder = get_by_title = get_by_test_id = get_by_text
    locator = get_by_text

    def evaluate(self, script, arg=None):
        if "innerWidth" in script:
            return {"width": 1280, "height": 720}
        if "elementFromPoint" in script:
            return self.hit
        if "visibilityState" in script:
            return "visible"
        raise AssertionError(script)


def _box(x=100, y=100, width=50, height=20) -> dict:
    return {"x": x, "y": y, "width": width, "height": height}


@pytest.mark.parametrize(
    ("page_kwargs", "expected"),
    [
        (dict(matches=1, box=_box(), hit={"tag": "button", "class": "", "is_target": True}), "找得到，可以点"),
        (dict(matches=1, box=_box(), hit={"tag": "div", "class": "mask", "is_target": False}), "找到了但被挡住"),
        (dict(matches=1, box=_box(y=5000)), "找到了但在可视区域外"),
        (dict(matches=0), "没找到"),
        (dict(matches=2, box=_box()), "匹配到多个可见的"),
    ],
)
def test_probe_covers_five_conclusions(page_kwargs, expected) -> None:
    result = probe.probe_locator(_Page(**page_kwargs), ("text", "ods", ""))
    assert result["conclusion"] == expected
    json.dumps(result, ensure_ascii=False)


def test_probe_reports_the_first_visible_match_and_blocker() -> None:
    page = _Page(
        matches=3, visible=1, box=_box(10, 20, 30, 40), text="ods" * 40, tag="span",
        hit={"tag": "div", "class": "ant-modal-mask", "is_target": False},
    )
    result = probe.probe_locator(page, ("text", "ods", ""))
    assert result["matches"] == 3 and result["visible"] == 1
    first = result["first_visible"]
    assert first["tag"] == "span" and len(first["text"]) == 80
    assert first["x"] == 10 and first["y"] == 20
    assert first["width"] == 30 and first["height"] == 40
    assert first["in_viewport"] is True
    assert result["hit"] == {"tag": "div", "class": "ant-modal-mask", "is_target": False}
    assert result["blocked_by"] == "div.ant-modal-mask"
    assert result["conclusion"] == "找到了但被挡住"


def test_parse_spec_matches_generated_script_specs() -> None:
    assert probe.parse_spec(["text", "ods"]) == ("text", "ods", "")
    assert probe.parse_spec(["role", "radio", "Development Mode"]) == ("role", "radio", "Development Mode")
    assert probe.parse_spec(["role", "radio"]) == ("role", "radio", None)
    assert probe.parse_spec(["testid", "save"]) == ("testid", "save", "data-testid")
    assert probe.parse_spec(["data", "x", "data-id"]) == ("data", "x", "data-id")
    with pytest.raises(ValueError, match="未知定位方式"):
        probe.parse_spec(["bogus", "x"])
    with pytest.raises(ValueError, match="只需要一个值"):
        probe.parse_spec(["text", "a", "b"])


def test_pick_page_prefers_visible_page_and_accepts_hints() -> None:
    pages = [
        SimpleNamespace(url="https://x.test/a", is_closed=lambda: False, evaluate=lambda script: "hidden"),
        SimpleNamespace(url="https://x.test/b", is_closed=lambda: False, evaluate=lambda script: "visible"),
    ]
    context = SimpleNamespace(pages=pages)
    assert probe.pick_page(context) is pages[1]
    assert probe.pick_page(context, "/b") is pages[1]
    assert probe.pick_page(context, "p1") is pages[0]
    with pytest.raises(ValueError, match="没有匹配的标签页"):
        probe.pick_page(context, "missing")


def test_run_probe_reports_browser_not_running(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import playwright.sync_api

    monkeypatch.setattr(
        playwright.sync_api, "sync_playwright",
        lambda: (_ for _ in ()).throw(RuntimeError("refused")),
    )
    with pytest.raises(RuntimeError, match="请先 `jw launch`"):
        probe.run_probe(Config(home=tmp_path, port=9899), ["text", "ods"])


def test_cli_probe_passes_spec_and_page(monkeypatch: pytest.MonkeyPatch, tmp_path, capsys) -> None:
    seen = {}

    def fake(cfg, parts, page_hint=""):
        seen["parts"] = parts
        seen["page"] = page_hint
        return {"conclusion": "没找到"}

    monkeypatch.setattr(cli.probe, "run_probe", fake)
    assert cli.main([
        "--home", str(tmp_path), "--port", "9899",
        "probe", "text", "ods", "--page", "p2",
    ]) == 0
    assert seen == {"parts": ["text", "ods"], "page": "p2"}
    assert json.loads(capsys.readouterr().out)["conclusion"] == "没找到"
