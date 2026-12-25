"""配置解析：默认值 → 配置文件 → 环境变量 → 命令行参数。"""
from pathlib import Path

import pytest

from jweaver.config import (
    CONFIG_FILENAME,
    DEFAULT_PORT,
    Config,
    load_config,
    read_config_file,
    write_config_template,
)


def test_defaults_follow_home(tmp_path: Path) -> None:
    cfg = load_config(home=tmp_path)
    assert cfg.port == DEFAULT_PORT == 9821
    assert cfg.user_data_dir == (tmp_path / "chrome-profile").resolve()
    assert cfg.cdp_url == "http://127.0.0.1:9821"
    assert cfg.recordings_dir == tmp_path / "recordings"
    assert cfg.socket_path.name == "record.sock"
    assert cfg.to_dict()["config_file"] is None


def test_config_file_overrides_defaults(tmp_path: Path) -> None:
    (tmp_path / CONFIG_FILENAME).write_text(
        'port = 9000\nuser_data_dir = "~/jw-profile"\nchrome_app = "/Apps/Chrome.app"\n',
        encoding="utf-8",
    )
    cfg = load_config(home=tmp_path)
    assert cfg.port == 9000
    assert cfg.user_data_dir == Path.home() / "jw-profile"
    assert cfg.chrome_app == "/Apps/Chrome.app"
    assert cfg.config_file == tmp_path / CONFIG_FILENAME


def test_precedence_env_beats_file_and_args_beat_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / CONFIG_FILENAME).write_text("port = 9000\n", encoding="utf-8")
    monkeypatch.setenv("JWEAVER_PORT", "9001")
    assert load_config(home=tmp_path).port == 9001
    assert load_config(home=tmp_path, port=9002).port == 9002
    monkeypatch.delenv("JWEAVER_PORT")
    assert load_config(home=tmp_path).port == 9000


def test_env_home_is_used_when_home_not_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWEAVER_HOME", str(tmp_path))
    assert load_config().home == tmp_path.resolve()


@pytest.mark.parametrize("port", [0, 70000, "abc", True])
def test_invalid_port_is_rejected(tmp_path: Path, port) -> None:
    with pytest.raises(ValueError):
        load_config(home=tmp_path, port=port)


def test_invalid_toml_gives_friendly_error(tmp_path: Path) -> None:
    (tmp_path / CONFIG_FILENAME).write_text("port = [", encoding="utf-8")
    with pytest.raises(ValueError, match="TOML"):
        load_config(home=tmp_path)


def test_unknown_keys_in_config_file_are_ignored(tmp_path: Path) -> None:
    (tmp_path / CONFIG_FILENAME).write_text("port = 9100\nsurprise = 1\n", encoding="utf-8")
    assert read_config_file(tmp_path / CONFIG_FILENAME) == {"port": 9100}


def test_template_is_written_once_and_is_valid(tmp_path: Path) -> None:
    path = write_config_template(tmp_path)
    assert path.is_file()
    template = path.read_text(encoding="utf-8")
    path.write_text(template + "\nport = 9200\n", encoding="utf-8")
    assert write_config_template(tmp_path) == path
    assert load_config(home=tmp_path).port == 9200  # 模板里的注释行不生效，显式写的才生效


def test_config_paths_are_always_absolute_and_expanded() -> None:
    cfg = Config(home="~/.jweaver-x", user_data_dir="~/jw-data")
    assert cfg.home.is_absolute() and cfg.user_data_dir.is_absolute()


def test_socket_path_falls_back_to_a_short_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """系统限制 socket 路径长度（macOS 104 字节）：数据根太长时自动换到临时目录下的短路径。"""
    import tempfile

    import jweaver.config as config_module

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "T"))
    monkeypatch.setattr(config_module, "_SOCKET_PATH_LIMIT", 40)
    short = Config(home=tmp_path / "h", port=9821)
    assert short.socket_path == short.run_dir / "record.sock"
    deep = Config(home=tmp_path / "h" / ("很长的目录名" * 8), port=9821)
    assert deep.socket_path == Path(str(tmp_path / "T")) / f"jweaver-{os.getuid()}" / "record.sock"
    assert deep.state_path == deep.run_dir / "record.json"  # 状态文件不受影响，仍跟着数据根
