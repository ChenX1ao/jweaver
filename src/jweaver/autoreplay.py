from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import math
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import browser, cdp, report, scriptgen
from .config import Config
from .session import safe_name
from .visible_text import VISIBLE_LINES_JS

REPLAY_TIMEOUT_MS = 4_000
TIME_LIMIT_MULTIPLIER = 5.0
MIN_RECORDING_MINUTES = 1.0
EXIT_TIMEOUT = 20.0
STABLE_TIMEOUT_MS = 5_000
REPAIR_STABLE = "等页面稳定、超时放宽三倍"
REPAIR_RESTORE = "回到上一个关键节点后重试"
REPAIR_SKIP = "跳过（当作效果已满足）"
STATUS_NO_TEXTS = "没有可核对的关键文字"
STATUS_TEXTS = "关键文字不足六成"


class CheckpointError(RuntimeError):
    def __init__(self, record: dict):
        super().__init__(record.get("status") or "关键节点未通过")
        self.record = record


@dataclass
class StepOutcome:
    number: int
    title: str
    kind: str
    result: str
    repair: str = ""
    duration_ms: int = 0
    url_changes: list[str] = field(default_factory=list)
    new_pages: list[str] = field(default_factory=list)
    dialogs: int = 0
    error: str = ""
    recorded_screenshot: str = ""
    failure_screenshot: str = ""
    recorded_dom: str = ""
    repairs: list[dict] = field(default_factory=list)
    skip_validated: bool | None = None
    output: str = ""


def match_key_texts(key_texts, visible) -> tuple[list[str], list[str], float, bool, str]:
    texts: list[str] = []
    for raw in key_texts or []:
        text = str(raw or "").strip()
        if text and text not in texts:
            texts.append(text)
    if not texts:
        return [], [], 0.0, False, STATUS_NO_TEXTS
    matched = [text for text in texts if any(text in line for line in visible)]
    missing = [text for text in texts if text not in matched]
    passed = len(matched) * 10 >= len(texts) * 6
    return matched, missing, len(matched) / len(texts), passed, "通过" if passed else STATUS_TEXTS


def _close_with(pw, port: int) -> None:
    connected = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", no_defaults=True)
    session = connected.new_browser_cdp_session()
    session.send("Browser.close")


def graceful_close(port: int, pw=None) -> None:
    if pw is not None:
        _close_with(pw, port)
        return
    from playwright.sync_api import sync_playwright

    with sync_playwright() as started:
        _close_with(started, port)


def wait_for_exit(user_data_dir: str | Path, timeout: float = EXIT_TIMEOUT) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cdp.find_process_using_data_dir(user_data_dir) is None:
            return True
        time.sleep(0.02)
    return cdp.find_process_using_data_dir(user_data_dir) is None


def restart_browser(cfg: Config, pw=None) -> dict:
    process = cdp.find_browser_process(cfg.port, cfg.user_data_dir)
    closed = False
    if process is not None:
        try:
            graceful_close(cfg.port, pw)
        except Exception as exc:
            if cdp.find_process_using_data_dir(cfg.user_data_dir) is not None:
                raise RuntimeError(f"无法让浏览器正常退出：{exc}") from exc
        if not wait_for_exit(cfg.user_data_dir):
            raise RuntimeError(
                f"浏览器没有在 {EXIT_TIMEOUT:.0f} 秒内退出（pid={process.pid}）。"
                "请先手动退出 jweaver 浏览器再重试。"
            )
        closed = True
    launched = browser.launch(cfg)
    return {
        "restarted": closed,
        "launched": bool(launched.get("launched")),
        "pid": launched.get("pid"),
    }


class ReplayRunner:
    def __init__(
        self,
        session_dir: Path,
        script_path: Path,
        run_dir: Path,
        cfg: Config,
        no_restart: bool = False,
        human_wait: bool = False,
        time_limit: float = MIN_RECORDING_MINUTES * TIME_LIMIT_MULTIPLIER * 60,
        time_limit_info: dict | None = None,
    ) -> None:
        self.session_dir = session_dir
        self.script_path = script_path
        self.run_dir = run_dir
        self.cfg = cfg
        self.no_restart = no_restart
        self.human_wait = human_wait
        self.time_limit = time_limit
        self.time_limit_info = time_limit_info or {"time_limit_minutes": time_limit / 60}
        self.module = None
        self.context = None
        self.browser = None
        self.pages: dict = {}
        self.base_timeout = 10_000
        self.selector_timeout = 10_000
        self.events: list[dict] = []
        self.event_by_seq: dict = {}
        self.steps_meta: list = []
        self.steps: list[dict] = []
        self.checkpoints: list[dict] = []
        self.checkpoint_index = 0
        self.last_checkpoint: dict | None = None
        self.skips_since_checkpoint = 0
        self.failed_step: dict | None = None
        self.last_output = ""
        self.started_clock = 0.0

    def run(self) -> dict:
        started_at = datetime.now().astimezone()
        self.started_clock = time.monotonic()
        self.load_module()
        self.events = report.read_events(self.session_dir)
        self.event_by_seq = {
            event.get("seq"): event for event in self.events if isinstance(event.get("seq"), int)
        }
        self.steps_meta, _, _ = scriptgen.build_steps(
            self.events, self.module.BASE_URL, self.module.START_URL
        )
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            deadline = time.monotonic() + self.time_limit
            restart_info = {"restarted": False, "launched": False, "skipped": True, "duration_ms": 0}
            if not self.no_restart:
                restart_started = time.monotonic()
                restart_info = restart_browser(self.cfg, pw=pw)
                restart_info["duration_ms"] = int((time.monotonic() - restart_started) * 1000)
            try:
                self.browser = pw.chromium.connect_over_cdp(self.cfg.cdp_url, no_defaults=True)
            except Exception as exc:
                raise RuntimeError(
                    f"无法连接 jweaver 浏览器（{self.cfg.cdp_url}）：{exc}。"
                    "请先 `jw launch`，或去掉 --no-restart 让它重新启动。"
                ) from exc
            self.context = (
                self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
            )
            try:
                self.open_main_page()
                self.run_steps(deadline)
            except Exception as exc:
                if self.failed_step is None:
                    self.failed_step = {
                        "number": 0,
                        "title": "",
                        "kind": "runner",
                        "error": self.format_error(exc),
                    }
        finished_at = datetime.now().astimezone()
        data = self.build_report(started_at, finished_at, restart_info)
        write_reports(data, self.run_dir)
        return data

    def load_module(self) -> None:
        spec = importlib.util.spec_from_file_location("_jweaver_replay_script", self.script_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"无法加载脚本：{self.script_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        if not self.human_wait:
            module.WAIT_MIN, module.WAIT_MAX = 0, 0
            module.human_wait = lambda page: 0
        module.ARTIFACTS_DIR = self.run_dir
        module.CHECKPOINT_RUNS = []
        module.DIALOG_SEEN = []
        module.DIALOG_ERRORS = []
        module.DIALOG_PAGE = None
        module.checkpoint = self._checkpoint
        module.wait_for_selector = self._wait_for_selector
        self.module = module
        self.base_timeout = min(int(module.TIMEOUT_MS), REPLAY_TIMEOUT_MS)
        self.selector_timeout = self.base_timeout

    def _wait_for_selector(self, page, specs):
        deadline = time.monotonic() + self.selector_timeout / 1000
        errors: list[str] = []
        while True:
            for spec in specs:
                try:
                    locator = self.module.make_locator(page, spec).filter(visible=True).first
                    if locator.is_visible():
                        return locator
                except Exception as exc:
                    message = f"{spec[0]}: {exc}"
                    if message not in errors:
                        errors.append(message)
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        raise RuntimeError(
            "元素未出现（已按优先级尝试 %d 种定位方式）：%s"
            % (len(specs), "; ".join(errors) or "候选都不可见")
        )

    def open_main_page(self):
        if self.no_restart:
            page = self.context.new_page()
        else:
            page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.pages["p1"] = page
        page.set_default_timeout(self.module.TIMEOUT_MS)
        page.on("dialog", self.module.handle_dialog)
        page.goto(self.module.START_URL, wait_until="domcontentloaded", timeout=self.module.TIMEOUT_MS)
        return page

    def run_steps(self, deadline: float) -> None:
        by_number = {index: step for index, step in enumerate(self.steps_meta, 1)}
        for number, title, func, screenshot in self.module.STEPS:
            step_name = str(title)
            description = getattr(self.module, "DESCRIPTIONS", {}).get(number)
            title = str(description or "").strip() or step_name
            if self.out_of_time(deadline):
                self.stop_at_time_limit(number, title)
                break
            meta = by_number.get(number)
            kind = meta.kind if meta is not None else ("checkpoint" if step_name.startswith("关键节点") else "")
            if kind == "checkpoint":
                self.run_checkpoint_step(number, title, func, meta)
                if self.failed_step is not None:
                    break
                self.skips_since_checkpoint = 0
                continue
            if not self.run_action_step(number, title, func, screenshot, meta, deadline):
                break

    @staticmethod
    def out_of_time(deadline: float) -> bool:
        return time.monotonic() >= deadline

    def stop_at_time_limit(self, number, title) -> None:
        self.failed_step = {
            "number": number,
            "title": title,
            "kind": "time_limit",
            "error": f"超过总时限（{self.time_limit / 60:g} 分钟），停在第 {number} 步",
            "time_limit_exceeded": True,
            "elapsed_ms": int((time.monotonic() - self.started_clock) * 1000),
            "recorded_screenshot": "",
            "failure_screenshot": "",
            "recorded_dom": "",
            "repairs": [],
        }

    def call_step(self, func) -> None:
        self.module.DIALOG_ERRORS.clear()
        self.module.DIALOG_PAGE = None
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            func(self.pages, self.context)
        self.last_output = captured.getvalue()
        if self.module.DIALOG_ERRORS:
            raise RuntimeError("; ".join(self.module.DIALOG_ERRORS))

    def run_action_step(self, number, title, func, screenshot, meta, deadline) -> bool:
        started = time.monotonic()
        before_ids, before_urls = self.snapshot_pages()
        dialogs_before = len(self.module.DIALOG_SEEN)
        repairs: list[dict] = []
        error = ""
        result = "通过"
        repair_name = ""
        try:
            self.call_step(func)
        except Exception as exc:
            error = self.format_error(exc)
            repairs, result, repair_name = self.repair_step(
                number, func, meta, deadline
            )
            if result == "修复":
                error = ""
            elif result == "跳过":
                error = ""
            elif self.out_of_time(deadline):
                self.stop_at_time_limit(number, title)
                error = self.failed_step["error"]
            else:
                self.fail_step(number, title, error, meta, screenshot, repairs)
        duration_ms = int((time.monotonic() - started) * 1000)
        record = self.step_record(
            number, title, "action", result, duration_ms,
            before_ids, before_urls, dialogs_before, error=error, meta=meta,
        )
        record["repair"] = repair_name
        record["repairs"] = repairs
        if result == "跳过":
            record["skip_validated"] = False
        self.steps.append(record)
        self.print_step_line(record)
        return result != "失败"

    def repair_step(self, number, func, meta, deadline) -> tuple[list[dict], str, str]:
        repairs: list[dict] = []
        if self.out_of_time(deadline):
            return repairs, "失败", ""
        stable = self.repair_stable(func, meta)
        repairs.append(stable)
        if stable["ok"]:
            return repairs, "修复", stable["method"]
        if self.out_of_time(deadline):
            return repairs, "失败", ""
        restore = self.repair_restore(func, meta)
        repairs.append(restore)
        if restore["ok"]:
            return repairs, "修复", restore["method"]
        if self.out_of_time(deadline):
            return repairs, "失败", ""
        skip = self.repair_skip(number)
        repairs.append(skip)
        if skip["ok"]:
            self.skips_since_checkpoint += 1
            return repairs, "跳过", skip["method"]
        return repairs, "失败", ""

    def run_checkpoint_step(self, number, title, func, meta) -> None:
        started = time.monotonic()
        before_ids, before_urls = self.snapshot_pages()
        dialogs_before = len(self.module.DIALOG_SEEN)
        error = ""
        record: dict = {}
        try:
            self.call_step(func)
        except CheckpointError as exc:
            record = exc.record
            error = str(exc)
        except Exception as exc:
            error = self.format_error(exc)
            record = self.failed_checkpoint_record(title, error)
        duration_ms = int((time.monotonic() - started) * 1000)
        step = self.step_record(
            number, title, "checkpoint", "通过" if not error else "失败", duration_ms,
            before_ids, before_urls, dialogs_before, error=error, meta=meta,
        )
        self.steps.append(step)
        self.print_step_line(step)
        if error:
            self.failed_step = {
                "number": number,
                "title": title,
                "kind": "checkpoint",
                "error": error,
                "recorded_screenshot": record.get("recorded_screenshot", ""),
                "failure_screenshot": self.take_failure_screenshot(number, self.current_page(meta))
                or record.get("replay_screenshot", ""),
                "recorded_dom": self.recorded_dom(meta),
                "repairs": [],
            }
        else:
            self.skips_since_checkpoint = 0
            for step_record in self.steps:
                if step_record["result"] == "跳过":
                    step_record["skip_validated"] = True

    def _checkpoint(self, page, label, expected_url="", expected_title=""):
        index = self.checkpoint_index
        self.checkpoint_index += 1
        config = self.module.CHECKPOINTS[index] if index < len(self.module.CHECKPOINTS) else {}
        texts = [str(text) for text in config.get("texts") or []]
        deadline = time.monotonic() + self.base_timeout / 1000
        actual_url = ""
        actual_title = ""
        visible: list[str] = []
        matched, missing, ratio, texts_ok, status = match_key_texts(texts, visible)
        url_ok = title_ok = False
        while True:
            actual_url = page.url
            try:
                actual_title = page.title()
            except Exception:
                actual_title = ""
            url_ok = not expected_url or actual_url.split("?", 1)[0].startswith(expected_url.split("?", 1)[0])
            title_ok = not expected_title or actual_title == expected_title
            if not texts:
                break
            if url_ok and title_ok:
                visible = self.page_visible_lines(page)
                matched, missing, ratio, texts_ok, status = match_key_texts(texts, visible)
                if texts_ok:
                    break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        if not (url_ok and title_ok):
            visible = self.page_visible_lines(page)
            matched, missing, ratio, texts_ok, status = match_key_texts(texts, visible)
        screenshot = self.run_dir / f"checkpoint_{index + 1:02d}_{safe_name(label) or 'checkpoint'}.png"
        shot = ""
        try:
            page.screenshot(path=str(screenshot), full_page=False)
            shot = screenshot.name
        except Exception:
            pass
        record = {
            "index": index + 1,
            "label": str(label),
            "passed": bool(url_ok and title_ok and texts_ok),
            "status": status if (url_ok and title_ok) else ("网址不符" if not url_ok else "标题不符"),
            "url_ok": bool(url_ok),
            "title_ok": bool(title_ok),
            "expected_url": str(expected_url),
            "actual_url": str(actual_url),
            "expected_title": str(expected_title),
            "actual_title": str(actual_title),
            "texts": texts,
            "matched": matched,
            "missing": missing,
            "ratio": round(ratio, 3),
            "recorded_screenshot": self.recorded_checkpoint_screenshot(index),
            "replay_screenshot": shot,
        }
        self.checkpoints.append(record)
        print(
            f"[关键节点 {index + 1}] {label} → 网址 {'对' if url_ok else '错'}，"
            f"标题 {'对' if title_ok else '错'}，关键文字 {len(matched)}/{len(texts)} 对上"
            + (f"（{status}）" if status != "通过" else "")
        )
        if not record["passed"]:
            raise CheckpointError(record)
        self.last_checkpoint = record
        return str(self.run_dir / shot) if shot else ""

    def failed_checkpoint_record(self, title, error) -> dict:
        index = len(self.checkpoints)
        config = self.module.CHECKPOINTS[index] if index < len(self.module.CHECKPOINTS) else {}
        texts = [str(text) for text in config.get("texts") or []]
        record = {
            "index": index + 1,
            "label": str(config.get("label") or title),
            "passed": False,
            "status": "失败",
            "url_ok": False,
            "title_ok": False,
            "expected_url": str(config.get("url") or ""),
            "actual_url": "",
            "expected_title": str(config.get("title") or ""),
            "actual_title": "",
            "texts": texts,
            "matched": [],
            "missing": texts,
            "ratio": 0.0,
            "recorded_screenshot": self.recorded_checkpoint_screenshot(index),
            "replay_screenshot": "",
            "error": error,
        }
        self.checkpoints.append(record)
        return record

    def repair_stable(self, func, meta=None) -> dict:
        page = self.current_page(meta)
        if page is not None:
            try:
                page.wait_for_load_state("networkidle", timeout=STABLE_TIMEOUT_MS)
            except Exception:
                pass
        previous_timeout = self.module.TIMEOUT_MS
        self.module.TIMEOUT_MS = previous_timeout * 3
        self.selector_timeout = self.base_timeout * 3
        try:
            self.call_step(func)
            return {"method": REPAIR_STABLE, "tried": True, "ok": True, "detail": ""}
        except Exception as exc:
            return {"method": REPAIR_STABLE, "tried": True, "ok": False, "detail": self.format_error(exc)}
        finally:
            self.module.TIMEOUT_MS = previous_timeout
            self.selector_timeout = self.base_timeout

    def repair_restore(self, func, meta) -> dict:
        checkpoint = self.last_checkpoint
        if not checkpoint:
            return {"method": REPAIR_RESTORE, "tried": False, "ok": False, "detail": "没有上一个关键节点"}
        page = self.current_page(meta)
        if page is None:
            return {"method": REPAIR_RESTORE, "tried": True, "ok": False, "detail": "没有可用的标签页"}
        url = str(checkpoint.get("actual_url") or checkpoint.get("expected_url") or "")
        if not url:
            return {"method": REPAIR_RESTORE, "tried": False, "ok": False, "detail": "上一个关键节点没有网址"}
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=self.module.TIMEOUT_MS)
        except Exception as exc:
            return {
                "method": REPAIR_RESTORE,
                "tried": True,
                "ok": False,
                "detail": f"打开地址失败：{self.format_error(exc)}",
            }
        if not self.verify_restore(page, checkpoint):
            return {"method": REPAIR_RESTORE, "tried": True, "ok": False, "detail": "关键文字对不上"}
        try:
            self.call_step(func)
            return {"method": REPAIR_RESTORE, "tried": True, "ok": True, "detail": ""}
        except Exception as exc:
            return {"method": REPAIR_RESTORE, "tried": True, "ok": False, "detail": self.format_error(exc)}

    def verify_restore(self, page, checkpoint) -> bool:
        expected_url = str(checkpoint.get("expected_url") or "")
        expected_title = str(checkpoint.get("expected_title") or "")
        texts = [str(text) for text in checkpoint.get("texts") or []]
        if not texts:
            return False
        deadline = time.monotonic() + self.base_timeout / 1000
        while True:
            actual_url = page.url
            url_ok = not expected_url or actual_url.split("?", 1)[0].startswith(expected_url.split("?", 1)[0])
            try:
                title_ok = not expected_title or page.title() == expected_title
            except Exception:
                title_ok = False
            if url_ok and title_ok:
                _, _, _, texts_ok, _ = match_key_texts(texts, self.page_visible_lines(page))
                if texts_ok:
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    @staticmethod
    def page_visible_lines(page) -> list[str]:
        try:
            visible = page.evaluate(VISIBLE_LINES_JS)
        except Exception:
            return []
        if not isinstance(visible, list):
            return []
        return [str(line) for line in visible]

    def repair_skip(self, number) -> dict:
        if self.skips_since_checkpoint >= 1:
            return {"method": REPAIR_SKIP, "tried": False, "ok": False, "detail": "每两个关键节点之间最多跳过一步"}
        remaining = self.steps_meta[number:] if number <= len(self.steps_meta) else []
        if not any(step.checkpoint for step in remaining):
            return {"method": REPAIR_SKIP, "tried": False, "ok": False, "detail": "后面没有关键节点"}
        return {"method": REPAIR_SKIP, "tried": True, "ok": True, "detail": ""}

    def fail_step(self, number, title, error, meta, screenshot, repairs) -> None:
        self.failed_step = {
            "number": number,
            "title": title,
            "kind": "action",
            "error": error,
            "recorded_screenshot": self.recorded_step_screenshot(meta, screenshot),
            "failure_screenshot": self.take_failure_screenshot(number, self.current_page(meta)),
            "recorded_dom": self.recorded_dom(meta),
            "repairs": repairs,
        }

    def current_page(self, meta=None):
        page_id = meta.page if meta is not None else ""
        page = self.pages.get(page_id)
        if page is not None:
            return page
        return next(reversed(self.pages.values()), None)

    def snapshot_pages(self):
        if self.context is None:
            return set(), {}
        pages: dict[int, str] = {}
        for page in self.context.pages:
            try:
                pages[id(page)] = page.url
            except Exception:
                pages[id(page)] = ""
        return set(pages), pages

    def step_record(
        self, number, title, kind, result, duration_ms, before_ids, before_urls,
        dialogs_before, error="", meta=None,
    ) -> dict:
        after_ids, after_urls = self.snapshot_pages()
        url_changes = [
            f"{before_urls[page_id]} → {url}"
            for page_id, url in after_urls.items()
            if page_id in before_ids and before_urls[page_id] != url
        ]
        new_pages = [url for page_id, url in after_urls.items() if page_id not in before_ids]
        record = asdict(StepOutcome(
            number=number,
            title=str(title),
            kind=kind,
            result=result,
            duration_ms=duration_ms,
            url_changes=url_changes,
            new_pages=new_pages,
            dialogs=max(0, len(self.module.DIALOG_SEEN) - dialogs_before),
            error=error,
            recorded_screenshot=self.recorded_step_screenshot(meta),
            recorded_dom=self.recorded_dom(meta),
            output=self.last_output.strip()[-2000:],
        ))
        return record

    def print_step_line(self, record) -> None:
        extra = []
        if record["url_changes"]:
            extra.append("网址变为 " + "，".join(record["url_changes"]))
        if record["new_pages"]:
            extra.append("新标签页 " + "，".join(record["new_pages"]))
        if record["dialogs"]:
            extra.append(f"处理弹窗 {record['dialogs']} 个")
        if record["repair"]:
            extra.append("修法：" + record["repair"])
        line = f"[步骤 {record['number']}] {record['title']} → {record['result']}"
        if extra:
            line += "；" + "，".join(extra)
        print(line)

    def recorded_checkpoint_screenshot(self, index) -> str:
        events = [event for event in self.events if event.get("type") == "checkpoint"]
        if index < len(events):
            return str(events[index].get("screenshot") or "")
        return ""

    def recorded_step_screenshot(self, meta, script_screenshot="") -> str:
        candidates = []
        if meta is not None and meta.screenshot:
            candidates.append(meta.screenshot)
        if script_screenshot:
            candidates.append(script_screenshot)
        if meta is not None:
            event = self.event_by_seq.get(meta.seq)
            if event and event.get("screenshot"):
                candidates.append(str(event["screenshot"]))
        for candidate in candidates:
            if candidate and (self.session_dir / candidate).is_file():
                return candidate
        return candidates[0] if candidates else ""

    def recorded_dom(self, meta) -> str:
        if meta is None or not isinstance(meta.seq, int):
            return ""
        for event in reversed(self.events):
            seq = event.get("seq")
            if not isinstance(seq, int) or seq > meta.seq:
                continue
            dom = str(event.get("dom") or "")
            if dom and (self.session_dir / dom).is_file():
                return dom
        return ""

    def take_failure_screenshot(self, number, page) -> str:
        if page is None:
            return ""
        path = self.run_dir / f"failure_{number:02d}.png"
        try:
            page.screenshot(path=str(path), full_page=True)
            return path.name
        except Exception:
            return ""

    @staticmethod
    def format_error(exc) -> str:
        text = str(exc).strip()
        return f"{type(exc).__name__}: {text}" if text else type(exc).__name__

    def build_report(self, started_at, finished_at, restart_info) -> dict:
        failed = self.failed_step
        all_passed = failed is None and all(item["passed"] for item in self.checkpoints)
        data = {
            "session_dir": str(self.session_dir),
            "script": str(self.script_path),
            "started_at": started_at.isoformat(timespec="seconds"),
            "finished_at": finished_at.isoformat(timespec="seconds"),
            "duration_ms": int((finished_at - started_at).total_seconds() * 1000),
            "restart": restart_info,
            "all_passed": all_passed,
            "checkpoints_passed": sum(1 for item in self.checkpoints if item["passed"]),
            "checkpoints_total": len(self.checkpoints),
            "time_limit_exceeded": bool(failed and failed.get("time_limit_exceeded")),
            "failed_step": failed,
            "steps": self.steps,
            "checkpoints": self.checkpoints,
            "no_text_checkpoints": [
                item for item in self.checkpoints if item.get("status") == STATUS_NO_TEXTS
            ],
            "report_md": str(self.run_dir / "report.md"),
            "report_json": str(self.run_dir / "report.json"),
        }
        data.update(self.time_limit_info)
        return data


def _image(alt: str, path: str) -> str:
    return f"![{alt}]({path})" if path else "（无）"


def _recorded_path(path: str) -> str:
    return f"../../{path}" if path else ""


def _report_markdown(data: dict) -> str:
    lines = ["# 重放报告", ""]
    lines.append(f"- 会话：`{data['session_dir']}`")
    lines.append(f"- 脚本：`{data['script']}`")
    lines.append(f"- 时间：{data['started_at']} → {data['finished_at']}")
    lines.append(f"- 总耗时：{data.get('duration_ms', 0)} ms")
    if "time_limit_minutes" in data:
        lines.append(
            f"- 总时限：{data['time_limit_minutes']:g} 分钟"
            f"（{data.get('time_limit_rule', '未记录算法')}）"
        )
    restart = data.get("restart") or {}
    if restart.get("skipped"):
        lines.append("- 浏览器：未重启（--no-restart）")
    else:
        lines.append(f"- 浏览器：已正常退出并重新启动（{restart.get('duration_ms', 0)} ms）")
    lines.append(f"- 结论：{'**全部通过**' if data['all_passed'] else '**未通过**'}")
    lines.append(
        f"- 关键节点：通过 {data['checkpoints_passed']} / 总数 {data['checkpoints_total']}"
    )
    failed = data.get("failed_step")
    if data.get("time_limit_exceeded") and failed:
        lines.append(
            f"- 超过总时限：停在第 {failed.get('number')} 步，"
            f"已用 {failed.get('elapsed_ms', 0)} ms"
            f"（时限 {data.get('time_limit_minutes', 0):g} 分钟）"
        )
    if failed:
        lines.append(
            f"- 失败步骤：步骤 {failed.get('number')} {failed.get('title', '')}（{failed.get('error', '')}）"
        )
    lines.extend(["", "## 逐步结果", "", "| 编号 | 描述 | 结果 | 耗时 |", "|---|---|---|---|"])
    for step in data["steps"]:
        result = step["result"]
        if step["result"] == "修复" and step.get("repair"):
            result += f"（{step['repair']}）"
        elif step["result"] == "跳过":
            result += "（已由下一个关键节点确认）" if step.get("skip_validated") else "（待下一个关键节点确认）"
        lines.append(
            f"| {step['number']} | {step['title']} | {result} | {step['duration_ms']} ms |"
        )
    lines.extend(["", "## 关键节点核对", ""])
    for item in data["checkpoints"]:
        lines.extend(
            [
                f"### 关键节点 {item['index']}「{item['label']}」",
                "",
                f"- 结果：{'通过' if item['passed'] else '未通过'}（{item['status']}）",
                f"- 网址：{'对' if item['url_ok'] else '错'}（期望 `{item['expected_url']}`，实际 `{item['actual_url']}`）",
                f"- 标题：{'对' if item['title_ok'] else '错'}（期望 `{item['expected_title']}`，实际 `{item['actual_title']}`）",
                f"- 关键文字：{len(item['matched'])}/{len(item['texts'])} 对上"
                + (f"（{item['ratio']:.0%}）" if item["texts"] else ""),
                f"- 对上：{'、'.join(f'`{text}`' for text in item['matched']) or '无'}",
                f"- 没对上：{'、'.join(f'`{text}`' for text in item['missing']) or '无'}",
                "",
                "| 录制 | 重放 |",
                "|---|---|",
                f"| {_image('录制', _recorded_path(item['recorded_screenshot']))} | {_image('重放', item['replay_screenshot'])} |",
                "",
            ]
        )
    if data.get("no_text_checkpoints"):
        lines.extend(["## 没有可核对的关键文字", ""])
        for item in data["no_text_checkpoints"]:
            lines.append(f"- 关键节点 {item['index']}「{item['label']}」：没有可核对的关键文字，未通过")
        lines.append("")
    if failed:
        lines.extend(["## 失败步骤", ""])
        lines.append(f"### 步骤 {failed.get('number')}：{failed.get('title', '')}")
        lines.append("")
        lines.append(f"- 步骤名：`step_{int(failed.get('number') or 0):02d}`")
        lines.append(f"- 业务描述：{failed.get('title', '') or '（无）'}")
        lines.append(f"- 报错：`{failed.get('error', '')}`")
        lines.append("")
        lines.append("| 录制 | 这次失败 |")
        lines.append("|---|---|")
        lines.append(
            f"| {_image('录制', _recorded_path(failed.get('recorded_screenshot', '')))} | "
            f"{_image('失败', failed.get('failure_screenshot', ''))} |"
        )
        lines.append("")
        snapshot = failed.get("recorded_dom") or ""
        lines.append(f"- 录制时的页面快照：`{_recorded_path(snapshot) if snapshot else '（无）'}`")
        skipped = [
            step for step in data["steps"]
            if step["result"] == "跳过" and step["number"] < int(failed.get("number") or 0)
        ]
        if skipped:
            lines.extend(["", "此前跳过的步骤：", ""])
            for step in skipped:
                lines.append(
                    f"- 步骤 {step['number']} {step['title']}：跳过（是否成立见下一个关键节点）"
                )
                if step.get("recorded_screenshot"):
                    lines.append(f"  - {_image('录制', _recorded_path(step['recorded_screenshot']))}")
        repairs = list(failed.get("repairs") or [])
        if not repairs:
            repairs = [repair for step in skipped for repair in step.get("repairs") or []]
        if repairs:
            lines.extend(["", "试过的修法：", "", "| 修法 | 试了 | 结果 |", "|---|---|---|"])
            for repair in repairs:
                tried = "是" if repair.get("tried") else "否"
                detail = repair.get("detail") or ""
                outcome = "成功" if repair.get("ok") else f"失败：{detail}" if detail else "失败"
                lines.append(f"| {repair.get('method')} | {tried} | {outcome} |")
        lines.append("")
    return "\n".join(lines)


def write_reports(data: dict, run_dir: Path) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "report.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "report.md").write_text(_report_markdown(data), encoding="utf-8")


def recording_duration_ms(session_dir: Path, events: list[dict] | None = None) -> int:
    manifest_path = session_dir / report.MANIFEST_FILE
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        duration = manifest.get("duration_ms")
        if (
            isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and math.isfinite(duration)
            and duration > 0
        ):
            return int(duration)
        try:
            started = datetime.fromisoformat(str(manifest.get("started_at")))
            ended = datetime.fromisoformat(str(manifest.get("ended_at")))
            duration_ms = int((ended - started).total_seconds() * 1000)
            if duration_ms >= 0:
                return duration_ms
        except (TypeError, ValueError):
            pass
    if events is None:
        events = report.read_events(session_dir)
    times = [
        event["t"]
        for event in events
        if isinstance(event.get("t"), (int, float)) and not isinstance(event.get("t"), bool)
    ]
    return max(0, int(times[-1] - times[0])) if len(times) >= 2 else 0


def resolve_time_limit(
    session_dir: Path,
    override_minutes: float | None = None,
    events: list[dict] | None = None,
) -> dict:
    if override_minutes is not None and (
        not math.isfinite(override_minutes) or override_minutes <= 0
    ):
        raise ValueError("time_limit 必须大于 0")
    recorded_ms = recording_duration_ms(session_dir, events)
    recorded_minutes = recorded_ms / 60_000
    if override_minutes is None:
        counted_minutes = max(recorded_minutes, MIN_RECORDING_MINUTES)
        limit_minutes = counted_minutes * TIME_LIMIT_MULTIPLIER
        source = "recording_duration"
        multiplier: float | None = TIME_LIMIT_MULTIPLIER
        rule = f"录制时长 {recorded_minutes:g} 分钟"
        if recorded_minutes < MIN_RECORDING_MINUTES:
            rule += "，不足 1 分钟按 1 分钟计"
        rule += f"，乘 {TIME_LIMIT_MULTIPLIER:g}"
    else:
        limit_minutes = override_minutes
        source = "override"
        multiplier = None
        rule = f"命令行 --time-limit 覆盖；录制时长 {recorded_minutes:g} 分钟"
    return {
        "time_limit_seconds": limit_minutes * 60,
        "time_limit_minutes": limit_minutes,
        "time_limit_source": source,
        "recording_duration_ms": recorded_ms,
        "recording_duration_minutes": recorded_minutes,
        "time_limit_multiplier": multiplier,
        "time_limit_rule": rule,
    }


def replay_session(
    session_dir: str | Path,
    cfg: Config,
    no_restart: bool = False,
    human_wait: bool = False,
    time_limit: float | None = None,
    output: str | Path | None = None,
) -> dict:
    directory = Path(session_dir).expanduser()
    if not (directory / report.EVENTS_FILE).is_file():
        raise ValueError(f"{directory} 里没有 {report.EVENTS_FILE}，这不是一个录制会话目录")
    script_path = Path(output).expanduser() if output else directory / scriptgen.DEFAULT_OUTPUT_NAME
    if not script_path.is_file():
        scriptgen.generate_script(directory, output=script_path, cdp_endpoint=cfg.cdp_url)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = directory / "replay" / stamp
    suffix = 2
    while run_dir.exists():
        run_dir = directory / "replay" / f"{stamp}_{suffix}"
        suffix += 1
    run_dir.mkdir(parents=True)
    limit_info = resolve_time_limit(directory, time_limit)
    runner = ReplayRunner(
        directory, script_path, run_dir, cfg, no_restart=no_restart, human_wait=human_wait,
        time_limit=limit_info["time_limit_seconds"], time_limit_info=limit_info,
    )
    data = runner.run()
    failed = data.get("failed_step")
    if failed and failed.get("time_limit_exceeded"):
        failed_text = (
            f"超过总时限，停在第 {failed['number']} 步：{failed['title']}"
            f"（已用 {failed.get('elapsed_ms', 0)} ms）"
        )
    elif failed:
        failed_text = f"步骤 {failed['number']} {failed['title']}"
    else:
        failed_text = None
    result = {
        "session_dir": data["session_dir"],
        "all_passed": data["all_passed"],
        "checkpoints_passed": data["checkpoints_passed"],
        "checkpoints_total": data["checkpoints_total"],
        "failed_step": failed_text,
        "restart": data["restart"],
        "duration_ms": data.get("duration_ms", 0),
        "restart_duration_ms": (data.get("restart") or {}).get("duration_ms", 0),
        "time_limit_exceeded": data.get("time_limit_exceeded", False),
        "report": data["report_md"],
        "report_json": data["report_json"],
    }
    result.update({
        key: data[key]
        for key in (
            "time_limit_minutes",
            "time_limit_source",
            "recording_duration_ms",
            "recording_duration_minutes",
            "time_limit_multiplier",
            "time_limit_rule",
        )
    })
    return result


__all__ = [
    "CheckpointError",
    "ReplayRunner",
    "StepOutcome",
    "graceful_close",
    "match_key_texts",
    "recording_duration_ms",
    "replay_session",
    "resolve_time_limit",
    "restart_browser",
    "wait_for_exit",
    "write_reports",
]
