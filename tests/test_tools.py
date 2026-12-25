"""控制通道、技能安装、复现工具箱、录制客户端、命令行。"""
import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from jweaver import cli, recorder, replay, skills
from jweaver.config import Config
from jweaver.control import ControlError, send_command, serve
from jweaver.session import RecordingSession, new_session_dir


@pytest.fixture
def short_dir():
    """短路径临时目录：系统限制 socket 路径长度（macOS 104 字节），pytest 的 tmp_path 太长。"""
    base = Path(tempfile.mkdtemp(prefix="jw-"))
    yield base
    shutil.rmtree(base, ignore_errors=True)


# ---------------------------------------------------------------- 控制通道
def test_control_roundtrip_and_error_replies(short_dir: Path) -> None:
    path = short_dir / "run" / "record.sock"

    async def handler(command: dict) -> dict:
        if command["cmd"] == "explode":
            raise RuntimeError("boom")
        return {"ok": True, "echo": command["cmd"]}

    async def scenario() -> None:
        server = await serve(path, handler)
        try:
            assert path.stat().st_mode & 0o777 == 0o600  # 只有本机当前用户能连
            assert send_command(path, {"cmd": "ping"}) == {"ok": True, "echo": "ping"}
            with pytest.raises(ControlError, match="boom"):
                send_command(path, {"cmd": "explode"})
            with pytest.raises(ControlError):
                send_command(path, "not-a-dict")  # type: ignore[arg-type]
        finally:
            server.close()

    asyncio.run(scenario())


def test_control_reports_a_stopped_daemon(short_dir: Path) -> None:
    with pytest.raises(ControlError, match="没有在运行"):
        send_command(short_dir / "missing.sock", {"cmd": "ping"}, timeout=2)


def test_control_rejects_a_listener_that_never_answers(short_dir: Path) -> None:
    """socket 文件在、但没人应答（进程卡死）：客户端按超时返回，而不是永远挂住。"""
    path = short_dir / "stuck.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    try:
        with pytest.raises(ControlError, match="没有响应"):
            send_command(path, {"cmd": "ping"}, timeout=0.5)
    finally:
        server.close()


# ---------------------------------------------------------------- 技能安装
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
    assert (tmp_path / ".claude" / "skills" / "jweaver" / "SKILL.md").stat().st_mtime_ns == stamp  # 内容没变就不重写


def test_skills_install_honours_codex_home_and_custom_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    assert skills.agent_target_root("codex", tmp_path) == tmp_path / "codex-home" / "skills"
    result = skills.install_skills(home=tmp_path, target=tmp_path / "elsewhere")
    assert (tmp_path / "elsewhere" / "jweaver-record" / "SKILL.md").is_file()
    assert list(result["targets"]) == ["custom"]
    with pytest.raises(ValueError, match="未知 agent"):
        skills.install_skills(home=tmp_path, agents="claude,vim")


# ---------------------------------------------------------------- 复现工具箱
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
    assert len(set(seconds)) > 1  # 每次都不一样：随机
    assert tool.human_wait(page, 1, 1) == 1 and page.waits[-1] == 1000


def test_checkpoint_numbers_and_names_files(tmp_path: Path) -> None:
    tool = replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run", auto_confirm=True)
    first = tool.checkpoint(FakePage(), "打开/订单页")
    second = tool.checkpoint(FakePage(), "提交成功")
    assert Path(first).name == "01_打开_订单页.png" and Path(second).name == "02_提交成功.png"
    assert [c["label"] for c in tool.checkpoints] == ["打开/订单页", "提交成功"]
    assert tool.checkpoints[0]["url"] == "https://shop.test/order"


def test_confirm_is_a_real_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("JWEAVER_AUTO_CONFIRM", raising=False)
    with pytest.raises(replay.ConfirmAborted):  # 默认不代答
        replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run").confirm("继续")
    monkeypatch.setenv("JWEAVER_AUTO_CONFIRM", "1")
    replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run").confirm("继续")

    monkeypatch.delenv("JWEAVER_AUTO_CONFIRM")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(replay.ConfirmAborted, match="JWEAVER_AUTO_CONFIRM"):
        replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run").confirm("即将提交")

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(replay.ConfirmAborted, match="已在确认点停下"):
        replay.Replay(Config(home=tmp_path), run_dir=tmp_path / "run").confirm("即将提交")


def test_run_exports_cli_config_to_the_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWEAVER_PORT", raising=False)
    import contextlib
    import io as _io

    buffer = _io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cli.main(["--home", str(tmp_path), "--port", "9876", "run", "-c",
                         "import os; from jweaver.config import load_config; print(load_config().port, os.environ['JWEAVER_PORT'])"])
    assert code == 0 and buffer.getvalue().strip() == "9876 9876"
    assert os.environ["JWEAVER_HOME"] == str(tmp_path.resolve())


def test_run_executes_a_script_file_with_its_own_arguments(tmp_path: Path) -> None:
    import contextlib
    import io as _io

    script = tmp_path / "demo.py"
    script.write_text("import sys\nfrom jweaver import __version__\nprint('ARGS', sys.argv[1:])\n", encoding="utf-8")
    buffer = _io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cli.main(["--home", str(tmp_path), "run", str(script), "--mode", "fast"])
    assert code == 0 and buffer.getvalue().strip() == "ARGS ['--mode', 'fast']"
    with pytest.raises(ValueError, match="找不到脚本"):
        cli._run(SimpleNamespace(code=None, target=str(tmp_path / "nope.py"), args=[]), Config(home=tmp_path))


# ---------------------------------------------------------------- 录制客户端
def test_stale_state_is_cleaned_up_when_daemon_is_gone(tmp_path: Path) -> None:
    cfg = Config(home=tmp_path, port=9899)
    cfg.run_dir.mkdir(parents=True)
    cfg.state_path.write_text(json.dumps({"pid": 999999, "socket": str(cfg.socket_path)}), encoding="utf-8")
    cfg.socket_path.touch()
    assert recorder.active(cfg) is None
    assert not cfg.state_path.exists() and not cfg.socket_path.exists()
    with pytest.raises(recorder.RecordError, match="当前没有在录制"):
        recorder.checkpoint(cfg, "x")


def test_start_requires_a_running_browser(tmp_path: Path) -> None:
    with pytest.raises(recorder.RecordError, match="jweaver launch"):
        recorder.start(Config(home=tmp_path, port=9899), name="x")


def test_sessions_listing_and_report_regeneration(tmp_path: Path) -> None:
    cfg = Config(home=tmp_path, port=9821)
    older = RecordingSession(new_session_dir(cfg.recordings_dir, "早的"), port=9821)
    older.emit("session_start", port=9821, t=1_000)
    older.emit("click", page="p1", el={"tag": "a", "role": "link", "text": "首页"}, t=2_000)
    older.emit("checkpoint", label="首页", page="p1", screenshot="screenshots/a.png", t=2_500)
    older.close()
    newer = RecordingSession(new_session_dir(cfg.recordings_dir, "晚的"), port=9821)
    newer.emit("session_start", port=9821, t=5_000)
    newer.close()
    os.utime(cfg.recordings_dir / older.session_id / "events.jsonl", (1, 1))
    os.utime(cfg.recordings_dir / newer.session_id / "events.jsonl", (9, 9))

    listed = recorder.sessions(cfg)
    assert [s["session_id"] for s in listed] == [newer.session_id, older.session_id]
    assert listed[1]["events"] == 3 and listed[1]["finished"] is False  # 只有 events.jsonl，还没生成清单
    assert recorder.sessions(cfg, limit=1) == listed[:1]

    regenerated = recorder.regenerate(cfg.recordings_dir / older.session_id)
    assert regenerated["event_count"] == 3 and len(regenerated["checkpoints"]) == 1
    assert recorder.sessions(cfg)[1]["finished"] is True
    assert recorder.status(cfg)["recent"][0]["session_id"] == newer.session_id
    with pytest.raises(recorder.RecordError, match="不是一个录制会话目录"):
        recorder.regenerate(tmp_path)


def test_stop_surfaces_daemon_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(home=tmp_path, port=9821)
    cfg.run_dir.mkdir(parents=True)
    cfg.state_path.write_text(json.dumps({"socket": str(cfg.socket_path)}), encoding="utf-8")
    monkeypatch.setattr(recorder, "active", lambda cfg: {"state": {"socket": str(cfg.socket_path)}, "stats": {}})
    monkeypatch.setattr(recorder, "send_command", lambda *a, **k: (_ for _ in ()).throw(ControlError("守护进程 90 秒内没有响应")))
    with pytest.raises(recorder.RecordError, match="没有响应"):
        recorder.stop(cfg)


def test_cli_reports_errors_as_exit_code_1(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["--home", str(tmp_path), "--port", "9898", "record", "checkpoint", "x"]) == 1
    assert "当前没有在录制" in capsys.readouterr().err
    assert cli.main(["--home", str(tmp_path), "--port", "70000", "status"]) == 1
    with pytest.raises(SystemExit) as info:
        cli.main(["--version"])
    assert info.value.code == 0
