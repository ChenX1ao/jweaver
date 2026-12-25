"""配置：调试端口、登录态目录、Chrome 路径。

优先级（后者覆盖前者）：默认值 → 配置文件 → 环境变量 → 命令行参数。
数据根默认 ~/.jweaver，可用环境变量 JWEAVER_HOME 或 --home 覆盖。
"""
from __future__ import annotations

import os
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PORT = 9821
# 系统对 socket 路径长度有硬限制（macOS 104 字节、Linux 108 字节），留点余量
_SOCKET_PATH_LIMIT = 100
DEFAULT_CHROME_APP = "/Applications/Google Chrome.app"
CONFIG_FILENAME = "config.toml"

CONFIG_TEMPLATE = """\
# jweaver 配置。改完保存即可，所有命令都会读取。
# 不存在这个文件时全部使用默认值，所以它是可选的。

# Chrome 调试端口（只监听本机 127.0.0.1）
# port = 9821

# AI 浏览器的登录态目录，与日常 Chrome 互相独立
# user_data_dir = "~/.jweaver/chrome-profile"

# Chrome 应用路径
# chrome_app = "/Applications/Google Chrome.app"
"""


def default_home() -> Path:
    """数据根：环境变量 JWEAVER_HOME 优先，否则 ~/.jweaver。"""
    env = os.environ.get("JWEAVER_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".jweaver").resolve()


def _expand(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


@dataclass(frozen=True)
class Config:
    """一份生效的配置；所有路径都是绝对路径。"""

    home: Path
    port: int = DEFAULT_PORT
    user_data_dir: Path = Path("~/.jweaver/chrome-profile")
    chrome_app: str = DEFAULT_CHROME_APP
    config_file: Path | None = None

    def __post_init__(self) -> None:
        if isinstance(self.port, bool) or not isinstance(self.port, int):
            raise ValueError("port 必须是整数")
        if not 1 <= self.port <= 65535:
            raise ValueError(f"port {self.port!r} 超出 1~65535")
        object.__setattr__(self, "home", _expand(self.home))
        object.__setattr__(self, "user_data_dir", _expand(self.user_data_dir))

    @property
    def cdp_url(self) -> str:
        """Playwright 接管这台浏览器用的地址。"""
        return f"http://127.0.0.1:{self.port}"

    @property
    def recordings_dir(self) -> Path:
        return self.home / "recordings"

    @property
    def replays_dir(self) -> Path:
        return self.home / "replays"

    @property
    def run_dir(self) -> Path:
        return self.home / "run"

    @property
    def socket_path(self) -> Path:
        """录制守护进程的控制通道（本机专用，不走网络）。

        数据根路径太长时会超过系统的 socket 路径长度限制，这时改用临时目录下的短路径。
        """
        path = self.run_dir / "record.sock"
        if len(os.fsencode(path)) > _SOCKET_PATH_LIMIT:
            return Path(tempfile.gettempdir()) / f"jweaver-{os.getuid()}" / "record.sock"
        return path

    @property
    def state_path(self) -> Path:
        """当前录制会话的状态文件。"""
        return self.run_dir / "record.json"

    @property
    def log_dir(self) -> Path:
        return self.home / "logs"

    def to_dict(self) -> dict:
        return {
            "home": str(self.home),
            "port": self.port,
            "cdp_url": self.cdp_url,
            "user_data_dir": str(self.user_data_dir),
            "chrome_app": self.chrome_app,
            "config_file": str(self.config_file) if self.config_file else None,
        }


def read_config_file(path: Path | str) -> dict:
    """读取配置文件；文件不存在返回空字典。"""
    file = _expand(path)
    if not file.is_file():
        return {}
    try:
        with open(file, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{file} 不是合法 TOML：{e}") from e
    allowed = {}
    for key in ("port", "user_data_dir", "chrome_app"):
        if key in data:
            allowed[key] = data[key]
    return allowed


def load_config(
    *,
    home: str | Path | None = None,
    port: int | None = None,
    user_data_dir: str | Path | None = None,
    chrome_app: str | None = None,
    config_file: str | Path | None = None,
) -> Config:
    """按「默认值 → 配置文件 → 环境变量 → 参数」合并出一份配置。"""
    home_path = _expand(home) if home else default_home()
    file = _expand(config_file) if config_file else home_path / CONFIG_FILENAME
    from_file = read_config_file(file)
    if not file.is_file():
        file = None  # type: ignore[assignment]

    def pick(arg, env_key: str, file_key: str, fallback):
        if arg is not None:
            return arg
        env = os.environ.get(env_key)
        if env:
            return env
        return from_file.get(file_key, fallback)

    raw_port = pick(port, "JWEAVER_PORT", "port", DEFAULT_PORT)
    if isinstance(raw_port, bool):  # True 被 int() 会悄悄变成 1
        raise ValueError("port 必须是整数")
    try:
        port_value = int(raw_port)
    except (TypeError, ValueError):
        raise ValueError(f"port {raw_port!r} 必须是整数") from None

    return Config(
        home=home_path,
        port=port_value,
        user_data_dir=pick(  # type: ignore[arg-type]
            user_data_dir, "JWEAVER_USER_DATA_DIR", "user_data_dir", home_path / "chrome-profile"
        ),
        chrome_app=str(pick(chrome_app, "JWEAVER_CHROME_APP", "chrome_app", DEFAULT_CHROME_APP)),
        config_file=file,
    )


def write_config_template(home: str | Path) -> Path:
    """写入带注释的配置模板（已存在时原样返回）。"""
    file = _expand(home) / CONFIG_FILENAME
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    return file


__all__ = [
    "CONFIG_FILENAME",
    "CONFIG_TEMPLATE",
    "DEFAULT_CHROME_APP",
    "DEFAULT_PORT",
    "Config",
    "default_home",
    "load_config",
    "read_config_file",
    "write_config_template",
]
