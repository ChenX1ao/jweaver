"""录制守护进程：接管浏览器 → 注入监听 → 实时收事件 → 落盘，直到收到 stop。

AI 每回合的进程都会退出，所以录制跑在独立进程里：
`jweaver record start` 把它拉起来，`checkpoint` / `status` / `stop` 通过控制通道与它对话。

对「日常浏览器」的三条保护（都经过实测）：
- no_defaults=True：不改下载行为、不模拟字体/媒体
- 每个页面注册「只记录、不代答」的弹窗监听：原生 alert/confirm 照常留给用户处理
- 关闭「焦点伪装」：后台标签页保持真实的可见/焦点状态
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import sys
from datetime import datetime
from pathlib import Path

from . import report
from .control import serve
from .recorder_js import RECORDER_JS
from .session import RecordingSession, now_ms

BIND = "__jweaverReport"
# 这些是「用户亲手做的操作」：用来判断用户当前在哪个标签页
USER_EVENTS = {"click", "contextmenu", "input", "change", "enter", "escape", "submit", "paste", "popup"}
_SENSITIVE_PROMPT = re.compile(r"pass|pwd|密码|口令|验证码|card|cvv|otp", re.I)

_TOGGLE_INDICATOR = (
    "(show) => { if (window.__jweaver && window.__jweaver.setIndicator) "
    "window.__jweaver.setIndicator(show); }"
)
_STOP_JS = "() => { if (window.__jweaver && window.__jweaver.stop) window.__jweaver.stop(); }"


def _raise_dialog_pending() -> None:
    raise RuntimeError("页面有弹窗在等待回应：请先在浏览器里处理弹窗，再打关键节点")


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


class RecorderDaemon:
    """一台浏览器、一次会话。所有协程都跑在同一个事件循环线程上。"""

    def __init__(self, session: RecordingSession, port: int, lang: str = "zh"):
        self.session = session
        self.port = port
        self.lang = lang
        self.pages: dict[object, str] = {}        # Page → "p1"
        self.adopted: set[str] = set()
        self.cdp_sessions: dict[str, object] = {}  # 必须留住引用：被回收会让会话失联、弹窗关闭事件收不到
        self.page_titles: dict[str, str] = {}
        self.last_page: str | None = None
        self.last_event_ms: int | None = None
        self.checkpoint_index = 0
        self.errors = 0
        self._last_dialog_sensitive = False   # 上一个弹窗是否涉及密码类内容
        self.browser = None
        self.context = None
        self.closing = False
        self.torn_down = False
        self.stopped = asyncio.Event()
        self.finished = asyncio.Event()
        self.replied = asyncio.Event()
        self.result: dict = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def run(self, socket_path: Path, state_path: Path, state: dict) -> dict:
        from playwright.async_api import async_playwright

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stopped.set)
        await self._lock.acquire()   # 准备阶段先不上锁外放：避免「还没接管完就回复就绪」
        server = await serve(socket_path, self.handle_command)
        try:
            async with async_playwright() as pw:
                self.browser = await pw.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.port}", no_defaults=True
                )
                if not self.browser.contexts:
                    raise RuntimeError("浏览器里没有可接管的窗口，请先打开一个标签页")
                self.context = self.browser.contexts[0]
                self.session.emit("session_start", port=self.port, pid=os.getpid())
                await self.context.expose_binding(BIND, self._on_page_event)
                await self.context.add_init_script(RECORDER_JS)
                self.context.on("page", self._schedule_adopt)
                for page in list(self.context.pages):
                    await self._adopt(page)
                state_path.parent.mkdir(parents=True, exist_ok=True)
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                self.browser.on("disconnected", self._on_browser_gone)
                self._lock.release()   # 到这里才真正就绪，开始接收命令
                print(
                    f"[jweaver] 录制中 pid={os.getpid()} port={self.port} "
                    f"session={self.session.session_id} pages={len(self.pages)}",
                    flush=True,
                )
                try:
                    await self.stopped.wait()
                finally:
                    await self._teardown_pages()
            await self._finalize()
            try:
                await asyncio.wait_for(self.replied.wait(), 2.0)
            except asyncio.TimeoutError:
                pass  # 不是由 stop 命令触发的退出（例如收到 SIGTERM），没有人在等回复
            return self.result
        finally:
            if self._lock.locked():
                self._lock.release()
            server.close()
            Path(socket_path).unlink(missing_ok=True)
            state_path.unlink(missing_ok=True)
            self.session.close()

    def _on_browser_gone(self, *_args) -> None:
        """浏览器被用户关掉/崩溃：不再等待 stop，立即带着已录内容收尾。"""
        if not self.stopped.is_set():
            print("[jweaver] 浏览器已断开，录制自动结束", file=sys.stderr, flush=True)
            self.stopped.set()

    async def _teardown_pages(self) -> None:
        """把已经打开的页面里残留的录制脚本卸载干净。"""
        if self.torn_down:
            return
        self.torn_down = True
        self.closing = True

        async def clean(page) -> None:
            for frame in page.frames:
                try:
                    await asyncio.wait_for(frame.evaluate(_STOP_JS), 2)
                except Exception:
                    pass  # 已关闭的页面 / chrome:// 页面：清理不了也无妨

        await asyncio.gather(*(clean(page) for page in list(self.pages)), return_exceptions=True)

    async def _finalize(self) -> dict:
        if self.result:
            return self.result
        self.session.emit("session_end", events=self.session.seq, checkpoints=self.checkpoint_index)
        manifest = report.write_reports(
            self.session.dir,
            {
                "port": self.port,
                "started_at_ms": self.session.started_ms,
                "ended_at_ms": now_ms(),
            },
            self.lang,
        )
        self.result = {
            "session_id": self.session.session_id,
            "session_dir": str(self.session.dir),
            "events": manifest["event_count"],
            "counts": manifest["counts"],
            "checkpoints": len(manifest["checkpoints"]),
            "duration_ms": manifest["duration_ms"],
            "timeline": str(self.session.dir / "timeline.md"),
            "report": str(self.session.dir / "timeline.html"),
            "manifest": str(self.session.dir / "manifest.json"),
        }
        self.finished.set()
        return self.result

    # ------------------------------------------------------------------
    # 控制命令
    # ------------------------------------------------------------------
    async def handle_command(self, command: dict) -> dict:
        kind = command.get("cmd")
        async with self._lock:
            if kind == "ping":
                return {"ok": True, **self.stats()}
            if kind == "checkpoint":
                shot = await self.checkpoint(
                    str(command.get("label") or "checkpoint"), command.get("note") or "", command.get("page")
                )
                return {"ok": True, "recording": True, **shot}
            if kind == "stop":
                if not self.torn_down:
                    self.closing = True
                    await self._teardown_pages()
                    self.stopped.set()
                await asyncio.wait_for(self.finished.wait(), 60)
                self.replied.set()
                return {"ok": True, "recording": False, **self.result}
        raise ValueError(f"未知命令：{kind!r}（可用：ping / checkpoint / stop）")

    def stats(self) -> dict:
        pages = [
            {"id": page_id, "url": page.url, "title": self.page_titles.get(page_id, "")}
            for page, page_id in self.pages.items()
            if not page.is_closed()
        ]
        return {
            "recording": not self.closing,
            "pid": os.getpid(),
            "port": self.port,
            "session_id": self.session.session_id,
            "session_dir": str(self.session.dir),
            "started_at": _iso(self.session.started_ms),
            "elapsed_ms": now_ms() - self.session.started_ms,
            "events": self.session.seq,
            "counts": dict(sorted(self.session.counts.items())),
            "pages": pages,
            "active_page": self.last_page,
            "last_event_ms": self.last_event_ms,
            "checkpoints": self.checkpoint_index,
            "errors": self.errors,
        }

    # ------------------------------------------------------------------
    # 页面接入
    # ------------------------------------------------------------------
    def _register(self, page) -> str:
        page_id = self.pages.get(page)
        if page_id is None:
            page_id = f"p{len(self.pages) + 1}"
            self.pages[page] = page_id
        return page_id

    def _schedule_adopt(self, page) -> None:
        asyncio.create_task(self._adopt(page))

    async def _adopt(self, page) -> str:
        """接管一个标签页：挂监听、关焦点伪装、给已加载的页面补注入。"""
        page_id = self._register(page)
        if page_id in self.adopted:
            return page_id
        self.adopted.add(page_id)
        if not self.closing:
            title = await self._title(page)
            self.page_titles[page_id] = title
            self.session.emit("page_open", page=page_id, url=page.url, title=title)
        try:
            page.on("dialog", self._keep_dialog)
            page.on("framenavigated", lambda frame: self._on_navigated(page_id, frame))
            page.on("close", lambda: self._on_page_close(page_id))
            cdp = await self.context.new_cdp_session(page)
            self.cdp_sessions[page_id] = cdp
            cdp.on("Page.javascriptDialogClosed", lambda ev: self._on_dialog_closed(page_id, ev))
            await cdp.send("Page.enable")
            try:
                await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
            except Exception:
                pass  # 极老的 Chrome 不支持：只影响后台页的焦点状态，不影响录制
        except Exception as e:
            self.errors += 1
            print(f"[jweaver] 接管标签页 {page_id} 时出错：{e}", file=sys.stderr, flush=True)
        if self.closing:
            return page_id
        for frame in page.frames:
            try:
                await asyncio.wait_for(frame.evaluate(RECORDER_JS), 3)
            except Exception:
                pass  # chrome:// 、about:blank 等页面注入不了，属于正常情况
        return page_id

    @staticmethod
    async def _title(page) -> str:
        try:
            return str(await asyncio.wait_for(page.title(), 2))
        except Exception:
            return ""

    # ------------------------------------------------------------------
    # 事件入口
    # ------------------------------------------------------------------
    async def _on_page_event(self, source: dict, payload: str) -> None:
        """网页里每发生一个操作，这里就收到一条 JSON。"""
        if self.closing:
            return
        try:
            data = json.loads(payload)
            if not isinstance(data, dict):
                return
            page = source.get("page")
            frame = source.get("frame")
            page_id = self._register(page)
            kind = str(data.pop("type", "event"))
            timestamp = data.pop("t", None)
            data.pop("v", None)
            data.pop("n", None)
            url = data.pop("href", None)
            title = data.pop("title", None)
            if page is not None and frame is not None and frame is not page.main_frame:
                data["frame"] = {"name": frame.name, "url": frame.url}
            if title:
                self.page_titles[page_id] = title
            self.session.emit(
                kind,
                t=timestamp,
                page=page_id,
                url=url or (page.url if page is not None else ""),
                title=title or self.page_titles.get(page_id, ""),
                **data,
            )
            if kind in USER_EVENTS:
                self.last_page = page_id
                self.last_event_ms = timestamp or now_ms()
        except Exception as e:
            self.errors += 1
            print(f"[jweaver] 处理网页事件失败：{e}", file=sys.stderr, flush=True)

    def _on_navigated(self, page_id: str, frame) -> None:
        if self.closing or frame.url.startswith(("about:blank", "chrome://")):
            return
        try:
            data = {"page": page_id, "url": frame.url}
            if frame is not frame.page.main_frame:
                data["frame"] = {"name": frame.name, "url": frame.url}
            self.session.emit("navigation", **data)
        except Exception:
            pass

    def _on_page_close(self, page_id: str) -> None:
        self.cdp_sessions.pop(page_id, None)
        if self.closing:
            return
        try:
            self.session.emit("page_close", page=page_id)
        except Exception:
            pass

    async def _keep_dialog(self, dialog) -> None:
        """注册了这个监听器，Playwright 就不会替用户把原生弹窗关掉。"""
        if self.closing:
            return
        try:
            page_id = self._register(dialog.page)
            self._last_dialog_sensitive = bool(_SENSITIVE_PROMPT.search(dialog.message or ""))
            self.session.emit(
                "dialog_open",
                page=page_id,
                url=dialog.page.url,
                dialogType=dialog.type,
                message=dialog.message,
            )
        except Exception:
            pass

    def _on_dialog_closed(self, page_id: str, event: dict) -> None:
        if self.closing:
            return
        try:
            data = {
                "page": page_id,
                "accepted": bool(event.get("result")),
            }
            text = event.get("userInput") or ""
            if text:
                data["userInput"] = "******" if self._last_dialog_sensitive else text
            self.session.emit("dialog_close", **data)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 关键节点
    # ------------------------------------------------------------------
    async def _pick_page(self, ref=None):
        """选「用户正在操作的标签页」：指定 > 最近有操作的 > 可见的 > 最后一个。"""
        live = [(page_id, page) for page, page_id in self.pages.items() if not page.is_closed()]
        if not live:
            return None
        if ref:
            for page_id, page in live:
                if str(ref) == page_id or str(ref) in page.url:
                    return page
        if self.last_page:
            for page_id, page in live:
                if page_id == self.last_page:
                    return page

        async def visible(page) -> bool:
            try:
                return bool(
                    await asyncio.wait_for(
                        page.evaluate("() => document.visibilityState === 'visible'"), 1
                    )
                )
            except Exception:
                return False

        flags = await asyncio.gather(*(visible(page) for _, page in live))
        for (_, page), is_visible in zip(live, flags):
            if is_visible:
                return page
        return live[-1][1]

    async def checkpoint(self, label: str, note: str = "", page_ref=None) -> dict:
        page = await self._pick_page(page_ref)
        if page is None:
            raise RuntimeError("浏览器里没有可截图的标签页")
        page_id = self.pages[page]
        self.checkpoint_index += 1
        path = self.session.shot_path(self.checkpoint_index, label)
        try:
            await asyncio.wait_for(page.evaluate(_TOGGLE_INDICATOR, False), 3)
        except asyncio.TimeoutError:
            _raise_dialog_pending()
        except Exception as e:  # Playwright 对「弹窗挡住了页面」是立刻报错，而不是一直等
            if "dialog" in str(e).lower():
                _raise_dialog_pending()
            raise RuntimeError(f"这个标签页暂时无法截图：{e}") from e
        try:
            await asyncio.wait_for(page.screenshot(path=str(path)), 20)
        finally:
            try:
                await asyncio.wait_for(page.evaluate(_TOGGLE_INDICATOR, True), 3)
            except Exception:
                pass
        title = await self._title(page)
        event = self.session.emit(
            "checkpoint",
            label=label,
            note=note,
            page=page_id,
            url=page.url,
            title=title,
            screenshot=f"screenshots/{path.name}",
        )
        return {
            "index": self.checkpoint_index,
            "seq": event["seq"],
            "label": label,
            "page": page_id,
            "url": page.url,
            "screenshot": str(path),
        }


def main() -> None:
    """命令行入口：由 `jweaver record start` 拉起，一般不用手敲。"""
    parser = argparse.ArgumentParser(prog="jweaver-daemon")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--session-dir", required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--lang", default="zh")
    args = parser.parse_args()

    session = RecordingSession(args.session_dir, port=args.port)
    daemon = RecorderDaemon(session, args.port, lang=args.lang)
    state = {
        "pid": os.getpid(),
        "port": args.port,
        "session_id": session.session_id,
        "session_dir": str(session.dir),
        "socket": args.socket,
        "started_at": _iso(session.started_ms),
    }
    try:
        result = asyncio.run(daemon.run(Path(args.socket), Path(args.state), state))
        print(f"[jweaver] 录制结束：{json.dumps(result, ensure_ascii=False)}", flush=True)
    except Exception as e:
        session.close()
        # 启动失败时收掉这个空会话目录，别留垃圾
        shots = session.shots_dir
        if not any(shots.iterdir()):
            shots.rmdir()
        if not any(session.dir.iterdir()):
            session.dir.rmdir()
        print(f"[jweaver] 录制守护进程退出：{e}", file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
