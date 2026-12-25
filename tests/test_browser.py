import subprocess
from pathlib import Path

import pytest

from jweaver import browser, cdp
from jweaver.config import Config
from jweaver.platform import PlatformError

PS_OUTPUT = """\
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


def test_find_browser_process_matches_main_process_only(fake_ps) -> None:
    assert cdp.find_browser_process(9821).pid == 2002


def test_ownership_check_rejects_other_profiles(fake_ps, tmp_path: Path) -> None:
    assert cdp.find_browser_process(9821, tmp_path / "jw") is None
    assert cdp.find_browser_process(9821, tmp_path / "not-mine") is None
    assert cdp.find_browser_process(9333, "/Users/me/other").pid == 3003


def test_find_browser_process_returns_none_when_port_unused(fake_ps) -> None:
    assert cdp.find_browser_process(1) is None


def test_version_returns_none_when_browser_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(cdp.urllib.request, "urlopen", boom)
    assert cdp.version(9821) is None


def test_port_open_detects_a_listener() -> None:
    import socket

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        assert cdp.port_open(server.getsockname()[1]) is True
    assert cdp.port_open(1) is False


def _cfg(tmp_path: Path) -> Config:
    return Config(home=tmp_path, port=9899, user_data_dir=tmp_path / "profile", chrome_app=str(tmp_path / "Chrome.app"))


class _Child:
    def poll(self) -> int:
        return 0


def test_launch_refuses_when_port_is_taken_by_another_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        browser,
        "find_browser_process",
        lambda port, data_dir=None: None if data_dir else cdp.BrowserProcess(1, "/elsewhere", port),
    )
    monkeypatch.setattr(browser, "port_open", lambda port: True)
    with pytest.raises(RuntimeError, match="别的浏览器"):
        browser.launch(_cfg(tmp_path))


def test_launch_refuses_when_port_is_taken_by_any_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "port_open", lambda port: True)
    with pytest.raises(RuntimeError, match="其他程序占用"):
        browser.launch(_cfg(tmp_path))


def test_launch_refuses_when_chrome_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    monkeypatch.setattr(browser, "find_process_using_data_dir", lambda data_dir: None)
    monkeypatch.setattr(browser, "default_chrome_user_data_dir", lambda: None)
    monkeypatch.setattr(browser, "_daily_chrome_running", lambda: False)
    monkeypatch.setattr(browser, "chrome_executable", lambda app: (_ for _ in ()).throw(PlatformError("未找到 Chrome")))
    with pytest.raises(RuntimeError, match="未找到 Chrome"):
        browser.launch(cfg)


def test_launch_builds_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    executable = tmp_path / "Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
    calls: list[list[str]] = []
    started = cdp.BrowserProcess(pid=4242, user_data_dir=str(cfg.user_data_dir), port=cfg.port)

    def popen(args, **kwargs):
        calls.append(args)
        return _Child()

    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: started if calls else None)
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    monkeypatch.setattr(browser, "find_process_using_data_dir", lambda data_dir: None)
    monkeypatch.setattr(browser, "default_chrome_user_data_dir", lambda: None)
    monkeypatch.setattr(browser, "_daily_chrome_running", lambda: False)
    monkeypatch.setattr(browser, "chrome_executable", lambda app: executable)
    monkeypatch.setattr(browser.subprocess, "Popen", popen)
    monkeypatch.setattr(browser, "_wait_ready", lambda port, timeout, pid: True)
    monkeypatch.setattr(browser, "version", lambda port: {"Browser": "Chrome/159"})
    result = browser.launch(cfg, url="https://example.com")
    assert result["launched"] is True and result["cdp_endpoint"] == "http://127.0.0.1:9899"
    assert calls == [[
        str(executable),
        f"--user-data-dir={cfg.user_data_dir}",
        "--remote-debugging-port=9899",
        "--no-first-run",
        "--no-default-browser-check",
        "https://example.com",
    ]]
    assert cfg.user_data_dir.is_dir()


def test_launch_reuses_running_browser_without_spawning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    mine = cdp.BrowserProcess(pid=7, user_data_dir=str(cfg.user_data_dir), port=cfg.port)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: mine)
    monkeypatch.setattr(browser, "version", lambda port: {"Browser": "Chrome/159"})
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    monkeypatch.setattr(browser, "_daily_chrome_running", lambda: False)
    monkeypatch.setattr(browser.subprocess, "Popen", lambda *a, **k: pytest.fail("不应再启动一个 Chrome"))
    result = browser.launch(cfg)
    assert result["launched"] is False and result["pid"] == 7
    assert result["cdp_endpoint"] == "http://127.0.0.1:9899"


def test_launch_rejects_daily_chrome_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    daily = tmp_path / "Daily Chrome"
    cfg = Config(home=tmp_path, port=9899, user_data_dir=daily, chrome_app=str(tmp_path / "Chrome.app"))
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    monkeypatch.setattr(browser, "find_process_using_data_dir", lambda data_dir: None)
    monkeypatch.setattr(browser, "default_chrome_user_data_dir", lambda: daily)
    with pytest.raises(RuntimeError, match="Chrome 136\\+"):
        browser.launch(cfg)


def test_launch_warns_when_daily_chrome_is_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    executable = tmp_path / "Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
    started = cdp.BrowserProcess(pid=4242, user_data_dir=str(cfg.user_data_dir), port=cfg.port)
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: started)
    monkeypatch.setattr(browser, "version", lambda port: {"Browser": "Chrome/159"})
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    monkeypatch.setattr(browser, "find_process_using_data_dir", lambda data_dir: None)
    monkeypatch.setattr(browser, "default_chrome_user_data_dir", lambda: None)
    monkeypatch.setattr(browser, "_daily_chrome_running", lambda: True)
    monkeypatch.setattr(browser, "chrome_executable", lambda app: executable)
    monkeypatch.setattr(browser.subprocess, "Popen", lambda *a, **k: _Child())
    monkeypatch.setattr(browser, "_wait_ready", lambda port, timeout, pid: True)
    result = browser.launch(cfg)
    assert "日常 Chrome" in result["warning"]


def test_status_reports_a_foreign_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "version", lambda port: {"Browser": "Chrome/159"})
    monkeypatch.setattr(browser, "port_open", lambda port: True)
    status = browser.status(_cfg(tmp_path))
    assert status["ready"] is False
    assert status["foreign_browser"] is True
    assert status["cdp_endpoint"] is None


def test_status_shape_when_nothing_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "find_browser_process", lambda port, data_dir=None: None)
    monkeypatch.setattr(browser, "version", lambda port: None)
    monkeypatch.setattr(browser, "port_open", lambda port: False)
    status = browser.status(_cfg(tmp_path))
    assert status["running"] is False and status["ready"] is False and status["pid"] is None
    assert status["cdp_endpoint"] is None and status["port_in_use"] is False
