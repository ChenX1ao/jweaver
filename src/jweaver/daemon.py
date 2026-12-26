from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import re
import signal
import sys
from datetime import datetime
from pathlib import Path

from . import report
from .control import serve
from .recorder_js import RECORDER_JS, RESIDENT_JS
from .scriptgen import _base_url, _initial_url, build_steps, generate_script
from .session import RecordingSession, new_session_dir, now_ms

BIND = "__jweaverReport"

USER_EVENTS = {"click", "contextmenu", "input", "change", "enter", "escape", "submit", "paste", "popup"}
_EVIDENCE_EVENTS = USER_EVENTS | {"scroll"}
_UI_TOGGLE_JS = r"""(show) => {
  for (const el of document.querySelectorAll('[data-jweaver-ui]')) {
    if (show) {
      if (el.dataset.jwDisplay !== undefined) {
        el.style.display = el.dataset.jwDisplay;
        delete el.dataset.jwDisplay;
      }
    } else if (el.dataset.jwDisplay === undefined) {
      el.dataset.jwDisplay = el.style.display || '';
      el.style.display = 'none';
    }
  }
}"""
_DOM_SNAPSHOT_JS = r"""() => {
  const doc = document.documentElement.cloneNode(true);
  doc.querySelectorAll("script, style").forEach((el) => { el.textContent = ""; });
  doc.querySelectorAll("#__jweaver_ui, [data-jweaver-ui]").forEach((el) => el.remove());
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


async def _screenshot_hidden(page, path: Path, timeout: float) -> None:
    last: Exception | None = None
    for _ in range(3):
        try:
            await page.evaluate(_UI_TOGGLE_JS, False)
            try:
                await asyncio.wait_for(page.screenshot(path=str(path)), timeout)
                return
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
        self.init_scripts: dict[str, str] = {}
        self.last_page: str | None = None
        self.last_event_ms: int | None = None
        self.checkpoint_index = 0
        self.errors = 0
        self._last_dialog_sensitive = False
        self.context = None
        self.closing = False
        self.torn_down = False
        self.result: dict = {}


    async def attach(self, context) -> None:
        self.context = context
        self.session.emit("session_start", port=self.port, pid=os.getpid())
        self.context.on("page", self._schedule_adopt)
        for page in list(self.context.pages):
            await self._adopt(page)

    async def detach(self) -> None:
        self.closing = True
        await self._teardown_pages()
        if self.context is not None:
            try:
                self.context.remove_listener("page", self._schedule_adopt)
            except Exception:
                pass

    async def _teardown_pages(self) -> None:
        if self.torn_down:
            return
        self.torn_down = True
        self.closing = True

        async def clean(page) -> None:
            page_id = self.pages.get(page)
            identifier = self.init_scripts.pop(page_id, None) if page_id else None
            cdp = self.cdp_sessions.get(page_id) if page_id else None
            if identifier and cdp is not None:
                try:
                    await asyncio.wait_for(
                        cdp.send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": identifier}), 2
                    )
                except Exception:
                    pass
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
        events = report.read_events(self.session.dir)
        steps, _, _ = build_steps(events, _base_url(_initial_url(events)))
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
            "steps": len(steps),
            "counts": manifest["counts"],
            "checkpoints": len(manifest["checkpoints"]),
            "duration_ms": manifest["duration_ms"],
            "timeline": str(self.session.dir / "timeline.md"),
            "report": str(self.session.dir / "timeline.html"),
            "manifest": str(self.session.dir / "manifest.json"),
        }
        return self.result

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
                script = await cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": RECORDER_JS})
                identifier = script.get("identifier") if isinstance(script, dict) else None
                if identifier:
                    self.init_scripts[page_id] = identifier
            except Exception:
                pass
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
                await self._capture_step(page, event["seq"], kind)
            if kind in USER_EVENTS:
                self.last_page = page_id
                self.last_event_ms = timestamp or now_ms()
        except Exception as e:
            self.errors += 1
            print(f"[jweaver] 处理网页事件失败：{e}", file=sys.stderr, flush=True)

    async def _capture_step(self, page, seq: int, kind: str) -> None:
        if page is None or page.is_closed():
            return
        shot_path, dom_path = self.session.step_paths(seq, kind)
        screenshot = ""
        dom = ""
        try:
            await asyncio.sleep(0.05)
            await _screenshot_hidden(page, shot_path, 5)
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
        self.init_scripts.pop(page_id, None)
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


class ResidentDaemon:

    def __init__(self, port: int, recordings_dir: Path):
        self.port = port
        self.recordings_dir = recordings_dir
        self.browser = None
        self.context = None
        self.recorder: RecorderDaemon | None = None
        self.last_result: dict = {}
        self.stopped = asyncio.Event()
        self.closing = False
        self.errors = 0
        self._lock = asyncio.Lock()
        self._socket_path: Path | None = None
        self._state_path: Path | None = None
        self._state: dict = {}

    async def run(self, socket_path: Path, state_path: Path, state: dict) -> dict:
        from playwright.async_api import async_playwright

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stopped.set)
        self._socket_path = socket_path
        self._state_path = state_path
        self._state = dict(state)
        server = None
        try:
            async with async_playwright() as pw:
                self.browser = await pw.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.port}",
                    no_defaults=True,  # 不改下载行为、字体和媒体
                )
                if not self.browser.contexts:
                    raise RuntimeError("浏览器里没有可接管的窗口，请先打开一个标签页")
                self.context = self.browser.contexts[0]
                await self.context.expose_binding(BIND, self._on_page_report)
                await self.context.expose_binding("__jweaverCommand", self._on_page_command)
                await self.context.add_init_script(RESIDENT_JS)
                self.context.on("page", self._schedule_idle)
                for page in list(self.context.pages):
                    await self._stop_stale(page)
                    await self._inject_idle(page)
                self.browser.on("disconnected", self._on_browser_gone)
                server = await serve(socket_path, self.handle_command)
                self._write_state()
                print(
                    f"[jweaver] 常驻 pid={os.getpid()} port={self.port} "
                    f"pages={len(self.context.pages)}",
                    flush=True,
                )
                try:
                    await self.stopped.wait()
                finally:
                    if self.recorder is not None:
                        try:
                            await self.stop_recording()
                        except Exception as e:
                            print(f"[jweaver] 结束录制失败：{e}", file=sys.stderr, flush=True)
            return self.stats()
        finally:
            self.closing = True
            if server is not None:
                server.close()
            self._cleanup()

    def _cleanup(self) -> None:
        if self._socket_path is not None:
            self._socket_path.unlink(missing_ok=True)
        if self._state_path is not None:
            self._state_path.unlink(missing_ok=True)

    def _write_state(self) -> None:
        if self._state_path is None:
            return
        state = dict(self._state)
        state["recording"] = self.recorder is not None and not self.recorder.closing
        state["session_id"] = self.recorder.session.session_id if self.recorder else None
        state["session_dir"] = str(self.recorder.session.dir) if self.recorder else None
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    def _on_browser_gone(self, *_args) -> None:
        if not self.stopped.is_set():
            print("[jweaver] 浏览器已断开，常驻进程退出", file=sys.stderr, flush=True)
            self.stopped.set()

    def stats(self) -> dict:
        if self.recorder is not None:
            return {**self.recorder.stats(), "resident": True, "resident_pid": os.getpid()}
        pages = []
        if self.context is not None:
            for page in self.context.pages:
                try:
                    if not page.is_closed():
                        pages.append({"url": page.url})
                except Exception:
                    pass
        return {
            "recording": False,
            "resident": True,
            "resident_pid": os.getpid(),
            "pid": os.getpid(),
            "port": self.port,
            "pages": pages,
            "last_session_dir": self.last_result.get("session_dir"),
        }

    async def handle_command(self, command: dict) -> dict:
        kind = command.get("cmd")
        async with self._lock:
            if kind == "ping":
                return {"ok": True, **self.stats()}
            if kind == "start":
                result = await self.start_recording(command.get("name"))
                return {"ok": True, "started": True, **result}
            if kind == "checkpoint":
                if self.recorder is None:
                    raise RuntimeError("当前没有在录制")
                shot = await self.recorder.checkpoint(
                    str(command.get("label") or "checkpoint"),
                    command.get("note") or "",
                    command.get("page"),
                )
                return {"ok": True, "recording": True, **shot}
            if kind == "stop":
                result = await self.stop_recording()
                return {"ok": True, "recording": False, **result}
            if kind == "generate":
                return {"ok": True, **await self.generate_last()}
            if kind == "open_timeline":
                await self.open_timeline()
                return {"ok": True}
            if kind == "close_result":
                self.last_result = {}
                await self._hide_result()
                return {"ok": True}
        raise ValueError(
            f"未知命令：{kind!r}（可用：ping / start / checkpoint / stop / generate / open_timeline / close_result）"
        )

    async def start_recording(self, name=None) -> dict:
        if self.recorder is not None:
            raise RuntimeError("已经在录制中")
        session = RecordingSession(new_session_dir(self.recordings_dir, name), port=self.port)
        recorder = RecorderDaemon(session, self.port)
        self.recorder = recorder
        try:
            await self._hide_result()
            await recorder.attach(self.context)
            await self._hide_idle()
            self._write_state()
        except Exception:
            self.recorder = None
            try:
                await recorder.detach()
            except Exception:
                pass
            session.close()
            for path in (session.shots_dir, session.dom_dir, session.dir):
                try:
                    path.rmdir()
                except OSError:
                    pass
            raise
        print(
            f"[jweaver] 开始录制 pid={os.getpid()} port={self.port} "
            f"session={session.session_id} pages={len(recorder.pages)}",
            flush=True,
        )
        return {**recorder.stats(), "started": True}

    async def stop_recording(self) -> dict:
        recorder = self.recorder
        if recorder is None:
            raise RuntimeError("当前没有在录制")
        self.recorder = None
        try:
            await recorder.detach()
            result = await recorder._finalize()
        finally:
            recorder.session.close()
        self.last_result = dict(result)
        self._write_state()
        await self._show_result(self.last_result)
        print(
            f"[jweaver] 停止录制 session={result.get('session_id')} events={result.get('events')}",
            flush=True,
        )
        return result

    async def generate_last(self) -> dict:
        if not self.last_result:
            raise RuntimeError("还没有可生成的录制")
        result = generate_script(
            self.last_result["session_dir"], cdp_endpoint=f"http://127.0.0.1:{self.port}"
        )
        self.last_result = {**self.last_result, **result}
        await self._show_result(self.last_result)
        return result

    async def open_timeline(self) -> None:
        timeline = self.last_result.get("report") or self.last_result.get("timeline")
        if not timeline:
            raise RuntimeError("还没有可打开的时间线")
        page = await self.context.new_page()
        await page.goto(Path(timeline).as_uri())

    async def _on_page_report(self, source: dict, payload: str) -> None:
        recorder = self.recorder
        if recorder is None or self.closing:
            return
        await recorder._on_page_event(source, payload)

    async def _on_page_command(self, source: dict, payload: str) -> None:
        try:
            command = json.loads(payload)
            if not isinstance(command, dict):
                return
            kind = command.get("cmd")
            if kind not in {"start", "stop", "generate", "open_timeline", "close_result"}:
                return
            async with self._lock:
                if kind == "start":
                    await self.start_recording(command.get("name"))
                elif kind == "stop":
                    await self.stop_recording()
                elif kind == "generate":
                    await self.generate_last()
                elif kind == "open_timeline":
                    await self.open_timeline()
                else:
                    self.last_result = {}
                    await self._hide_result()
        except Exception as e:
            self.errors += 1
            print(f"[jweaver] 页面命令失败：{e}", file=sys.stderr, flush=True)
            page = source.get("page") if isinstance(source, dict) else None
            await self._show_error(page, str(e))

    def _schedule_idle(self, page) -> None:
        asyncio.create_task(self._inject_idle(page))

    async def _stop_stale(self, page) -> None:
        try:
            await asyncio.wait_for(page.evaluate(_STOP_JS), 2)
        except Exception:
            pass

    async def _inject_idle(self, page) -> None:
        try:
            await asyncio.wait_for(page.evaluate(RESIDENT_JS), 3)
        except Exception:
            pass

    async def _hide_idle(self) -> None:
        if self.context is None:
            return

        async def hide(page) -> None:
            try:
                await asyncio.wait_for(
                    page.evaluate(
                        "() => { if (window.__jweaverResident) window.__jweaverResident.hideIdle(); }"
                    ),
                    2,
                )
            except Exception:
                pass

        await asyncio.gather(*(hide(page) for page in list(self.context.pages)), return_exceptions=True)

    async def _show_result(self, result: dict) -> None:
        if self.context is None:
            return
        payload = {
            key: result.get(key)
            for key in ("events", "steps", "checkpoints", "timeline", "script", "error")
            if result.get(key) is not None
        }
        if result.get("report"):
            payload["timeline"] = result["report"]

        async def show(page) -> None:
            try:
                await asyncio.wait_for(
                    page.evaluate(
                        "(r) => { if (window.__jweaverResident) window.__jweaverResident.showResult(r); }",
                        payload,
                    ),
                    2,
                )
            except Exception:
                pass

        await asyncio.gather(*(show(page) for page in list(self.context.pages)), return_exceptions=True)

    async def _hide_result(self) -> None:
        if self.context is None:
            return

        async def hide(page) -> None:
            try:
                await asyncio.wait_for(
                    page.evaluate(
                        "() => { if (window.__jweaverResident) window.__jweaverResident.hideResult(); }"
                    ),
                    2,
                )
            except Exception:
                pass

        await asyncio.gather(*(hide(page) for page in list(self.context.pages)), return_exceptions=True)

    async def _show_error(self, page, message: str) -> None:
        if page is None:
            return
        try:
            await asyncio.wait_for(
                page.evaluate(
                    "(m) => { if (window.__jweaverResident) window.__jweaverResident.showError(m); }",
                    message,
                ),
                2,
            )
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(prog="jweaver-daemon")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--recordings-dir", required=True)
    args = parser.parse_args()

    state_path = Path(args.state)
    lock_path = state_path.parent / "resident.lock"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("[jweaver] 常驻进程已经在运行", file=sys.stderr, flush=True)
        return

    state = {
        "pid": os.getpid(),
        "port": args.port,
        "socket": args.socket,
        "recordings_dir": args.recordings_dir,
        "started_at": _iso(now_ms()),
        "recording": False,
        "session_id": None,
        "session_dir": None,
    }
    daemon = ResidentDaemon(args.port, Path(args.recordings_dir))
    try:
        result = asyncio.run(daemon.run(Path(args.socket), state_path, state))
        print(f"[jweaver] 常驻进程退出：{json.dumps(result, ensure_ascii=False)}", flush=True)
    except Exception as e:
        print(f"[jweaver] 常驻进程退出：{e}", file=sys.stderr, flush=True)
        sys.exit(1)
    finally:
        lock_file.close()
        lock_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
