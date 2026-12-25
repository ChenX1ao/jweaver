"""启动器与安全护栏：只动「自己启动的那台浏览器」，日常 Chrome 永远安全。"""
import contextlib
import io
import json
import socket
import subprocess
from pathlib import Path

import pytest

from jweaver import browser, cdp
from jweaver.config import Config

PS_OUTPUT = f"""\
 1001 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --restore-last-session
 1002 /Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework/Versions/159.0.0/Helpers/Google Chrome Helper (Renderer).app/Contents/MacOS/Google Chrome Helper (Renderer) --type=renderer --user-data-dir=/Users/me/jw --remote-debugging-port=9821
 2002 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/Users/me/jw --remote-debugging-port=9821 --no-first-run
 3003 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/Users/me/other --remote-debugging-port=9333
"""


@pytest.fixture
def fake_ps(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(args, **kwargs):
        assert args[:2] == ["ps", "-axo"]
        return subprocess.CompletedProcess(args, 0, stdout=PS_OUTPUT, stderr="")

    monkeypatch.setattr(subprocess, "run", run)


def test_find_browser_process_matches_main_process_only(fake_ps, tmp_path: Path) -> None:
    proc = cdp.find_browser_process(9821)
    assert proc.pid == 2002  # 渲染子进程（1002）和日常 Chrome（1001）都不算


def test_ownership_check_rejects_other_profiles(fake_ps, tmp_path: Path) -> None:
    mine = cdp.find_browser_process(9821, user_data_dir=tmp_path / "jw")
    other = cdp.find_browser_process(9821, user_data_dir=tmp_path / "not-mine")
    assert mine is None and other is None  # 进程表里的目录是 /Users/me/jw，与两者都不一致
    assert cdp.find_browser_process(9333, "/Users/me/other").pid == 3003


def test_find_browser_process_returns_none_when_port_unused(fake_ps) -> None:
    assert cdp.find_browser_process(1) is None


def test_version_returns_none_when_browser_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(cdp.urllib.request, "urlopen", boom)
    assert cdp.version(9821) is None
    assert cdp.list_pages(9821) == []


def test_list_pages_keeps_only_page_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = [
        {"type": "page", "title": "A", "url": "https://a.test/"},
        {"type": "service_worker", "title": "", "url": "chrome-extension://x/bg.js"},
        "junk",
    ]
    monkeypatch.setattr(cdp, "fetch", lambda port, path, timeout=1.0: payload)
    assert cdp.list_pages(9821) == [{"title": "A", "url": "https://a.test/"}]


def test_port_open_detects_a_listener() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        assert cdp.port_open(server.getsockname()[1]) is True
    assert cdp.port_open(1) is False


def _cfg(tmp_path: Path) -> Config:
    return Config(home=tmp_path, port=9899, user_data_dir=tmp_path / "profile", chrome_app=str(tmp_path / "Chrome.app"))


def test_launch_refuses_when_port_is_taken_by_another_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None if data_dir else cdp.BrowserProcess(1, "/elsewhere", port))
    monkeypatch.setattr(browser, "port_open", lambda port: True)
    with pytest.raises(RuntimeError, match="别的浏览器"):
        browser.launch(cfg)


def test_launch_refuses_when_port_is_taken_by_any_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "port_open", lambda port: True)
    with pytest.raises(RuntimeError, match="其他程序占用"):
        browser.launch(_cfg(tmp_path))


def test_launch_refuses_when_chrome_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    with pytest.raises(RuntimeError, match="未找到 Chrome"):
        browser.launch(_cfg(tmp_path))


def test_launch_builds_the_two_flag_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """启动器 = 独立数据目录 + 调试端口；不复制、不修改 Chrome。"""
    cfg = _cfg(tmp_path)
    (tmp_path / "Chrome.app").mkdir()
    calls: list[list[str]] = []
    started = cdp.BrowserProcess(pid=4242, user_data_dir=str(cfg.user_data_dir), port=cfg.port)

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(browser.subprocess, "run", fake_run)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: started if calls else None)
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    monkeypatch.setattr(browser, "_wait_ready", lambda port, timeout, pid: True)
    result = browser.launch(cfg, url="https://example.com", bring_to_front=False)
    assert result["launched"] is True
    assert calls == [[
        "open", "-n", "-a", str(tmp_path / "Chrome.app"), "--args",
        f"--user-data-dir={cfg.user_data_dir}", "--remote-debugging-port=9899",
        *browser.START_FLAGS, "https://example.com",
    ]]
    assert cfg.user_data_dir.is_dir()


def test_launch_reuses_running_browser_without_spawning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    mine = cdp.BrowserProcess(pid=7, user_data_dir=str(cfg.user_data_dir), port=cfg.port)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: mine)
    monkeypatch.setattr(browser, "version", lambda port: {"Browser": "Chrome/159"})
    monkeypatch.setattr(browser, "list_pages", lambda port: [])
    monkeypatch.setattr(browser, "focus", lambda cfg: {"focused": True, "method": "x"})
    result = browser.launch(cfg)
    assert result["launched"] is False and result["pid"] == 7 and result["focus"]["focused"] is True


def test_quit_never_touches_a_browser_we_did_not_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kills: list[int] = []
    monkeypatch.setattr(browser.os, "kill", lambda pid, sig: kills.append(pid))
    monkeypatch.setattr(
        browser,
        "find_browser_process",
        lambda port, data_dir=None: None if data_dir else cdp.BrowserProcess(999, "/daily-chrome", port),
    )
    result = browser.quit(_cfg(tmp_path))
    assert result["closed"] is False and "不是 jweaver 启动" in result["reason"]
    assert kills == []


def test_quit_sends_sigterm_to_our_browser_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    mine = cdp.BrowserProcess(pid=4242, user_data_dir=str(cfg.user_data_dir), port=cfg.port)
    signals: list[tuple[int, int]] = []
    alive = {"now": True}

    def fake_kill(pid, sig=0):
        if not sig:  # sig=0 是存活探测
            if not alive["now"]:
                raise OSError("gone")
            return
        signals.append((pid, sig))
        alive["now"] = False

    monkeypatch.setattr(browser.os, "kill", fake_kill)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: mine)
    result = browser.quit(cfg)
    assert result == {"closed": True, "pid": 4242, "forced": False}
    assert signals == [(4242, browser.signal.SIGTERM)]


def test_focus_reports_locked_screen_without_calling_osascript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    mine = cdp.BrowserProcess(pid=4242, user_data_dir=str(cfg.user_data_dir), port=cfg.port)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: mine)
    answers = {("lsappinfo", "front"): "ASN:0x0-0x3003:", ("lsappinfo", "find", "bundleid=com.apple.loginwindow"): 'ASN:0x0-0x3003-"loginwindow":'}
    monkeypatch.setattr(browser, "_capture", lambda args, timeout: answers.get(tuple(args), ""))
    monkeypatch.setattr(browser.subprocess, "run", lambda *a, **k: pytest.fail("锁屏时不该去调用 osascript"))
    result = browser.focus(cfg)
    assert result["focused"] is False and result["screen_locked"] is True


def test_focus_times_out_instead_of_hanging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    mine = cdp.BrowserProcess(pid=4242, user_data_dir=str(cfg.user_data_dir), port=cfg.port)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: mine)
    answers = {
        ("lsappinfo", "front"): "ASN:0x0-0x3003:",
        ("lsappinfo", "find", "bundleid=com.apple.loginwindow"): 'ASN:0x0-0x55-"loginwindow":',
        ("lsappinfo", "find", "pid=4242"): 'ASN:0x0-0x77-"Google_Chrome":',
    }
    monkeypatch.setattr(browser, "_capture", lambda args, timeout: answers.get(tuple(args), ""))

    def always_hangs(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 0))

    monkeypatch.setattr(browser.subprocess, "run", always_hangs)
    result = browser.focus(cfg)
    assert result["focused"] is False and "无响应" in result["reason"]
    assert result["reason"].count("无响应") == 2  # 两种方式各试了一次


def test_focus_detects_success_without_system_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    mine = cdp.BrowserProcess(pid=4242, user_data_dir=str(cfg.user_data_dir), port=cfg.port)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: mine)
    front = {"asn": "ASN:0x0-0x4004:"}   # 前台是别的应用（屏幕没锁）
    answers = {
        ("lsappinfo", "find", "bundleid=com.apple.loginwindow"): 'ASN:0x0-0x3003-"loginwindow":',
        ("lsappinfo", "find", "pid=4242"): 'ASN:0x0-0x77-"Google_Chrome":',
    }
    monkeypatch.setattr(browser, "_capture", lambda args, timeout: front["asn"] if tuple(args) == ("lsappinfo", "front") else answers.get(tuple(args), ""))

    def activate(args, **kwargs):
        front["asn"] = 'ASN:0x0-0x77-"Google_Chrome":'  # 第二种方式（AppKit）生效
        return subprocess.CompletedProcess(args, 0, stdout="true", stderr="")

    monkeypatch.setattr(browser.subprocess, "run", activate)
    result = browser.focus(cfg)
    assert result == {"pid": 4242, "focused": True, "method": "system-events"}


def test_status_shape_when_nothing_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "version", lambda port: None)
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    status = browser.status(_cfg(tmp_path))
    assert status["running"] is False and status["ready"] is False and status["pid"] is None
    assert status["port_in_use"] is False and status["pages"] == []


def test_open_url_puts_a_new_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    class Response:
        def read(self) -> bytes:
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        return Response()

    monkeypatch.setattr(browser.urllib.request, "urlopen", fake_urlopen)
    browser.open_url(Config(home="/tmp/jw-x", port=9821), "https://example.com/a?b=1 c")
    assert seen == ["http://127.0.0.1:9821/json/new?https://example.com/a?b=1%20c"]


def test_cli_config_command_prints_json(tmp_path: Path) -> None:
    from jweaver.cli import main

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(["--home", str(tmp_path), "--port", "9876", "config", "--init"])
    payload = json.loads(out.getvalue())
    assert code == 0 and payload["port"] == 9876 and payload["written"] == str(tmp_path / "config.toml")
