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
from .visible_text import VISIBLE_LINES_JS

BIND = "__jweaverReport"

USER_EVENTS = {"click", "contextmenu", "input", "change", "enter", "escape", "submit", "paste", "popup"}
_EVIDENCE_EVENTS = USER_EVENTS | {"scroll"}
_HIGHLIGHT_EVENTS = {"click", "contextmenu"}
_HIGHLIGHT_PAD = 3
_HIGHLIGHT_MIN = 24
_UI_TOGGLE_JS = (
    "(show) => { const ui = document.getElementById('__jweaver_ui'); "
    "if (ui) ui.style.display = show ? 'flex' : 'none'; }"
)
_HIGHLIGHT_JS = r'''(box) => {
  const old = document.getElementById('__jweaver_highlight');
  if (old) old.remove();
  const el = document.createElement('div');
  el.id = '__jweaver_highlight';
  el.setAttribute('style',
    'position:fixed;left:' + box.x + 'px;top:' + box.y + 'px;' +
    'width:' + box.width + 'px;height:' + box.height + 'px;box-sizing:border-box;' +
    'border:2px solid #ff2d2d;border-radius:3px;background:rgba(255,45,45,.08);' +
    'z-index:2147483647;pointer-events:none');
  (document.body || document.documentElement).appendChild(el);
}'''
_CLEAR_HIGHLIGHT_JS = (
    "() => { const el = document.getElementById('__jweaver_highlight'); if (el) el.remove(); }"
)
_DOM_SNAPSHOT_JS = r"""() => {
  const doc = document.documentElement.cloneNode(true);
  doc.querySelectorAll("script, style").forEach((el) => { el.textContent = ""; });
  doc.querySelectorAll("#__jweaver_ui").forEach((el) => el.remove());
  doc.querySelectorAll("input, textarea").forEach((el) => {
    if (el.hasAttribute("value")) el.setAttribute("value", "");
    el.removeAttribute("value");
    if (el.tagName === "TEXTAREA") el.textContent = "";
  });
  const html = "<!doctype html>\n" + doc.outerHTML;
  return html.length > 500000 ? html.slice(0, 500000) + "\n<!-- truncated -->" : html;
}"""
_SENSITIVE_PROMPT = re.compile(r"pass|pwd|密码|口令|验证码|card|cvv|otp", re.I)

_STOP_JS = "() => { if (window.__jweaver && window.__jweaver.stop) window.__jweaver.stop(); }"


def _raise_dialog_pending() -> None:
    raise RuntimeError("页面有弹窗在等待回应：请先在浏览器里处理弹窗，再打关键节点")


def _highlight_box(rect: object) -> dict | None:
    if not isinstance(rect, dict) or not rect:
        return None
    try:
        x = float(rect.get("x", 0))
        y = float(rect.get("y", 0))
        width = float(rect.get("width", 0))
        height = float(rect.get("height", 0))
    except (TypeError, ValueError):
        return None
    if width < 0 or height < 0:
        return None
    box_width = width + _HIGHLIGHT_PAD * 2
    box_height = height + _HIGHLIGHT_PAD * 2
    if width < 8 or height < 8:
        box_width = max(box_width, _HIGHLIGHT_MIN)
        box_height = max(box_height, _HIGHLIGHT_MIN)
    return {
        "x": int(round(x + width / 2 - box_width / 2)),
        "y": int(round(y + height / 2 - box_height / 2)),
        "width": int(round(box_width)),
        "height": int(round(box_height)),
    }


async def _screenshot_hidden(page, path: Path, timeout: float, highlight: dict | None = None) -> None:
    last: Exception | None = None
    for _ in range(3):
        try:
            await page.evaluate(_UI_TOGGLE_JS, False)
            try:
                if highlight:
                    try:
                        await page.evaluate(_HIGHLIGHT_JS, highlight)
                    except Exception:
                        pass
                try:
                    await asyncio.wait_for(page.screenshot(path=str(path)), timeout)
                    return
                finally:
                    if highlight:
                        try:
                            await page.evaluate(_CLEAR_HIGHLIGHT_JS)
                        except Exception:
                            pass
            finally:
                try:
                    await page.evaluate(_UI_TOGGLE_JS, True)
                except Exception:
                    pass
        except Exception as e:
            last = e
            await asyncio.sleep(0.2)
    raise last if last else RuntimeError("截图失败")


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


class RecorderDaemon:

    def __init__(self, session: RecordingSession, port: int):
        self.session = session
        self.port = port
        self.pages: dict[object, str] = {}
        self.adopted: set[str] = set()
        self.cdp_sessions: dict[str, object] = {}
        self.page_titles: dict[str, str] = {}
        self.last_page: str | None = None
        self.last_event_ms: int | None = None
        self.checkpoint_index = 0
        self.errors = 0
        self._last_dialog_sensitive = False
        self.browser = None
        self.context = None
        self.closing = False
        self.torn_down = False
        self.stopped = asyncio.Event()
        self.finished = asyncio.Event()
        self.replied = asyncio.Event()
        self.result: dict = {}
        self._lock = asyncio.Lock()
        self.step_screenshots = 0


    async def run(self, socket_path: Path, state_path: Path, state: dict) -> dict:
        from playwright.async_api import async_playwright

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stopped.set)
        await self._lock.acquire()
        server = await serve(socket_path, self.handle_command)
        try:
            async with async_playwright() as pw:
                self.browser = await pw.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.port}",
                    no_defaults=True,  # 不改下载行为、字体和媒体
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
                self._lock.release()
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
                pass
            return self.result
        finally:
            if self._lock.locked():
                self._lock.release()
            server.close()
            Path(socket_path).unlink(missing_ok=True)
            state_path.unlink(missing_ok=True)
            self.session.close()

    def _on_browser_gone(self, *_args) -> None:
        if not self.stopped.is_set():
            print("[jweaver] 浏览器已断开，录制自动结束", file=sys.stderr, flush=True)
            self.stopped.set()

    async def _teardown_pages(self) -> None:
        if self.torn_down:
            return
        self.torn_down = True
        self.closing = True

        async def clean(page) -> None:
            for frame in page.frames:
                try:
                    await asyncio.wait_for(frame.evaluate(_STOP_JS), 2)
                except Exception:
                    pass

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


    def _register(self, page) -> str:
        page_id = self.pages.get(page)
        if page_id is None:
            page_id = f"p{len(self.pages) + 1}"
            self.pages[page] = page_id
        return page_id

    def _schedule_adopt(self, page) -> None:
        asyncio.create_task(self._adopt(page))

    async def _adopt(self, page) -> str:
        page_id = self._register(page)
        if page_id in self.adopted:
            return page_id
        self.adopted.add(page_id)
        if not self.closing:
            title = await self._title(page)
            self.page_titles[page_id] = title
            self.session.emit("page_open", page=page_id, url=page.url, title=title)
        try:
            page.on("dialog", self._keep_dialog)  # 注册后 Playwright 不会自动关掉原生弹窗
            page.on("framenavigated", lambda frame: self._on_navigated(page_id, frame))
            page.on("close", lambda: self._on_page_close(page_id))
            cdp = await self.context.new_cdp_session(page)
            self.cdp_sessions[page_id] = cdp
            cdp.on("Page.javascriptDialogClosed", lambda ev: self._on_dialog_closed(page_id, ev))
            await cdp.send("Page.enable")
            try:
                # CDP：关闭后台标签页的焦点伪装
                await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
            except Exception:
                pass
        except Exception as e:
            self.errors += 1
            print(f"[jweaver] 接管标签页 {page_id} 时出错：{e}", file=sys.stderr, flush=True)
        if self.closing:
            return page_id
        for frame in page.frames:
            try:
                await asyncio.wait_for(frame.evaluate(RECORDER_JS), 3)
            except Exception:
                pass
        return page_id

    @staticmethod
    async def _title(page) -> str:
        try:
            return str(await asyncio.wait_for(page.title(), 2))
        except Exception:
            return ""


    async def _on_page_event(self, source: dict, payload: str) -> None:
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
            if kind == "checkpoint_request":
                label = f"关键节点 {self.checkpoint_index + 1}"
                await self.checkpoint(label, "", page_id)
                return
            event = self.session.emit(
                kind,
                t=timestamp,
                page=page_id,
                url=url or (page.url if page is not None else ""),
                title=title or self.page_titles.get(page_id, ""),
                **data,
            )
            if kind in _EVIDENCE_EVENTS:
                await self._capture_step(page, event)
            if kind in USER_EVENTS:
                self.last_page = page_id
                self.last_event_ms = timestamp or now_ms()
        except Exception as e:
            self.errors += 1
            print(f"[jweaver] 处理网页事件失败：{e}", file=sys.stderr, flush=True)

    async def _capture_step(self, page, event: dict) -> None:
        if page is None or page.is_closed():
            return
        seq = int(event.get("seq", 0))
        kind = str(event.get("type") or "")
        shot_path, dom_path = self.session.step_paths(seq, kind)
        screenshot = ""
        dom = ""
        highlight = None
        if kind in _HIGHLIGHT_EVENTS:
            el = event.get("el")
            highlight = _highlight_box(el.get("rect")) if isinstance(el, dict) else None
        try:
            await asyncio.sleep(0.05)
            await _screenshot_hidden(page, shot_path, 5, highlight)
            self.step_screenshots += 1
            screenshot = f"screenshots/{shot_path.name}"
        except Exception:
            pass
        try:
            content = await asyncio.wait_for(page.evaluate(_DOM_SNAPSHOT_JS), 10)
            if isinstance(content, str) and content:
                dom_path.write_text(content, encoding="utf-8")
                dom = f"dom/{dom_path.name}"
        except Exception:
            pass
        if screenshot or dom:
            self.session.write_evidence(seq, screenshot=screenshot, dom=dom)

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


    async def _pick_page(self, ref=None):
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
            await _screenshot_hidden(page, path, 8)
        except asyncio.TimeoutError:
            _raise_dialog_pending()
        except Exception as e:
            if "dialog" in str(e).lower():
                _raise_dialog_pending()
            raise RuntimeError(f"这个标签页暂时无法截图：{e}") from e
        title = await self._title(page)
        try:
            visible = await asyncio.wait_for(page.evaluate(VISIBLE_LINES_JS), 5)
        except Exception:
            visible = []
        event = self.session.emit(
            "checkpoint",
            label=label,
            note=note,
            page=page_id,
            url=page.url,
            title=title,
            screenshot=f"screenshots/{path.name}",
            visibleLines=visible if isinstance(visible, list) else [],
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
    parser = argparse.ArgumentParser(prog="jweaver-daemon")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--session-dir", required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--state", required=True)
    args = parser.parse_args()

    session = RecordingSession(args.session_dir, port=args.port)
    daemon = RecorderDaemon(session, args.port)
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

        shots = session.shots_dir
        if not any(shots.iterdir()):
            shots.rmdir()
        if not any(session.dir.iterdir()):
            session.dir.rmdir()
        print(f"[jweaver] 录制守护进程退出：{e}", file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
