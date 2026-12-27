import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from jweaver import autoreplay, cli, report
from jweaver.config import Config
from jweaver.daemon import RecorderDaemon
from jweaver.scriptgen import Step, checkpoint_key_texts, generate_script
from jweaver.session import RecordingSession
from jweaver.visible_text import (
    VISIBLE_LINES_JS,
    is_volatile_text,
    visible_lines,
)


def test_visible_lines_filters_dedupes_and_caps() -> None:
    text = "\n".join(["  欢迎使用  ", "a", "订单管理", "订单管理", "x" * 41] + [f"行{i}" for i in range(100)])
    lines = visible_lines(text)
    assert lines[:3] == ["欢迎使用", "订单管理", "行0"]
    assert len(lines) == 80
    assert "a" not in lines and "x" * 41 not in lines


def test_is_volatile_text_excludes_dates_and_numbers() -> None:
    assert is_volatile_text("2024-01-01")
    assert is_volatile_text("12:30")
    assert is_volatile_text("1月2日")
    assert is_volatile_text("100")
    assert is_volatile_text("42")
    assert not is_volatile_text("第 2 步")
    assert not is_volatile_text("共 3 条记录")
    assert not is_volatile_text("订单已提交")


def test_match_key_texts_requires_sixty_percent() -> None:
    matched, missing, ratio, passed, status = autoreplay.match_key_texts(
        ["a", "b", "c", "d", "e"], ["a", "b", "c"]
    )
    assert matched == ["a", "b", "c"] and missing == ["d", "e"]
    assert ratio == 0.6 and passed and status == "通过"
    matched, missing, ratio, passed, status = autoreplay.match_key_texts(
        ["a", "b", "c", "d", "e"], ["a", "b"]
    )
    assert not passed and status == "关键文字不足六成"
    matched, missing, ratio, passed, status = autoreplay.match_key_texts([], ["页面"])
    assert not passed and status == "没有可核对的关键文字" and matched == []


def test_checkpoint_key_texts_prefers_new_visible_lines_and_excludes_volatile(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit(
        "checkpoint",
        page="p1",
        url="https://x.test/",
        title="订单页",
        label="第一个",
        t=1_000,
        visibleLines=["欢迎", "订单管理", "2024-01-01", "100", "第 2 步"],
    )
    session.emit(
        "checkpoint",
        page="p1",
        url="https://x.test/",
        title="订单页",
        label="第二个",
        t=2_000,
        visibleLines=["欢迎", "订单管理", "操作完成", "结果已保存", "共 3 条", "42"],
    )
    session.close()
    items = checkpoint_key_texts(report.read_events(session.dir), session.dir)
    assert items[0]["texts"] == ["欢迎", "订单管理", "第 2 步"]
    assert items[1]["texts"] == ["操作完成", "结果已保存", "共 3 条", "欢迎", "订单管理"]


def test_checkpoint_key_texts_zero_visible_lines_never_falls_back(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    click = session.emit("click", page="p1", url="https://x.test/", el={"tag": "button", "text": "提交"}, t=1_000)
    _, dom = session.step_paths(click["seq"], "click")
    dom.write_text("<html><body><p>快照文字</p></body></html>", encoding="utf-8")
    session.write_evidence(click["seq"], dom=f"dom/{dom.name}")
    session.emit(
        "checkpoint",
        page="p1",
        url="https://x.test/",
        title="订单页",
        label="节点",
        t=2_000,
        visibleLines=[],
    )
    session.close()
    assert checkpoint_key_texts(report.read_events(session.dir), session.dir)[0]["texts"] == []


def test_checkpoint_key_texts_old_recording_falls_back_to_snapshot(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    click = session.emit("click", page="p1", url="https://x.test/", el={"tag": "button", "text": "提交"}, t=1_000)
    _, dom = session.step_paths(click["seq"], "click")
    dom.write_text("<html><body><p>快照文字</p></body></html>", encoding="utf-8")
    session.write_evidence(click["seq"], dom=f"dom/{dom.name}")
    session.emit("checkpoint", page="p1", url="https://x.test/", title="订单页", label="节点", t=2_000)
    session.close()
    assert checkpoint_key_texts(report.read_events(session.dir), session.dir)[0]["texts"] == ["快照文字"]


def test_generate_script_uses_visible_lines_for_checkpoint_texts(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    session.emit("session_start", port=9821, t=1_000)
    session.emit("page_open", page="p1", url="https://x.test/", title="订单页", t=1_100)
    session.emit(
        "checkpoint",
        page="p1",
        url="https://x.test/",
        title="订单页",
        label="提交完成",
        t=1_200,
        visibleLines=["订单已提交", "客户名称"],
    )
    session.close()
    code = Path(generate_script(session.dir)["script"]).read_text(encoding="utf-8")
    assert "'texts': ['订单已提交', '客户名称']" in code
    compile(code, "generated", "exec")


class _Page:
    def __init__(self, url="https://x.test/", title="页", lines=None) -> None:
        self.url = url
        self._title = title
        self.lines = lines or []
        self.goto_calls = []
        self.screenshot_calls = []

    def is_closed(self) -> bool:
        return False

    def title(self):
        return self._title

    def evaluate(self, script, arg=None):
        if script == VISIBLE_LINES_JS:
            return self.lines
        return None

    def screenshot(self, path=None) -> None:
        self.screenshot_calls.append(path)

    def goto(self, url, **kwargs):
        self.goto_calls.append((url, kwargs))
        self.url = url

    def set_default_timeout(self, timeout) -> None:
        self.timeout = timeout

    def on(self, event, handler) -> None:
        self.handler = handler


class _DaemonPage(_Page):
    async def title(self):
        return self._title

    async def evaluate(self, script, arg=None):
        if script == VISIBLE_LINES_JS:
            return self.lines
        if "visibilityState" in script:
            return True
        return None

    async def screenshot(self, path=None) -> None:
        self.screenshot_calls.append(path)


def test_daemon_checkpoint_records_visible_lines(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path / "s", port=9821)
    daemon = RecorderDaemon(session, 9821)
    page = _DaemonPage(lines=["订单已提交", "客户名称"])
    daemon.pages[page] = "p1"
    daemon.last_page = "p1"
    result = asyncio.run(daemon.checkpoint("提交完成"))
    session.close()
    assert result["index"] == 1
    events = report.read_events(session.dir)
    checkpoint = next(event for event in events if event["type"] == "checkpoint")
    assert checkpoint["visibleLines"] == ["订单已提交", "客户名称"]


class _FakeContext:
    def __init__(self, pages=None) -> None:
        self.pages = list(pages or [])
        self.new_page_calls = 0

    def new_page(self):
        self.new_page_calls += 1
        page = _Page(url="about:blank")
        self.pages.append(page)
        return page


def _runner(tmp_path: Path) -> autoreplay.ReplayRunner:
    return autoreplay.ReplayRunner(
        tmp_path,
        tmp_path / "script.py",
        tmp_path / "run",
        Config(home=tmp_path / "home", port=9821),
    )


def test_open_main_page_uses_new_tab_with_no_restart(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    runner.no_restart = True
    existing = _Page()
    context = _FakeContext([existing])
    runner.context = context
    runner.module = SimpleNamespace(TIMEOUT_MS=1000, START_URL="https://x.test/", handle_dialog=lambda dialog: None)
    page = runner.open_main_page()
    assert context.new_page_calls == 1
    assert runner.pages["p1"] is page and page is not existing
    assert page.goto_calls[0][0] == "https://x.test/"


def test_open_main_page_uses_first_tab_after_restart(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    first = _Page()
    context = _FakeContext([first])
    runner.context = context
    runner.module = SimpleNamespace(TIMEOUT_MS=1000, START_URL="https://x.test/", handle_dialog=lambda dialog: None)
    assert runner.open_main_page() is first
    assert context.new_page_calls == 0
    assert first.goto_calls[0][0] == "https://x.test/"


def test_repair_skip_allows_one_step_between_checkpoints(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    runner.steps_meta = [Step("open", "打开", "p1"), Step("click", "点击", "p1"), Step("checkpoint", "节点", "p1", checkpoint=True)]
    assert runner.repair_skip(2) == {
        "method": autoreplay.REPAIR_SKIP, "tried": True, "ok": True, "detail": "",
    }
    runner.skips_since_checkpoint = 1
    denied = runner.repair_skip(2)
    assert denied["ok"] is False and "最多跳过一步" in denied["detail"]
    runner.skips_since_checkpoint = 0
    runner.steps_meta = [Step("open", "打开", "p1"), Step("click", "点击", "p1")]
    denied = runner.repair_skip(2)
    assert denied["ok"] is False and "没有关键节点" in denied["detail"]


def test_repair_restore_fails_when_key_texts_do_not_match(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    page = _Page(lines=["其它内容"])
    runner.pages["p1"] = page
    runner.module = SimpleNamespace(
        TIMEOUT_MS=1000,
        settle=lambda page, url, title: None,
    )
    runner.last_checkpoint = {
        "actual_url": "https://x.test/home",
        "expected_url": "https://x.test/home",
        "expected_title": "首页",
        "texts": ["订单管理"],
    }
    result = runner.repair_restore(lambda pages, context: None, SimpleNamespace(page="p1"))
    assert result["tried"] is True and result["ok"] is False
    assert result["detail"] == "关键文字对不上"
    assert page.goto_calls[0][0] == "https://x.test/home"


def test_repair_restore_retries_when_key_texts_match(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    page = _Page(url="https://x.test/home", title="首页", lines=["订单管理"])
    runner.pages["p1"] = page
    calls = []

    def step(pages, context):
        calls.append("step")

    runner.module = SimpleNamespace(
        TIMEOUT_MS=1000,
        DIALOG_ERRORS=[],
        DIALOG_PAGE=None,
        settle=lambda page, url, title: None,
    )
    runner.last_checkpoint = {
        "actual_url": "https://x.test/home",
        "expected_url": "https://x.test/home",
        "expected_title": "首页",
        "texts": ["订单管理"],
    }
    result = runner.repair_restore(step, SimpleNamespace(page="p1"))
    assert result["ok"] is True and calls == ["step"]


def test_repair_stable_triples_timeout_and_restores_it(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    runner.base_timeout = 1_000
    seen = []

    def step(pages, context):
        seen.append(runner.module.TIMEOUT_MS)
        raise RuntimeError("还没出现")

    runner.module = SimpleNamespace(TIMEOUT_MS=1_000, DIALOG_ERRORS=[], DIALOG_PAGE=None)
    result = runner.repair_stable(step)
    assert seen == [3_000]
    assert runner.module.TIMEOUT_MS == 1_000
    assert result["ok"] is False and "还没出现" in result["detail"]


def test_restart_browser_closes_waits_and_relaunches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    order = []
    monkeypatch.setattr(autoreplay.cdp, "find_browser_process", lambda port, user_data_dir: SimpleNamespace(pid=11))
    monkeypatch.setattr(autoreplay, "graceful_close", lambda port, pw=None: order.append("close"))
    monkeypatch.setattr(autoreplay, "wait_for_exit", lambda user_data_dir: order.append("wait") or True)
    monkeypatch.setattr(autoreplay.browser, "launch", lambda cfg: order.append("launch") or {"launched": True, "pid": 12})
    cfg = Config(home=tmp_path, port=9821)
    result = autoreplay.restart_browser(cfg)
    assert order == ["close", "wait", "launch"]
    assert result == {"restarted": True, "launched": True, "pid": 12}


def test_restart_browser_errors_when_browser_does_not_exit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(autoreplay.cdp, "find_browser_process", lambda port, user_data_dir: SimpleNamespace(pid=11))
    monkeypatch.setattr(autoreplay, "graceful_close", lambda port, pw=None: None)
    monkeypatch.setattr(autoreplay, "wait_for_exit", lambda user_data_dir: False)
    monkeypatch.setattr(autoreplay.browser, "launch", lambda cfg: pytest.fail("不应该重新启动"))
    with pytest.raises(RuntimeError, match="没有在 20 秒内退出"):
        autoreplay.restart_browser(Config(home=tmp_path, port=9821))


def test_restart_browser_reports_a_browser_that_never_becomes_ready(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(autoreplay.cdp, "find_browser_process", lambda port, user_data_dir: None)
    monkeypatch.setattr(
        autoreplay.browser,
        "launch",
        lambda cfg: (_ for _ in ()).throw(RuntimeError("Chrome 已启动，但 20 秒内调试端口 9821 仍未就绪。")),
    )
    with pytest.raises(RuntimeError, match="仍未就绪"):
        autoreplay.restart_browser(Config(home=tmp_path, port=9821))


def test_graceful_close_sends_browser_close(monkeypatch: pytest.MonkeyPatch) -> None:
    import playwright.sync_api

    sent = []

    class Session:
        def send(self, method):
            sent.append(method)

    class Browser:
        def new_browser_cdp_session(self):
            return Session()

    class PW:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a, **k: Browser()))

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(playwright.sync_api, "sync_playwright", PW)
    autoreplay.graceful_close(9899)
    assert sent == ["Browser.close"]


def test_cli_replay_returns_one_when_checkpoints_fail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(
        cli.autoreplay,
        "replay_session",
        lambda session_dir, cfg, no_restart=False, human_wait=False, time_limit=5.0: {
            "all_passed": False,
            "checkpoints_passed": 0,
            "checkpoints_total": 1,
            "failed_step": "步骤 3 关键节点「完成」",
            "report": str(tmp_path / "report.md"),
        },
    )
    assert cli.main(["--home", str(tmp_path), "--port", "9899", "replay", str(tmp_path)]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["all_passed"] is False and output["checkpoints_total"] == 1


def test_report_markdown_has_side_by_side_shots_and_failure_material(tmp_path: Path) -> None:
    data = {
        "session_dir": "/tmp/session",
        "script": "/tmp/session/generated_script.py",
        "started_at": "2026-12-27T10:00:00+08:00",
        "finished_at": "2026-12-27T10:01:00+08:00",
        "restart": {"restarted": True, "launched": True},
        "all_passed": False,
        "checkpoints_passed": 0,
        "checkpoints_total": 1,
        "failed_step": {
            "number": 3,
            "title": "点击「提交」",
            "kind": "action",
            "error": "RuntimeError: 元素未出现",
            "recorded_screenshot": "screenshots/step_0003_click.png",
            "failure_screenshot": "failure_03.png",
            "recorded_dom": "dom/step_0003_click.html",
            "repairs": [
                {"method": autoreplay.REPAIR_STABLE, "tried": True, "ok": False, "detail": "元素未出现"},
                {"method": autoreplay.REPAIR_RESTORE, "tried": False, "ok": False, "detail": "没有上一个关键节点"},
            ],
        },
        "steps": [
            {"number": 1, "title": "打开起始页", "result": "通过", "duration_ms": 10, "repair": "", "skip_validated": None, "recorded_screenshot": "", "url_changes": [], "new_pages": [], "dialogs": 0, "error": ""},
            {"number": 3, "title": "点击「提交」", "result": "失败", "duration_ms": 20, "repair": "", "skip_validated": None, "recorded_screenshot": "screenshots/step_0003_click.png", "url_changes": [], "new_pages": [], "dialogs": 0, "error": "RuntimeError: 元素未出现"},
        ],
        "checkpoints": [
            {
                "index": 1, "label": "完成", "passed": False, "status": "关键文字不足六成",
                "url_ok": True, "title_ok": True, "expected_url": "https://x/", "actual_url": "https://x/",
                "expected_title": "页", "actual_title": "页", "texts": ["订单管理", "结果已保存"],
                "matched": ["订单管理"], "missing": ["结果已保存"], "ratio": 0.5,
                "recorded_screenshot": "screenshots/checkpoint_01_完成.png", "replay_screenshot": "checkpoint_01_完成.png",
            }
        ],
        "no_text_checkpoints": [],
    }
    text = autoreplay._report_markdown(data)
    assert "| 录制 | 重放 |" in text
    assert "../../screenshots/checkpoint_01_完成.png" in text
    assert "## 失败步骤" in text and "step_03" in text
    assert "试过的修法" in text and autoreplay.REPAIR_STABLE in text
    assert "../../dom/step_0003_click.html" in text
    assert "../../screenshots/step_0003_click.png" in text and "failure_03.png" in text


def test_report_markdown_lists_checkpoints_without_key_texts() -> None:
    data = {
        "session_dir": "/tmp/s", "script": "/tmp/s/generated_script.py",
        "started_at": "a", "finished_at": "b", "restart": {"restarted": False, "launched": False},
        "all_passed": False, "checkpoints_passed": 0, "checkpoints_total": 1, "failed_step": None,
        "steps": [], "no_text_checkpoints": [],
        "checkpoints": [{
            "index": 1, "label": "空节点", "passed": False, "status": autoreplay.STATUS_NO_TEXTS,
            "url_ok": True, "title_ok": True, "expected_url": "", "actual_url": "",
            "expected_title": "", "actual_title": "", "texts": [], "matched": [], "missing": [],
            "ratio": 0.0, "recorded_screenshot": "", "replay_screenshot": "",
        }],
        "report_md": "/tmp/s/replay/x/report.md", "report_json": "/tmp/s/replay/x/report.json",
    }
    data["no_text_checkpoints"] = data["checkpoints"]
    text = autoreplay._report_markdown(data)
    assert "## 没有可核对的关键文字" in text and "空节点" in text


_MINIMAL_SCRIPT = """
TIMEOUT_MS = 10_000
WAIT_MIN = 0.6
WAIT_MAX = 1.8
ARTIFACTS_DIR = None
CHECKPOINT_RUNS = []
DIALOG_SEEN = []
DIALOG_ERRORS = []
DIALOG_PAGE = None
CHECKPOINTS = []
def human_wait(page):
    return WAIT_MIN
"""


def test_load_module_disables_human_wait_and_caps_selector_timeout(tmp_path: Path) -> None:
    (tmp_path / "script.py").write_text(_MINIMAL_SCRIPT, encoding="utf-8")
    runner = _runner(tmp_path)
    runner.load_module()
    assert runner.module.WAIT_MIN == 0 and runner.module.WAIT_MAX == 0
    assert runner.module.human_wait(None) == 0
    assert runner.base_timeout == 4_000 and runner.selector_timeout == 4_000


def test_load_module_keeps_human_wait_when_asked(tmp_path: Path) -> None:
    (tmp_path / "script.py").write_text(_MINIMAL_SCRIPT, encoding="utf-8")
    runner = autoreplay.ReplayRunner(
        tmp_path, tmp_path / "script.py", tmp_path / "run",
        Config(home=tmp_path / "home", port=9821), human_wait=True,
    )
    runner.load_module()
    assert runner.module.WAIT_MIN == 0.6 and runner.module.WAIT_MAX == 1.8
    assert runner.module.human_wait(None) == 0.6


class _Locator:
    def __init__(self, visible: bool) -> None:
        self._visible = visible

    @property
    def first(self):
        return self

    def filter(self, **_kwargs):
        return self

    def is_visible(self) -> bool:
        return self._visible


def test_wait_for_selector_polls_all_candidates_until_one_is_visible(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    runner.selector_timeout = 200
    hidden = _Locator(False)
    visible = _Locator(True)
    specs = [("role", "button", "开始处理"), ("css", "#go", "")]
    runner.module = SimpleNamespace(make_locator=lambda page, spec: visible if spec[0] == "css" else hidden)
    assert runner._wait_for_selector(None, specs) is visible

    runner.selector_timeout = 50
    runner.module = SimpleNamespace(make_locator=lambda page, spec: hidden)
    with pytest.raises(RuntimeError, match="元素未出现"):
        runner._wait_for_selector(None, specs)


class _PollPage:
    def __init__(self) -> None:
        self.url = "https://x.test/"
        self.screenshots = []
        self.waits = 0

    def title(self):
        return "订单页"

    def evaluate(self, script, arg=None):
        if script == VISIBLE_LINES_JS:
            return ["订单管理", "客户名称"]
        return None

    def wait_for_load_state(self, *_args, **_kwargs):
        self.waits += 1
        raise AssertionError("不应该等网络空闲")

    def screenshot(self, path=None, full_page=True) -> None:
        self.screenshots.append((path, full_page))


def test_checkpoint_polls_and_does_not_wait_for_network_idle(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    runner.base_timeout = 1_000
    page = _PollPage()
    runner.module = SimpleNamespace(
        CHECKPOINTS=[{"texts": ["订单管理"]}],
        TIMEOUT_MS=10_000,
    )
    result = runner._checkpoint(page, "提交完成", "https://x.test/", "订单页")
    assert result.endswith("checkpoint_01_提交完成.png")
    assert page.waits == 0
    assert page.screenshots[0][1] is False
    assert runner.checkpoints[0]["passed"] is True


def test_report_markdown_includes_total_and_restart_durations() -> None:
    data = {
        "session_dir": "/tmp/s", "script": "/tmp/s/generated_script.py",
        "started_at": "a", "finished_at": "b", "duration_ms": 305,
        "restart": {"restarted": True, "launched": True, "duration_ms": 555},
        "all_passed": True, "checkpoints_passed": 1, "checkpoints_total": 1,
        "failed_step": None, "steps": [], "checkpoints": [], "no_text_checkpoints": [],
    }
    text = autoreplay._report_markdown(data)
    assert "总耗时：305 ms" in text
    assert "浏览器：已正常退出并重新启动（555 ms）" in text


def test_run_steps_stops_at_the_time_limit(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    runner.started_clock = time.monotonic()
    runner.module = SimpleNamespace(STEPS=[(1, "打开起始页", lambda pages, context: None, "")])
    runner.run_steps(time.monotonic() - 1)
    assert runner.failed_step["time_limit_exceeded"] is True
    assert "超过总时限" in runner.failed_step["error"]
    assert "停在第 1 步" in runner.failed_step["error"]


def _run_described_step(tmp_path: Path, descriptions: dict | None):
    runner = _runner(tmp_path)
    runner.module = SimpleNamespace(
        STEPS=[(1, "打开起始页", lambda pages, context: None, "")],
        DIALOG_ERRORS=[],
        DIALOG_PAGE=None,
        DIALOG_SEEN=[],
    )
    if descriptions is not None:
        runner.module.DESCRIPTIONS = descriptions
    runner.run_steps(time.monotonic() + 1)
    return runner


def test_run_steps_uses_step_name_when_description_is_empty(tmp_path: Path, capsys) -> None:
    runner = _run_described_step(tmp_path, {})
    assert "[步骤 1] 打开起始页 → 通过" in capsys.readouterr().out


def test_run_steps_uses_description_in_output_and_report(tmp_path: Path, capsys) -> None:
    runner = _run_described_step(tmp_path, {1: "展开 dm 文件夹"})
    assert "[步骤 1] 展开 dm 文件夹 → 通过" in capsys.readouterr().out
    now = datetime.now().astimezone()
    data = runner.build_report(now, now, {"restarted": False, "launched": False})
    assert data["steps"][0]["title"] == "展开 dm 文件夹"
    assert "| 1 | 展开 dm 文件夹 | 通过 |" in autoreplay._report_markdown(data)


def test_old_script_without_descriptions_replays_step_name(tmp_path: Path, capsys) -> None:
    runner = _run_described_step(tmp_path, None)
    assert not hasattr(runner.module, "DESCRIPTIONS")
    assert "[步骤 1] 打开起始页 → 通过" in capsys.readouterr().out


def test_step_timeouts_are_far_below_the_minimum_time_limit() -> None:
    worst = (
        autoreplay.REPLAY_TIMEOUT_MS
        + autoreplay.STABLE_TIMEOUT_MS
        + autoreplay.REPLAY_TIMEOUT_MS * 3
        + 10_000
        + autoreplay.REPLAY_TIMEOUT_MS * 2
    )
    assert worst < (
        autoreplay.MIN_RECORDING_MINUTES
        * autoreplay.TIME_LIMIT_MULTIPLIER
        * 60_000
    )


def _time_limit_recording(tmp_path: Path, duration_ms: int, manifest: bool = True) -> Path:
    directory = tmp_path / "recording"
    directory.mkdir()
    started = 1_000_000
    events = [
        {"seq": 1, "t": started, "type": "session_start"},
        {"seq": 2, "t": started + duration_ms, "type": "session_end"},
    ]
    (directory / report.EVENTS_FILE).write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )
    if manifest:
        (directory / report.MANIFEST_FILE).write_text(
            json.dumps({"duration_ms": duration_ms}), encoding="utf-8"
        )
    return directory


def test_default_time_limit_is_five_times_recording_duration(tmp_path: Path) -> None:
    directory = _time_limit_recording(tmp_path, 120_000)
    info = autoreplay.resolve_time_limit(directory)
    assert info["time_limit_minutes"] == 10
    assert info["recording_duration_ms"] == 120_000
    assert info["time_limit_multiplier"] == 5
    assert info["time_limit_source"] == "recording_duration"
    assert "录制时长 2 分钟" in info["time_limit_rule"]
    assert "乘 5" in info["time_limit_rule"]


def test_short_recording_time_limit_uses_one_minute_minimum(tmp_path: Path) -> None:
    directory = _time_limit_recording(tmp_path, 12_000)
    info = autoreplay.resolve_time_limit(directory)
    assert info["time_limit_minutes"] == 5
    assert info["recording_duration_minutes"] == 0.2
    assert "不足 1 分钟按 1 分钟计" in info["time_limit_rule"]


def test_explicit_time_limit_overrides_recording_duration(tmp_path: Path) -> None:
    directory = _time_limit_recording(tmp_path, 120_000)
    info = autoreplay.resolve_time_limit(directory, override_minutes=0.75)
    assert info["time_limit_minutes"] == 0.75
    assert info["time_limit_source"] == "override"
    assert info["time_limit_multiplier"] is None
    assert "--time-limit" in info["time_limit_rule"]


def test_recording_duration_falls_back_to_first_and_last_events(tmp_path: Path) -> None:
    directory = _time_limit_recording(tmp_path, 120_000, manifest=False)
    info = autoreplay.resolve_time_limit(directory)
    assert info["recording_duration_ms"] == 120_000
    assert info["time_limit_minutes"] == 10


def test_replay_session_output_includes_time_limit_basis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = _time_limit_recording(tmp_path, 120_000)
    (directory / "generated_script.py").write_text("", encoding="utf-8")

    class Runner:
        def __init__(self, *_args, time_limit_info, **_kwargs) -> None:
            self.time_limit_info = time_limit_info

        def run(self) -> dict:
            data = {
                "session_dir": str(directory), "all_passed": True,
                "checkpoints_passed": 0, "checkpoints_total": 0, "failed_step": None,
                "restart": {}, "duration_ms": 0, "time_limit_exceeded": False,
                "report_md": str(directory / "report.md"),
                "report_json": str(directory / "report.json"),
            }
            data.update(self.time_limit_info)
            return data

    monkeypatch.setattr(autoreplay, "ReplayRunner", Runner)
    result = autoreplay.replay_session(
        directory, Config(home=tmp_path / "home", port=9821)
    )
    assert result["time_limit_minutes"] == 10
    assert result["recording_duration_ms"] == 120_000
    assert result["time_limit_multiplier"] == 5
    assert "录制时长 2 分钟" in result["time_limit_rule"]


def test_report_markdown_includes_time_limit_basis() -> None:
    info = {
        "time_limit_minutes": 10,
        "time_limit_rule": "录制时长 2 分钟，乘 5",
    }
    data = {
        "session_dir": "/tmp/s", "script": "/tmp/s/generated_script.py",
        "started_at": "a", "finished_at": "b", "duration_ms": 305,
        "restart": {}, "all_passed": True, "checkpoints_passed": 0,
        "checkpoints_total": 0, "failed_step": None, "steps": [],
        "checkpoints": [], "no_text_checkpoints": [],
    }
    data.update(info)
    text = autoreplay._report_markdown(data)
    assert "- 总时限：10 分钟" in text
    assert "录制时长 2 分钟" in text and "乘 5" in text


def test_cli_replay_passes_the_time_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys) -> None:
    seen = {}

    def fake(session_dir, cfg, no_restart=False, human_wait=False, time_limit=None):
        seen["time_limit"] = time_limit
        return {
            "all_passed": True, "checkpoints_passed": 0, "checkpoints_total": 0,
            "failed_step": None, "time_limit_minutes": 0.5,
            "time_limit_source": "override", "recording_duration_ms": 120_000,
            "time_limit_multiplier": None,
            "time_limit_rule": "命令行 --time-limit 覆盖；录制时长 2 分钟",
        }

    monkeypatch.setattr(cli.autoreplay, "replay_session", fake)
    assert cli.main([
        "--home", str(tmp_path), "--port", "9899",
        "replay", str(tmp_path), "--time-limit", "0.5",
    ]) == 0
    assert seen["time_limit"] == 0.5
    output = json.loads(capsys.readouterr().out)
    assert output["time_limit_minutes"] == 0.5
    assert output["time_limit_source"] == "override"
    assert "--time-limit" in output["time_limit_rule"]
