import asyncio
import json
import shutil
import socket
import sys
import tempfile
import tomllib
from pathlib import Path

import pytest

from jweaver import browser, cli, recorder, replay, skills
from jweaver.config import Config
from jweaver.control import ControlError, send_command, serve
from jweaver.session import RecordingSession, new_session_dir


@pytest.fixture
def short_dir():
    base = Path(tempfile.mkdtemp(prefix="jw-"))
    yield base
    shutil.rmtree(base, ignore_errors=True)


def test_control_roundtrip_and_error_replies(short_dir: Path) -> None:
    path = short_dir / "run" / "record.sock"

    async def handler(command: dict) -> dict:
        if command["cmd"] == "explode":
            raise RuntimeError("boom")
        return {"ok": True, "echo": command["cmd"]}

    async def scenario() -> None:
        server = await serve(path, handler)
        try:
            assert path.stat().st_mode & 0o777 == 0o600
            assert await asyncio.to_thread(send_command, path, {"cmd": "ping"}) == {"ok": True, "echo": "ping"}
            with pytest.raises(ControlError, match="boom"):
                await asyncio.to_thread(send_command, path, {"cmd": "explode"})
            with pytest.raises(ControlError):
                await asyncio.to_thread(send_command, path, "not-a-dict")
        finally:
            server.close()

    asyncio.run(scenario())


def test_control_reports_a_stopped_daemon(short_dir: Path) -> None:
    with pytest.raises(ControlError, match="没有在运行"):
        send_command(short_dir / "missing.sock", {"cmd": "ping"}, timeout=2)


def test_control_rejects_a_listener_that_never_answers(short_dir: Path) -> None:
    path = short_dir / "stuck.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    try:
        with pytest.raises(ControlError, match="没有响应"):
            send_command(path, {"cmd": "ping"}, timeout=0.5)
    finally:
        server.close()


def test_skills_install_is_idempotent_and_targets_each_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEX_HOME", raising=False)
    result = skills.install_skills(home=tmp_path, agents="all")
    assert set(result["targets"]) == {"claude", "codex", "agents"}
    assert result["skills"] == ["jweaver", "jweaver-record"]
    for agent in ("claude", "codex", "agents"):
        text = (tmp_path / f".{agent}" / "skills" / "jweaver" / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith("---\nname: jweaver\n")
    stamp = (tmp_path / ".claude" / "skills" / "jweaver" / "SKILL.md").stat().st_mtime_ns
    skills.install_skills(home=tmp_path, agents="claude")
    assert (tmp_path / ".claude" / "skills" / "jweaver" / "SKILL.md").stat().st_mtime_ns == stamp


def test_skills_install_honours_codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    assert skills.agent_target_root("codex", tmp_path) == tmp_path / "codex-home" / "skills"
    with pytest.raises(ValueError, match="未知 agent"):
        skills.install_skills(home=tmp_path, agents="claude,vim")


class FakePage:
    def __init__(self) -> None:
        self.waits: list[float] = []
        self.url = "https://shop.test/order"

    def wait_for_timeout(self, ms: float) -> None:
        self.waits.append(ms)

    def screenshot(self, path: str, full_page: bool = False) -> None:
        Path(path).write_bytes(b"\x89PNG")


def test_human_wait_stays_in_range(tmp_path: Path) -> None:
    page = FakePage()
    tool = replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run", auto_confirm=True, wait=(0.2, 0.4))
    seconds = [tool.human_wait(page) for _ in range(50)]
    assert all(0.2 <= s <= 0.4 for s in seconds)
    assert len(set(seconds)) > 1
    assert tool.human_wait(page, 1, 1) == 1 and page.waits[-1] == 1000


def test_checkpoint_numbers_and_names_files(tmp_path: Path) -> None:
    tool = replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run", auto_confirm=True)
    first = tool.checkpoint(FakePage(), "打开…")
    second = tool.checkpoint(FakePage(), "完成")
    assert Path(first).name.startswith("01_打开") and Path(second).name.startswith("02_完成")
    assert len(tool.checkpoints) == 2


def test_confirm_gate_blocks_unattended_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(replay.ConfirmAborted, match="JWEAVER_AUTO_CONFIRM"):
        tool.confirm("即将提交")
    tool_auto = replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run", auto_confirm=True)
    tool_auto.confirm("即将提交")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(replay.ConfirmAborted, match="已在确认点停下"):
        replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run").confirm("即将提交")


def test_stale_state_is_cleaned_up_when_daemon_is_gone(tmp_path: Path) -> None:
    cfg = Config(home=tmp_path, port=9899)
    cfg.run_dir.mkdir(parents=True)
    cfg.state_path.write_text(json.dumps({"pid": 999999, "socket": str(cfg.socket_path)}), encoding="utf-8")
    cfg.socket_path.touch()
    assert recorder.active(cfg) is None
    assert not cfg.state_path.exists() and not cfg.socket_path.exists()
    with pytest.raises(recorder.RecordError, match="当前没有在录制"):
        recorder.checkpoint(cfg, "x")


def test_start_requires_a_running_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder, "is_ready", lambda cfg: False)
    with pytest.raises(recorder.RecordError, match="jw launch"):
        recorder.start(Config(home=tmp_path, port=9899), name="x")


def test_start_delegates_to_the_running_resident(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(home=tmp_path, port=9899)
    current = {"state": {"pid": 7, "socket": str(cfg.socket_path)}, "stats": {"recording": False}}
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(recorder, "is_ready", lambda cfg: True)
    monkeypatch.setattr(recorder, "resident_active", lambda cfg: current)
    monkeypatch.setattr(recorder.subprocess, "Popen", lambda *a, **k: pytest.fail("不应再起一个进程"))
    monkeypatch.setattr(
        recorder,
        "send_command",
        lambda path, command, timeout=30: sent.append((path, command)) or {"recording": True},
    )
    result = recorder.start(cfg, name="demo")
    assert sent == [(str(cfg.socket_path), {"cmd": "start", "name": "demo"})]
    assert result["started"] is True


def test_ensure_resident_reuses_the_running_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(home=tmp_path, port=9899)
    monkeypatch.setattr(
        recorder,
        "resident_active",
        lambda cfg: {"state": {"pid": 7}, "stats": {"recording": False, "resident": True}},
    )
    monkeypatch.setattr(recorder.subprocess, "Popen", lambda *a, **k: pytest.fail("不应再起一个进程"))
    assert recorder.ensure_resident(cfg)["state"]["pid"] == 7


def test_status_reports_resident_presence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(home=tmp_path, port=9899)
    monkeypatch.setattr(recorder, "is_ready", lambda cfg: True)
    monkeypatch.setattr(
        recorder,
        "resident_active",
        lambda cfg: {"state": {"pid": 7}, "stats": {"recording": False, "resident": True}},
    )
    assert recorder.status(cfg)["resident"] is True
    monkeypatch.setattr(recorder, "resident_active", lambda cfg: None)
    assert recorder.status(cfg)["resident"] is False


def test_launch_reuses_browser_and_starts_resident(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(browser, "launch", lambda cfg, url=None: {"ready": True, "launched": False})
    monkeypatch.setattr(
        recorder,
        "ensure_resident",
        lambda cfg: {"state": {"pid": 4242}, "stats": {"resident": True}},
    )
    assert cli.main(["--home", str(tmp_path), "--port", "9899", "launch"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["resident"] is True and payload["resident_pid"] == 4242


def test_top_level_status_reports_resident(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(browser, "status", lambda cfg: {"ready": True})
    monkeypatch.setattr(
        recorder,
        "resident_active",
        lambda cfg: {"state": {"pid": 4242}, "stats": {"resident": True}},
    )
    assert cli.main(["--home", str(tmp_path), "--port", "9899", "status"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["resident"] is True and payload["resident_pid"] == 4242


def test_stop_surfaces_daemon_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(home=tmp_path, port=9821)
    cfg.run_dir.mkdir(parents=True)
    cfg.state_path.write_text(json.dumps({"socket": str(cfg.socket_path)}), encoding="utf-8")
    monkeypatch.setattr(recorder, "active", lambda cfg: {"state": {"socket": str(cfg.socket_path)}, "stats": {}})
    monkeypatch.setattr(recorder, "send_command", lambda *a, **k: (_ for _ in ()).throw(ControlError("守护进程 90 秒内没有响应")))
    with pytest.raises(recorder.RecordError, match="没有响应"):
        recorder.stop(cfg)


def test_cli_config_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["--home", str(tmp_path), "--port", "9876", "config"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["port"] == 9876
    assert cli.main(["--home", str(tmp_path), "--port", "9898", "record", "checkpoint", "x"]) == 1
    assert "当前没有在录制" in capsys.readouterr().err
    assert cli.main(["--home", str(tmp_path), "--port", "70000", "status"]) == 1
    with pytest.raises(SystemExit) as info:
        cli.main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.startswith("jw ")
    with pytest.raises(SystemExit) as info:
        cli.main(["--help"])
    assert info.value.code == 0
    assert "usage: jw " in capsys.readouterr().out


def test_cli_entry_point_is_jw() -> None:
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert data["project"]["scripts"] == {"jw": "jweaver.cli:main"}
