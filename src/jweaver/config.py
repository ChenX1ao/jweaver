from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .platform import CHROME_APP

DEFAULT_PORT = 9821
CONFIG_FILENAME = "config.toml"


def default_home() -> Path:
    env = os.environ.get("JWEAVER_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".jweaver").resolve()


def _expand(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


@dataclass(frozen=True)
class Config:
    home: Path
    port: int = DEFAULT_PORT
    user_data_dir: Path = Path("~/.jweaver/chrome-profile")
    chrome_app: str = CHROME_APP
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
        return self.run_dir / "record.sock"

    @property
    def state_path(self) -> Path:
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
            "recordings_dir": str(self.recordings_dir),
            "replays_dir": str(self.replays_dir),
            "config_file": str(self.config_file) if self.config_file else None,
        }


def read_config_file(path: Path | str) -> dict:
    file = _expand(path)
    if not file.is_file():
        return {}
    try:
        with open(file, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{file} 不是合法 TOML：{e}") from e
    return {key: data[key] for key in ("port", "user_data_dir", "chrome_app") if key in data}


def load_config(
    *,
    home: str | Path | None = None,
    port: int | None = None,
    user_data_dir: str | Path | None = None,
    chrome_app: str | None = None,
    config_file: str | Path | None = None,
) -> Config:
    home_path = _expand(home) if home else default_home()
    file = _expand(config_file) if config_file else home_path / CONFIG_FILENAME
    from_file = read_config_file(file)
    if not file.is_file():
        file = None

    def pick(arg, env_key: str, file_key: str, fallback):
        if arg is not None:
            return arg
        env = os.environ.get(env_key)
        if env:
            return env
        return from_file.get(file_key, fallback)

    raw_port = pick(port, "JWEAVER_PORT", "port", DEFAULT_PORT)
    if isinstance(raw_port, bool):
        raise ValueError("port 必须是整数")
    try:
        port_value = int(raw_port)
    except (TypeError, ValueError):
        raise ValueError(f"port {raw_port!r} 必须是整数") from None

    return Config(
        home=home_path,
        port=port_value,
        user_data_dir=pick(
            user_data_dir, "JWEAVER_USER_DATA_DIR", "user_data_dir", home_path / "chrome-profile"
        ),
        chrome_app=str(pick(chrome_app, "JWEAVER_CHROME_APP", "chrome_app", CHROME_APP)),
        config_file=file,
    )


__all__ = [
    "CONFIG_FILENAME",
    "CHROME_APP",
    "Config",
    "DEFAULT_PORT",
    "default_home",
    "load_config",
    "read_config_file",
]
