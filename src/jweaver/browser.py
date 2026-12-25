"""启动器：让本机已装的 Chrome 带着「独立登录态 + 调试端口」跑起来。

只做一件事——用两个参数启动 Chrome，随后完全交还给用户日常使用：
  --user-data-dir=<登录态目录>      Chrome 136 起，调试端口必须搭配独立数据目录
  --remote-debugging-port=<端口>    AI 接管入口（只监听本机 127.0.0.1）
不复制、不修改、不签名 Chrome 本体，Chrome 升级由它自己完成。
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .cdp import find_browser_process, list_pages, port_open, version
from .config import Config

START_FLAGS = ("--no-first-run", "--no-default-browser-check")
LAUNCH_TIMEOUT = 20.0


def status(cfg: Config) -> dict:
    """只读探测：是否在运行、是否就绪、版本、标签页。"""
    proc = find_browser_process(cfg.port, cfg.user_data_dir)
    ver = version(cfg.port)
    return {
        "running": proc is not None,
        "ready": ver is not None,
        "port": cfg.port,
        "pid": proc.pid if proc else None,
        "browser": ver.get("Browser") if ver else None,
        "user_data_dir": str(cfg.user_data_dir),
        "pages": list_pages(cfg.port) if ver else [],
        "port_in_use": port_open(cfg.port) if proc is None else False,
    }


def open_url(cfg: Config, url: str) -> None:
    """在已运行的浏览器里新开一个标签页。"""
    target = urllib.parse.quote(url, safe=":/?&=#%+;,@!$()*[]~'")
    req = urllib.request.Request(
        f"http://127.0.0.1:{cfg.port}/json/new?{target}", method="PUT"
    )
    with urllib.request.urlopen(req, timeout=5) as response:
        response.read()


FOCUS_TIMEOUT = 5.0

_SYSTEM_EVENTS_FOCUS = (
    'tell application "System Events" to set frontmost of '
    "(first application process whose unix id is __PID__) to true"
)
_APPKIT_FOCUS = (
    'ObjC.import("AppKit"); '
    "var a = $.NSRunningApplication.runningApplicationWithProcessIdentifier(__PID__); "
    "if (a.isNil()) { 'no such process' } else { "
    "String(a.activateWithOptions($.NSApplicationActivateIgnoringOtherApps | $.NSApplicationActivateAllWindows)) }"
)


def _capture(args: list[str], timeout: float) -> str:
    """跑一个系统小工具并返回输出；超时或失败返回空串（绝不卡住调用方）。"""
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _app_number(args: list[str]) -> str:
    """取某个应用的编号。`lsappinfo front` 输出 ASN:0x0-0x3003:，
    `lsappinfo find` 输出 ASN:0x0-0x3003-"名字":，这里统一成不带名字的形式
    （ASN:0x0-0x3003）。"""
    return _capture(args, 3).split('"')[0].rstrip(":-")


def screen_locked() -> bool:
    """屏幕是否处于锁定状态。锁屏时任何应用都切不到前台（实测：System Events 还会卡住）。"""
    front = _app_number(["lsappinfo", "front"])
    lock = _app_number(["lsappinfo", "find", "bundleid=com.apple.loginwindow"])
    return bool(front and lock and front == lock)


def _is_frontmost(pid: int) -> bool:
    front = _app_number(["lsappinfo", "front"])
    mine = _app_number(["lsappinfo", "find", f"pid={pid}"])
    return bool(front and mine and front == mine)


def focus(cfg: Config) -> dict:
    """把 jweaver 浏览器的窗口拉到最前面。

    按进程号定位，日常 Chrome 不受影响。先看屏幕是否锁着；再用两种方式各试一次，
    每次都有超时——人在不在电脑前，这个命令都不会卡住。
    """
    proc = find_browser_process(cfg.port, cfg.user_data_dir)
    if proc is None:
        return {"focused": False, "reason": "jweaver 浏览器未在运行"}
    out = {"pid": proc.pid}
    if _is_frontmost(proc.pid):
        return {**out, "focused": True, "method": "already"}
    if screen_locked():
        return {
            **out,
            "focused": False,
            "screen_locked": True,
            "reason": "屏幕处于锁定状态：解锁后用 `jweaver focus` 可把窗口切到前台",
        }
    attempts = (
        ("system-events", ["osascript", "-e", _SYSTEM_EVENTS_FOCUS.replace("__PID__", str(proc.pid))]),
        ("appkit", ["osascript", "-l", "JavaScript", "-e", _APPKIT_FOCUS.replace("__PID__", str(proc.pid))]),
    )
    errors = []
    for method, args in attempts:
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=FOCUS_TIMEOUT)
        except subprocess.TimeoutExpired:
            errors.append(f"{method}: {FOCUS_TIMEOUT:.0f} 秒无响应")
            continue
        except OSError as e:
            errors.append(f"{method}: {e}")
            continue
        if _is_frontmost(proc.pid):
            return {**out, "focused": True, "method": method}
        errors.append(f"{method}: {(result.stderr.strip() or result.stdout.strip())[:120]}")
    return {**out, "focused": False, "reason": "系统没有把窗口切到前台：" + "；".join(errors)}


def _wait_ready(port: int, timeout: float, pid: int) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if version(port) is not None:
            return True
        try:
            os.kill(pid, 0)
        except OSError:
            return False  # 浏览器进程已退出
        time.sleep(0.25)
    return version(port) is not None


def launch(cfg: Config, url: str | None = None, bring_to_front: bool = True) -> dict:
    """启动或复用 jweaver 浏览器；返回最新状态。"""
    proc = find_browser_process(cfg.port, cfg.user_data_dir)
    if proc is not None:
        if url and version(cfg.port) is not None:
            open_url(cfg, url)
        focus_result = focus(cfg) if bring_to_front else None
        return {**status(cfg), "launched": False, "focus": focus_result}

    if port_open(cfg.port):
        other = find_browser_process(cfg.port)
        if other is not None:
            raise RuntimeError(
                f"端口 {cfg.port} 上已有一台别的浏览器在运行（登录态目录："
                f"{other.user_data_dir or '默认目录'}）。请先关掉它，或给 jweaver 换一个端口。"
            )
        raise RuntimeError(f"端口 {cfg.port} 已被其他程序占用，请给 jweaver 换一个端口。")

    if not Path(cfg.chrome_app).is_dir():
        raise RuntimeError(
            f"未找到 Chrome：{cfg.chrome_app}。请先安装 Google Chrome，"
            "或在配置里把 chrome_app 指向实际路径。"
        )
    cfg.user_data_dir.mkdir(parents=True, exist_ok=True)

    args = [
        "open",
        "-n",
        "-a",
        cfg.chrome_app,
        "--args",
        f"--user-data-dir={cfg.user_data_dir}",
        f"--remote-debugging-port={cfg.port}",
        *START_FLAGS,
    ]
    if url:
        args.append(url)
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"启动 Chrome 失败：{result.stderr.strip() or result.returncode}")

    deadline = time.monotonic() + 5.0
    started: None | object = None
    while time.monotonic() < deadline:
        started = find_browser_process(cfg.port, cfg.user_data_dir)
        if started is not None:
            break
        time.sleep(0.1)
    if started is None or not _wait_ready(cfg.port, LAUNCH_TIMEOUT, started.pid):  # type: ignore[union-attr]
        raise RuntimeError(
            f"Chrome 已启动，但 {LAUNCH_TIMEOUT:.0f} 秒内调试端口 {cfg.port} 仍未就绪。"
            "请确认 Chrome 版本 ≥ 136 的端口规则：调试端口必须搭配独立数据目录。"
        )
    return {**status(cfg), "launched": True, "focus": None}  # 新开的窗口自己就在最前


def quit(cfg: Config, timeout: float = 10.0) -> dict:
    """关闭 jweaver 浏览器：先礼貌地请它退出，超时才强制结束。"""
    proc = find_browser_process(cfg.port, cfg.user_data_dir)
    if proc is None:
        other = find_browser_process(cfg.port)
        if other is not None:
            return {
                "closed": False,
                "reason": f"端口 {cfg.port} 上的浏览器不是 jweaver 启动的，已跳过",
            }
        return {"closed": False, "reason": "jweaver 浏览器未在运行"}

    def alive() -> bool:
        try:
            os.kill(proc.pid, 0)
            return True
        except OSError:
            return False

    os.kill(proc.pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while alive() and time.monotonic() < deadline:
        time.sleep(0.2)
    forced = False
    if alive():
        os.kill(proc.pid, signal.SIGKILL)
        forced = True
    return {"closed": True, "pid": proc.pid, "forced": forced}


__all__ = ["focus", "launch", "open_url", "quit", "status"]
