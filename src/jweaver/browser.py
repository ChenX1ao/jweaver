from __future__ import annotations

import os
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .cdp import (
    BrowserProcess,
    chrome_processes,
    find_browser_process,
    find_process_using_data_dir,
    port_open,
    version,
)
from .config import Config
from .platform import (
    PlatformError,
    chrome_executable,
    default_chrome_user_data_dir,
    launch_command,
)

LAUNCH_TIMEOUT = 20.0


def is_ready(cfg: Config) -> bool:
    return (
        find_browser_process(cfg.port, cfg.user_data_dir) is not None
        and version(cfg.port) is not None
    )


def status(cfg: Config) -> dict:
    process = find_browser_process(cfg.port, cfg.user_data_dir)
    ver = version(cfg.port)
    ready = process is not None and ver is not None
    return {
        "running": process is not None,
        "ready": ready,
        "port": cfg.port,
        "pid": process.pid if process else None,
        "browser": ver.get("Browser") if ready else None,
        "user_data_dir": str(cfg.user_data_dir),
        "cdp_endpoint": cfg.cdp_url if ready else None,
        "foreign_browser": process is None and ver is not None,
        "port_in_use": port_open(cfg.port) if process is None else False,
    }


def _open_url(port: int, url: str) -> None:
    target = urllib.parse.quote(url, safe=":/?&=#%+;,@!$()*[]~'")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/json/new?{target}", method="PUT"
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        response.read()


def _daily_chrome_running() -> bool:
    default_dir = default_chrome_user_data_dir()
    if default_dir is None:
        return False
    return any(
        process.port is None
        and process.user_data_dir
        and Path(process.user_data_dir).expanduser().resolve() == default_dir
        for process in chrome_processes()
    )


def _daily_hint() -> str:
    return (
        "检测到日常 Chrome 正在运行。jweaver 使用独立登录态目录，二者互不影响；"
        "如果新窗口没出现，请确认 user_data_dir 没有指向日常 Chrome 的数据目录。"
    )


def _wait_ready(port: int, timeout: float, pid: int) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if version(port) is not None:
            return True
        try:
            os.kill(pid, 0)  # signal 0 只探测进程是否存在，不发送信号
        except OSError:
            return False
        time.sleep(0.05)
    return version(port) is not None


def launch(cfg: Config, url: str | None = None) -> dict:
    process = find_browser_process(cfg.port, cfg.user_data_dir)
    if process is not None:
        if version(cfg.port) is None and not _wait_ready(cfg.port, LAUNCH_TIMEOUT, process.pid):
            raise RuntimeError(
                f"端口 {cfg.port} 上有 jweaver 浏览器（pid={process.pid}），"
                f"但 {LAUNCH_TIMEOUT:.0f} 秒内调试接口没有就绪。"
            )
        if url:
            _open_url(cfg.port, url)
        result = {**status(cfg), "launched": False}
        if _daily_chrome_running():
            result["warning"] = _daily_hint()
        return result

    if port_open(cfg.port):
        other = find_browser_process(cfg.port)
        if other is not None:
            raise RuntimeError(
                f"端口 {cfg.port} 上已有一台别的浏览器在运行（登录态目录："
                f"{other.user_data_dir or '默认目录'}）。请先关掉它，或给 jweaver 换一个端口。"
            )
        raise RuntimeError(f"端口 {cfg.port} 已被其他程序占用，请给 jweaver 换一个端口。")

    using_dir = find_process_using_data_dir(cfg.user_data_dir)
    if using_dir is not None:
        raise RuntimeError(
            f"登录态目录 {cfg.user_data_dir} 正被另一个 Chrome 实例使用"
            f"（pid={using_dir.pid}）。请先退出它，或换一个 user_data_dir。"
        )

    default_dir = default_chrome_user_data_dir()
    if default_dir is not None:
        try:
            target = Path(cfg.user_data_dir).expanduser().resolve()
            inside_default = target == default_dir or default_dir in target.parents
        except (OSError, RuntimeError):
            inside_default = False
        if inside_default:
            raise RuntimeError(
                f"user_data_dir 指向了日常 Chrome 的数据目录：{cfg.user_data_dir}。"
                "Chrome 136+ 禁止对默认数据目录开远程调试，macOS 下同一个 profile "
                "也不能同时开两个实例。请给 jweaver 换一个独立目录"
                "（默认 ~/.jweaver/chrome-profile）。"
            )

    daily = _daily_chrome_running()
    try:
        executable = chrome_executable(cfg.chrome_app)
        cfg.user_data_dir.mkdir(parents=True, exist_ok=True)
        command = launch_command(executable, cfg.user_data_dir, cfg.port, url)
        child = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except PlatformError as e:
        raise RuntimeError(f"{e}" + (f"\n提示：{_daily_hint()}" if daily else "")) from e
    except OSError as e:
        raise RuntimeError(
            f"启动 Chrome 失败：{e}" + (f"\n提示：{_daily_hint()}" if daily else "")
        ) from e

    deadline = time.monotonic() + 5.0
    started: BrowserProcess | None = None
    while time.monotonic() < deadline:
        started = find_browser_process(cfg.port, cfg.user_data_dir)
        if started is not None:
            break
        if child.poll() is not None:
            break
        time.sleep(0.1)
    if started is None or not _wait_ready(cfg.port, LAUNCH_TIMEOUT, started.pid):
        hint = f"\n提示：{_daily_hint()}" if daily else ""
        raise RuntimeError(
            f"Chrome 已启动，但 {LAUNCH_TIMEOUT:.0f} 秒内调试端口 {cfg.port} 仍未就绪。"
            "请确认 Chrome 版本 ≥ 136 的端口规则：调试端口必须搭配独立数据目录。"
            f"{hint}"
        )
    result = {**status(cfg), "launched": True}
    if daily:
        result["warning"] = _daily_hint()
    return result


__all__ = ["is_ready", "launch", "status"]
