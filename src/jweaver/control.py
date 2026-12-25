"""录制守护进程的控制通道：本机 Unix socket，一行一条 JSON。

`jweaver record checkpoint` / `status` / `stop` 都是客户端——把命令送进去，
等守护进程回一行结果。通道是文件系统里的一个 socket，只有本机、且有权访问
数据根的用户才能连接。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
from pathlib import Path
from typing import Awaitable, Callable

MAX_MESSAGE = 1 << 20


class ControlError(Exception):
    """控制通道不可用，或守护进程回了错误。"""


def send_command(socket_path: str | Path, command: dict, timeout: float = 30.0) -> dict:
    """发一条命令，返回守护进程的回复。"""
    path = str(socket_path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    buf = b""
    try:
        sock.connect(path)
        sock.sendall(json.dumps(command, ensure_ascii=False).encode("utf-8") + b"\n")
        while b"\n" not in buf and len(buf) < MAX_MESSAGE:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    except (FileNotFoundError, ConnectionRefusedError) as e:
        raise ControlError("录制守护进程没有在运行") from e
    except socket.timeout as e:
        raise ControlError(f"守护进程 {timeout:.0f} 秒内没有响应") from e
    except OSError as e:
        raise ControlError(f"无法连接录制守护进程：{e}") from e
    finally:
        sock.close()
    if not buf.strip():
        raise ControlError("录制守护进程没有返回结果")
    try:
        reply = json.loads(buf)
    except json.JSONDecodeError as e:
        raise ControlError(f"看不懂守护进程的回复：{buf[:200]!r}") from e
    if not isinstance(reply, dict):
        raise ControlError("看不懂守护进程的回复")
    if not reply.get("ok"):
        raise ControlError(reply.get("error") or "守护进程报告了一个错误")
    return reply


async def serve(
    socket_path: str | Path,
    handler: Callable[[dict], Awaitable[dict]],
) -> asyncio.AbstractServer:
    """在事件循环里启动控制通道；每条命令交给 handler 处理并回一行结果。

    handler 运行在事件循环线程上——Playwright 的所有调用都必须留在这个线程。
    """
    path = Path(socket_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)  # 上次异常退出留下的旧 socket

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 30)
            command = json.loads(line)
            if not isinstance(command, dict):
                raise ValueError("命令必须是 JSON 对象")
            reply = await handler(command)
        except Exception as e:  # 任何异常都变成一行错误回复，客户端不会挂住
            reply = {"ok": False, "error": str(e) or e.__class__.__name__}
        try:
            writer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            await writer.drain()
        except OSError:
            pass  # 客户端已经不等了
        finally:
            writer.close()

    try:
        server = await asyncio.start_unix_server(handle, path=str(path))
    except OSError as e:
        raise RuntimeError(f"无法创建控制通道 {path}：{e}") from e
    os.chmod(path, 0o600)
    return server


__all__ = ["ControlError", "send_command", "serve"]
