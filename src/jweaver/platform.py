from __future__ import annotations

import os
import platform as _platform
from pathlib import Path

CHROME_APP = "/Applications/Google Chrome.app"
_CHROME_EXECUTABLE = "Contents/MacOS/Google Chrome"


class PlatformError(RuntimeError):
    pass


def is_macos() -> bool:
    return _platform.system() == "Darwin"


def chrome_executable(chrome_app: str | Path | None = None) -> Path:
    if not is_macos():
        raise PlatformError("jweaver 目前只支持 macOS；Windows 支持在 Roadmap 里。")
    candidate = Path(CHROME_APP) if chrome_app is None else Path(chrome_app).expanduser()
    executable = candidate / _CHROME_EXECUTABLE if candidate.suffix == ".app" else candidate
    if not executable.is_file():
        raise PlatformError(
            f"未找到 Chrome：{candidate}。请先安装 Google Chrome，"
            "或在配置里把 chrome_app 指向实际路径。"
        )
    if not os.access(executable, os.X_OK):
        raise PlatformError(f"Chrome 不可执行：{executable}")
    return executable


def launch_command(executable: Path, user_data_dir: Path, port: int, url: str | None = None) -> list[str]:
    args = [
        str(executable),
        f"--user-data-dir={user_data_dir}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if url:
        args.append(url)
    return args


def default_chrome_user_data_dir() -> Path | None:
    if not is_macos():
        return None
    return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"


__all__ = [
    "CHROME_APP",
    "PlatformError",
    "chrome_executable",
    "default_chrome_user_data_dir",
    "is_macos",
    "launch_command",
]
