"""证据链：读录制文件 → 汇总清单（带防篡改指纹）→ 生成时间线报告。

产物都在会话目录里：
- events.jsonl    每一步操作的原始记录（录制时逐条写入）
- manifest.json   会话清单：起止时间、事件统计、关键节点、每个文件的 SHA-256
- timeline.md/.html  人和 AI 都能一眼看懂的时间线
"""
from __future__ import annotations

import hashlib
import html
import json
from datetime import datetime
from pathlib import Path

EVENTS_FILE = "events.jsonl"
MANIFEST_FILE = "manifest.json"
SCHEMA_VERSION = 1
_ELLIPSIS = "..."

LABELS = {
    "zh": {
        "title": "录制时间线", "when": "时间", "pages": "标签页", "events": "事件",
        "checkpoints": "关键节点", "port": "调试端口", "node": "节点", "screenshot": "截图",
        "steps": "操作明细", "detail": "详情", "action": "操作", "empty": "这次录制没有记录到任何操作。",
        "page_open": "新标签页", "page_closed": "标签页关闭", "enter_page": "进入页面", "enter_frame": "进入内嵌框架",
        "navigate": "跳转", "click": "点击", "contextmenu": "右键点击", "input": "输入",
        "masked": "已打码", "change": "改动", "on": "勾选", "off": "取消勾选",
        "select": "选择", "files": "选择文件", "enter": "按回车", "escape": "按 Esc",
        "submit": "提交表单", "paste": "粘贴", "chars": "字符", "scroll": "滚动到",
        "popup": "弹出新窗口", "dialog_open": "弹出提示框", "dialog_close": "用户选择",
        "ok": "确定", "cancel": "取消", "record_start": "开始录制", "record_end": "结束录制",
        "checkpoint": "关键节点", "elapsed": "用时", "open_report": "打开图片",
    },
    "en": {
        "title": "Recording timeline", "when": "Time", "pages": "tabs", "events": "events",
        "checkpoints": "Checkpoints", "port": "Debug port", "node": "Node", "screenshot": "Screenshot",
        "steps": "Steps", "detail": "Detail", "action": "Action", "empty": "No actions were recorded in this session.",
        "page_open": "New tab", "page_closed": "Tab closed", "enter_page": "Entered page", "enter_frame": "Entered embedded frame",
        "navigate": "Navigated to", "click": "Clicked", "contextmenu": "Right-clicked", "input": "Typed",
        "masked": "masked", "change": "Changed", "on": "checked", "off": "unchecked",
        "select": "Selected", "files": "Chose files", "enter": "Pressed Enter", "escape": "Pressed Esc",
        "submit": "Submitted form", "paste": "Pasted", "chars": "chars", "scroll": "Scrolled to",
        "popup": "Opened popup", "dialog_open": "Dialog shown", "dialog_close": "User chose",
        "ok": "OK", "cancel": "Cancel", "record_start": "Recording started", "record_end": "Recording ended",
        "checkpoint": "Checkpoint", "elapsed": "Duration", "open_report": "open",
    },
}
DEFAULT_LANG = "zh"


def labels(lang: str | None = None) -> dict:
    return LABELS.get(lang or DEFAULT_LANG, LABELS[DEFAULT_LANG])


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------

def read_events(session_dir: str | Path) -> list[dict]:
    """按行读 events.jsonl；损坏的行跳过。"""
    path = Path(session_dir) / EVENTS_FILE
    if not path.is_file():
        return []
    events = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                events.append(item)
    return events


# ---------------------------------------------------------------------------
# 一句话摘要
# ---------------------------------------------------------------------------

def _target(el: dict | None, lang: str | None = None) -> str:
    """元素的「人话名称」：标签 > 无障碍名称 > 角色+文案 > 文案 > 选择器。"""
    if not isinstance(el, dict):
        return ""
    role, text = el.get("role") or "", el.get("text") or ""
    for key in ("label", "ariaLabel"):
        if el.get(key):
            # 表单控件：带上角色更清楚，例如「输入框「用户名」」
            return f"{ROLE_NAMES[lang].get(role, role)}「{el[key]}」" if role in _FORM_ROLES else str(el[key])
    if text and not text.endswith(_ELLIPSIS):
        return f"{role}「{text}」" if role else f"「{text}」"
    if role:
        return role
    for key in ("placeholder", "css", "path"):
        if el.get(key):
            return str(el[key])
    return el.get("tag") or ""


_FORM_ROLES = {"textbox", "searchbox", "combobox", "listbox", "checkbox", "radio", "slider", "spinbutton"}
ROLE_NAMES = {
    "zh": {
        "textbox": "输入框", "searchbox": "搜索框", "combobox": "下拉框", "listbox": "列表框",
        "checkbox": "复选框", "radio": "单选框", "slider": "滑块", "spinbutton": "数字输入框",
        "button": "按钮", "link": "链接", "heading": "标题", "img": "图片", "option": "选项",
    },
    "en": {},
}


def summarize(event: dict, lang: str | None = None) -> tuple[str, str]:
    """事件 → (操作, 详情)。"""
    t = labels(lang)
    kind = event.get("type", "")
    el = event.get("el")
    name = _target(el, lang)
    url = event.get("url") or event.get("href") or ""
    short = url if len(url) <= 90 else url[:87] + _ELLIPSIS

    if kind in ("click", "contextmenu"):
        extra = ""
        if event.get("clicks", 1) > 1:
            extra = f" x{event['clicks']}"
        return t[kind], f"{name}{extra}"
    if kind == "input":
        where = name or el.get("css", "") if isinstance(el, dict) else ""
        if event.get("masked"):
            return t["input"], f"{where}（{t['masked']}）"
        return t["input"], f"{where} = {json.dumps(event.get('value', ''), ensure_ascii=False)}"
    if kind == "change":
        if event.get("checked") is not None:
            state = t["on"] if event.get("checked") else t["off"]
            return t["change"], f"{name} → {state}"
        if event.get("selectedText"):
            return t["select"], f"{name} → {event['selectedText']}"
        if event.get("files"):
            return t["files"], ", ".join(event["files"])
        return t["change"], f"{name} = {json.dumps(event.get('value', ''), ensure_ascii=False)}"
    if kind in ("enter", "escape"):
        return t[kind], name
    if kind == "submit":
        return t["submit"], event.get("action") or name
    if kind == "paste":
        return t["paste"], f"{name} ← {event.get('chars', 0)} {t['chars']}"
    if kind == "scroll":
        return t["scroll"], f"y={event.get('y', 0)} x={event.get('x', 0)}"
    if kind == "popup":
        return t["popup"], short
    if kind == "dialog_open":
        return f"{t['dialog_open']}（{event.get('dialogType', '')}）", event.get("message", "")
    if kind == "dialog_close":
        return t["dialog_close"], t["ok"] if event.get("accepted") else t["cancel"]
    if kind == "page_open":
        return t["page_open"], short
    if kind == "page_close":
        return t["page_closed"], ""
    if kind == "page_enter":
        title = event.get("title") or ""
        return (t["enter_page"] if event.get("top", True) else t["enter_frame"]), f"{title} {short}".strip()
    if kind == "navigation":
        return t["navigate"], short
    if kind == "session_start":
        return t["record_start"], f"{t['port']} {event.get('port', '')}".strip()
    if kind == "session_end":
        return t["record_end"], ""
    if kind == "checkpoint":
        note = event.get("note") or ""
        return t["checkpoint"], (event.get("label") or "") + (f" — {note}" if note else "")
    return kind, short


# ---------------------------------------------------------------------------
# 时间格式
# ---------------------------------------------------------------------------

def fmt_clock(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S")


def fmt_elapsed(ms: int) -> str:
    seconds = max(0, ms) // 1000
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# 汇总清单
# ---------------------------------------------------------------------------

def build_manifest(session_dir: str | Path, meta: dict | None = None) -> dict:
    """根据 events.jsonl 汇总出会话清单（不落盘）。"""
    directory = Path(session_dir)
    events = read_events(directory)
    counts: dict[str, int] = {}
    pages: dict[str, dict] = {}
    checkpoints: list[dict] = []
    for event in events:
        kind = event.get("type", "")
        counts[kind] = counts.get(kind, 0) + 1
        page_id = event.get("page")
        if page_id:
            page = pages.setdefault(page_id, {"id": page_id})
            for key in ("url", "title"):
                if event.get(key):
                    page[key] = event[key]
        if kind == "checkpoint":
            checkpoints.append(
                {
                    "index": len(checkpoints) + 1,
                    "seq": event.get("seq"),
                    "t": event.get("t"),
                    "label": event.get("label", ""),
                    "note": event.get("note", ""),
                    "page": page_id,
                    "url": event.get("url", ""),
                    "screenshot": event.get("screenshot", ""),
                }
            )
    times = [e["t"] for e in events if isinstance(e.get("t"), int)]
    started = times[0] if times else None
    ended = times[-1] if times else None
    meta = meta or {}
    if isinstance(meta.get("started_at_ms"), int):
        started = min(started, meta["started_at_ms"]) if started else meta["started_at_ms"]
    if isinstance(meta.get("ended_at_ms"), int):
        ended = max(ended, meta["ended_at_ms"]) if ended else meta["ended_at_ms"]

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "session_id": directory.name,
        "port": meta.get("port"),
        "started_at": _iso(started) if started else None,
        "ended_at": _iso(ended) if ended else None,
        "duration_ms": (ended - started) if started and ended else 0,
        "event_count": len(events),
        "counts": dict(sorted(counts.items())),
        "pages": list(pages.values()),
        "checkpoints": checkpoints,
        "files": [],
    }
    return manifest


def write_reports(session_dir: str | Path, meta: dict | None = None, lang: str | None = None) -> dict:
    """生成 manifest.json、timeline.md、timeline.html；返回清单。"""
    directory = Path(session_dir)
    manifest = build_manifest(directory, meta)
    events = read_events(directory)
    # 先写时间线，再算指纹——这样时间线自己也在清单的保护范围内
    (directory / "timeline.md").write_text(
        render_markdown(manifest, events, lang), encoding="utf-8"
    )
    (directory / "timeline.html").write_text(
        render_html(manifest, events, lang), encoding="utf-8"
    )
    manifest["files"] = [
        {"path": str(path.relative_to(directory)), "bytes": path.stat().st_size, "sha256": _sha256(path)}
        for path in sorted(directory.rglob("*"))
        if path.is_file() and path.name != MANIFEST_FILE
    ]
    (directory / MANIFEST_FILE).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def verify_manifest(session_dir: str | Path) -> dict:
    """核对清单里的指纹：文件被改动或缺失会被指出来。"""
    directory = Path(session_dir)
    path = directory / MANIFEST_FILE
    if not path.is_file():
        return {"ok": False, "problems": [f"缺少 {MANIFEST_FILE}（可用 jweaver report <目录> 重新生成）"]}
    manifest = json.loads(path.read_text(encoding="utf-8"))
    problems = []
    for entry in manifest.get("files", []):
        target = directory / entry["path"]
        if not target.is_file():
            problems.append(f"文件缺失：{entry['path']}")
        elif _sha256(target) != entry["sha256"]:
            problems.append(f"内容被改动：{entry['path']}")
    return {"ok": not problems, "problems": problems, "checked": len(manifest.get("files", []))}


# ---------------------------------------------------------------------------
# 时间线渲染
# ---------------------------------------------------------------------------

_HIDDEN = {"page_leave"}   # 纯技术标记，时间线里不展示


def _md(text: object) -> str:
    """Markdown 单元格转义：网页文案是不可信内容，尖括号必须转义，竖线不能破坏表格。"""
    return html.escape(str(text), quote=False).replace("|", "\\|").replace("\n", " ")


def _base(events: list[dict]) -> int:
    return next((e["t"] for e in events if isinstance(e.get("t"), int)), 0)


def _rows(events: list[dict], lang: str | None) -> list[tuple]:
    base = _base(events)
    rows = []
    for event in events:
        kind = event.get("type", "")
        if kind in _HIDDEN:
            continue
        action, detail = summarize(event, lang)
        rows.append(
            (event.get("seq", ""), fmt_elapsed(event.get("t", base) - base), event.get("page", ""), kind, action, detail)
        )
    return rows


def render_markdown(manifest: dict, events: list[dict], lang: str | None = None) -> str:
    t = labels(lang)
    base = _base(events)
    lines = [f"# {t['title']} — {manifest['session_id']}", ""]
    lines.append(
        f"- {t['when']}：{manifest.get('started_at') or '-'} ~ {manifest.get('ended_at') or '-'}"
        f"（{t['elapsed']} {fmt_elapsed(manifest.get('duration_ms', 0))}）"
    )
    lines.append(
        f"- {t['pages']}：{len(manifest.get('pages', []))}　{t['events']}：{manifest.get('event_count', 0)}"
        f"　{t['checkpoints']}：{len(manifest.get('checkpoints', []))}"
    )
    if manifest.get("port"):
        lines.append(f"- {t['port']}：{manifest['port']}")
    lines.append("")
    checkpoints = manifest.get("checkpoints", [])
    if checkpoints:
        lines += [f"## {t['checkpoints']}", "", f"| # | {t['elapsed']} | {t['node']} | {t['pages']} | {t['screenshot']} |", "|---|---|---|---|---|"]
        for cp in checkpoints:
            shot = cp.get("screenshot") or ""
            rel = shot.split(f"{manifest['session_id']}/", 1)[-1] if "/" in shot else shot
            link = f"[{Path(shot).name}]({rel})" if shot else "-"
            lines.append(
                f"| {cp['index']} | {fmt_elapsed((cp.get('t') or 0) - base)} "
                f"| {_md(cp.get('label', ''))} | {_md(cp.get('page', ''))} | {link} |"
            )
        lines.append("")
    lines += [f"## {t['steps']}", ""]
    rows = _rows(events, lang)
    if not rows:
        lines += [t["empty"], ""]
        return "\n".join(lines)
    lines += ["| # | " + t["elapsed"] + f" | {t['pages']} | {t['action']} | {t['detail']} |", "|---|---|---|---|---|"]
    for seq, elapsed, page, _kind, action, detail in rows:
        lines.append(f"| {seq} | {elapsed} | {_md(page)} | {_md(action)} | {_md(detail)} |")
    return "\n".join(lines) + "\n"


_CSS = (
    "body{font:14px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;color:#1f2329;"
    "margin:0;background:#f5f6f8}main{max-width:1080px;margin:0 auto;padding:24px}"
    "h1{font-size:20px;margin:0 0 4px}.meta{color:#646a73;margin-bottom:20px}"
    "h2{font-size:16px;margin:24px 0 8px}table{width:100%;border-collapse:collapse;background:#fff;"
    "border-radius:8px;overflow:hidden}th,td{padding:7px 10px;border-bottom:1px solid #eceef1;text-align:left;"
    "vertical-align:top}th{background:#f0f2f5;font-weight:600;font-size:13px}td.n{color:#8f959e;"
    "font-variant-numeric:tabular-nums;white-space:nowrap}.shots{display:grid;grid-template-columns:"
    "repeat(auto-fill,minmax(240px,1fr));gap:12px}.shot{background:#fff;border-radius:8px;padding:8px}"
    ".shot img{width:100%;border:1px solid #eceef1;border-radius:4px;display:block}"
    ".shot div{font-size:13px;margin-top:6px;word-break:break-all}code{font-size:12px;"
    "background:#f0f2f5;padding:1px 4px;border-radius:3px}"
)


def render_html(manifest: dict, events: list[dict], lang: str | None = None) -> str:
    t = labels(lang)
    e = html.escape
    out = [
        "<!doctype html><html><head><meta charset=\"utf-8\">",
        f"<title>{e(manifest['session_id'])}</title><style>{_CSS}</style></head><body><main>",
        f"<h1>{e(t['title'])} — {e(manifest['session_id'])}</h1>",
        "<div class=\"meta\">"
        f"{e(t['when'])} {e(str(manifest.get('started_at') or '-'))} ~ {e(str(manifest.get('ended_at') or '-'))}"
        f" · {e(fmt_elapsed(manifest.get('duration_ms', 0)))}"
        f" · {e(t['pages'])} {len(manifest.get('pages', []))} · {e(t['events'])} {manifest.get('event_count', 0)}"
        f" · {e(t['checkpoints'])} {len(manifest.get('checkpoints', []))}</div>",
    ]
    checkpoints = manifest.get("checkpoints", [])
    if checkpoints:
        out.append(f"<h2>{e(t['checkpoints'])}</h2><div class=\"shots\">")
        for cp in checkpoints:
            shot = cp.get("screenshot") or ""
            src = shot.split(f"{manifest['session_id']}/", 1)[-1] if "/" in shot else shot
            img = f"<a href=\"{e(src)}\"><img src=\"{e(src)}\" alt=\"{e(cp.get('label', ''))}\"></a>" if src else ""
            out.append(
                f"<div class=\"shot\">{img}<div><b>#{cp['index']} {e(str(cp.get('label', '')))}</b><br>"
                f"<span class=\"n\">{e(str(cp.get('page', '')))} · {e(str(cp.get('url', '')))}</span></div></div>"
            )
        out.append("</div>")
    out.append(f"<h2>{e(t['steps'])}</h2><table><tr><th>#</th><th>{e(t['elapsed'])}</th><th>{e(t['pages'])}</th>"
               f"<th>{e(t['action'])}</th><th>{e(t['detail'])}</th></tr>")
    rows = _rows(events, lang)
    if not rows:
        out.append(f"<tr><td colspan=\"5\">{e(t['empty'])}</td></tr>")
    for seq, elapsed, page, _kind, action, detail in rows:
        out.append(
            f"<tr><td class=\"n\">{e(str(seq))}</td><td class=\"n\">{e(elapsed)}</td><td>{e(str(page))}</td>"
            f"<td>{e(action)}</td><td>{e(str(detail))}</td></tr>"
        )
    out.append("</table></main></body></html>")
    return "\n".join(out)


__all__ = [
    "EVENTS_FILE",
    "MANIFEST_FILE",
    "SCHEMA_VERSION",
    "build_manifest",
    "fmt_clock",
    "fmt_elapsed",
    "labels",
    "read_events",
    "render_html",
    "render_markdown",
    "summarize",
    "verify_manifest",
    "write_reports",
]
