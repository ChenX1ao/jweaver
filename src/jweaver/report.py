from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

from .echoes import find_echoes
from .locators import element_name, unstable_clicks

EVENTS_FILE = "events.jsonl"
MANIFEST_FILE = "manifest.json"
SCHEMA_VERSION = 2
_ELLIPSIS = "..."
UNSTABLE_NOTE = "定位不稳，靠临时浮层或页面位置查找"

_FORM_ROLES = {"textbox", "searchbox", "combobox", "listbox", "checkbox", "radio", "slider", "spinbutton"}
_ROLE_NAMES = {
    "textbox": "输入框",
    "searchbox": "搜索框",
    "combobox": "下拉框",
    "listbox": "列表框",
    "checkbox": "复选框",
    "radio": "单选框",
    "slider": "滑块",
    "spinbutton": "数字输入框",
}


def read_events(session_dir: str | Path) -> list[dict]:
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
    evidence: dict[int, dict] = {}
    evidence_path = Path(session_dir) / "evidence.jsonl"
    if evidence_path.is_file():
        with open(evidence_path, encoding="utf-8") as f:
            for line in f:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and isinstance(item.get("seq"), int):
                    evidence[item["seq"]] = item
    for event in events:
        extra = evidence.get(event.get("seq"))
        if extra:
            event["screenshot"] = extra.get("screenshot", "")
            event["dom"] = extra.get("dom", "")
    return events


def _target(el: dict | None, owner: dict | None = None, icon_fallback: bool = False) -> str:
    if not isinstance(el, dict):
        return ""
    role = el.get("role") or ""
    name = element_name(el, owner if isinstance(owner, dict) else None)
    if name:
        return f"{_ROLE_NAMES.get(role, role)}「{name}」" if role in _FORM_ROLES else name
    if icon_fallback:
        return "图标按钮"
    if role:
        return role
    for key in ("placeholder", "css", "path"):
        if el.get(key):
            return str(el[key])
    return el.get("tag") or ""


def summarize(event: dict) -> tuple[str, str]:
    kind = event.get("type", "")
    el = event.get("el")
    name = _target(el, event.get("owner"), kind in ("click", "contextmenu"))
    url = event.get("url") or event.get("href") or ""
    short = url if len(url) <= 90 else url[:87] + _ELLIPSIS

    if kind in ("click", "contextmenu"):
        extra = f" x{event['clicks']}" if event.get("clicks", 1) > 1 else ""
        return ("点击" if kind == "click" else "右键点击"), f"{name}{extra}"
    if kind == "input":
        where = name or el.get("css", "") if isinstance(el, dict) else ""
        if event.get("masked"):
            return "输入", f"{where}（已打码）"
        return "输入", f"{where} = {json.dumps(event.get('value', ''), ensure_ascii=False)}"
    if kind == "change":
        if event.get("checked") is not None:
            return "改动", f"{name} → {'勾选' if event.get('checked') else '取消勾选'}"
        if event.get("selectedText"):
            return "选择", f"{name} → {event['selectedText']}"
        if event.get("files"):
            return "选择文件", ", ".join(event["files"])
        return "改动", f"{name} = {json.dumps(event.get('value', ''), ensure_ascii=False)}"
    if kind in ("enter", "escape"):
        return ("按回车" if kind == "enter" else "按 Esc"), name
    if kind == "submit":
        return "提交表单", event.get("action") or name
    if kind == "paste":
        return "粘贴", f"{name} ← {event.get('chars', 0)} 字符"
    if kind == "scroll":
        return "滚动到", f"y={event.get('y', 0)} x={event.get('x', 0)}"
    if kind == "popup":
        return "弹出新窗口", short
    if kind == "dialog_open":
        return f"弹出提示框（{event.get('dialogType', '')}）", event.get("message", "")
    if kind == "dialog_close":
        return "用户选择", "确定" if event.get("accepted") else "取消"
    if kind == "page_open":
        return "新标签页", short
    if kind == "page_close":
        return "标签页关闭", ""
    if kind == "page_enter":
        return ("进入页面" if event.get("top", True) else "进入内嵌框架"), f"{event.get('title') or ''} {short}".strip()
    if kind == "navigation":
        return "跳转", short
    if kind == "session_start":
        return "开始录制", f"调试端口 {event.get('port', '')}".strip()
    if kind == "session_end":
        return "结束录制", ""
    if kind == "checkpoint":
        note = event.get("note") or ""
        return "关键节点", (event.get("label") or "") + (f" — {note}" if note else "")
    return kind, short


def fmt_clock(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S")


def fmt_elapsed(ms: int) -> str:
    seconds = max(0, ms) // 1000
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


def build_manifest(session_dir: str | Path, meta: dict | None = None) -> dict:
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

    return {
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
    }


def write_reports(session_dir: str | Path, meta: dict | None = None) -> dict:
    directory = Path(session_dir)
    manifest = build_manifest(directory, meta)
    events = read_events(directory)
    (directory / "timeline.md").write_text(render_markdown(manifest, events), encoding="utf-8")
    (directory / "timeline.html").write_text(render_html(manifest, events), encoding="utf-8")
    (directory / MANIFEST_FILE).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


_HIDDEN = {"page_leave", "pointer_trace"}


def _md(text: object) -> str:
    return html.escape(str(text), quote=False).replace("|", "\\|").replace("\n", " ")


def _base(events: list[dict]) -> int:
    return next((e["t"] for e in events if isinstance(e.get("t"), int)), 0)


def _rel(path: str, session_id: str) -> str:
    if not path:
        return ""
    return path.split(f"{session_id}/", 1)[-1] if "/" in path else path


def _rows(events: list[dict], session_id: str) -> list[tuple]:
    base = _base(events)
    echoes = find_echoes(events)
    unstable = unstable_clicks(events)
    rows = []
    for event in events:
        kind = event.get("type", "")
        if kind in _HIDDEN:
            continue
        action, detail = summarize(event)
        seq = event.get("seq", "")
        note = echoes.get(seq, "") if isinstance(seq, int) else ""
        if not note and seq in unstable:
            note = UNSTABLE_NOTE
        rows.append(
            (
                seq,
                fmt_elapsed(event.get("t", base) - base),
                event.get("page", ""),
                kind,
                action,
                detail,
                note,
                _rel(event.get("screenshot") or "", session_id),
                _rel(event.get("dom") or "", session_id),
            )
        )
    return rows


def _evidence_md(shot: str, dom: str) -> str:
    links = []
    if shot:
        links.append(f"[截图]({shot})")
    if dom:
        links.append(f"[DOM]({dom})")
    return " ".join(links) or "-"


def render_markdown(manifest: dict, events: list[dict]) -> str:
    session_id = manifest["session_id"]
    lines = [
        f"# 录制时间线 — {session_id}",
        "",
        f"- 时间：{manifest.get('started_at') or '-'} ~ {manifest.get('ended_at') or '-'}"
        f"（用时 {fmt_elapsed(manifest.get('duration_ms', 0))}）",
        f"- 标签页：{len(manifest.get('pages', []))}　事件：{manifest.get('event_count', 0)}"
        f"　关键节点：{len(manifest.get('checkpoints', []))}",
    ]
    if manifest.get("port"):
        lines.append(f"- 调试端口：{manifest['port']}")
    lines.append("")
    checkpoints = manifest.get("checkpoints", [])
    if checkpoints:
        lines += ["## 关键节点", "", "| # | 时间 | 节点 | 标签页 | 截图 |", "|---|---|---|---|---|"]
        base = _base(events)
        for cp in checkpoints:
            shot = cp.get("screenshot") or ""
            rel = _rel(shot, session_id)
            link = f"[{Path(shot).name}]({rel})" if rel else "-"
            lines.append(
                f"| {cp['index']} | {fmt_elapsed((cp.get('t') or 0) - base)} "
                f"| {_md(cp.get('label', ''))} | {_md(cp.get('page', ''))} | {link} |"
            )
        lines.append("")
    lines += ["## 操作明细", ""]
    rows = _rows(events, session_id)
    if not rows:
        lines += ["这次录制没有记录到任何操作。", ""]
        return "\n".join(lines)
    has_notes = any(row[6] for row in rows)
    if has_notes:
        lines += [
            "备注里标了「同一次输入/点击/选择」的事件，是浏览器随同一次用户操作自动触发的；"
            "原始事件、截图和 DOM 都保留，生成脚本时跳过。"
            f"标了「{UNSTABLE_NOTE}」的点击只能靠临时浮层（tooltip、弹层等）或页面位置查找，浮层消失或页面结构一变就失效，"
            "`jw generate` 会把它们列在 `unstable_steps` 里。",
            "",
        ]
    if has_notes:
        lines += [
            "| # | 时间 | 标签页 | 操作 | 详情 | 备注 | 证据 |",
            "|---|---|---|---|---|---|---|",
        ]
    else:
        lines += [
            "| # | 时间 | 标签页 | 操作 | 详情 | 证据 |",
            "|---|---|---|---|---|---|",
        ]
    for seq, elapsed, page, _kind, action, detail, note, shot, dom in rows:
        if has_notes:
            lines.append(
                f"| {seq} | {elapsed} | {_md(page)} | {_md(action)} | {_md(detail)} | "
                f"{_md(note or '-')} | {_evidence_md(shot, dom)} |"
            )
        else:
            lines.append(
                f"| {seq} | {elapsed} | {_md(page)} | {_md(action)} | {_md(detail)} | "
                f"{_evidence_md(shot, dom)} |"
            )
    return "\n".join(lines) + "\n"


_CSS = (
    "body{font:14px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;color:#1f2329;"
    "margin:0;background:#f5f6f8}main{max-width:1180px;margin:0 auto;padding:24px}"
    "h1{font-size:20px;margin:0 0 4px}.meta{color:#646a73;margin-bottom:20px}"
    "h2{font-size:16px;margin:24px 0 8px}table{width:100%;border-collapse:collapse;background:#fff;"
    "border-radius:8px;overflow:hidden}th,td{padding:7px 10px;border-bottom:1px solid #eceef1;text-align:left;"
    "vertical-align:top}th{background:#f0f2f5;font-weight:600;font-size:13px}td.n{color:#8f959e;"
    "font-variant-numeric:tabular-nums;white-space:nowrap}.shots{display:grid;grid-template-columns:"
    "repeat(auto-fill,minmax(240px,1fr));gap:12px}.shot{background:#fff;border-radius:8px;padding:8px}"
    ".shot img{width:100%;border:1px solid #eceef1;border-radius:4px;display:block}"
    ".shot div{font-size:13px;margin-top:6px;word-break:break-all}code{font-size:12px;"
    "background:#f0f2f5;padding:1px 4px;border-radius:3px}a{color:#1f6feb}"
    ".note{color:#8f959e;margin:0 0 8px}.echo td{color:#8f959e}"
    ".unstable td:nth-child(6){color:#cf1322;font-weight:600}"
)


def render_html(manifest: dict, events: list[dict]) -> str:
    session_id = manifest["session_id"]
    e = html.escape
    out = [
        "<!doctype html><html><head><meta charset=\"utf-8\">",
        f"<title>{e(session_id)}</title><style>{_CSS}</style></head><body><main>",
        f"<h1>录制时间线 — {e(session_id)}</h1>",
        "<div class=\"meta\">"
        f"时间 {e(str(manifest.get('started_at') or '-'))} ~ {e(str(manifest.get('ended_at') or '-'))}"
        f" · 用时 {e(fmt_elapsed(manifest.get('duration_ms', 0)))}"
        f" · 标签页 {len(manifest.get('pages', []))} · 事件 {manifest.get('event_count', 0)}"
        f" · 关键节点 {len(manifest.get('checkpoints', []))}</div>",
    ]
    checkpoints = manifest.get("checkpoints", [])
    if checkpoints:
        out.append("<h2>关键节点</h2><div class=\"shots\">")
        for cp in checkpoints:
            shot = cp.get("screenshot") or ""
            src = _rel(shot, session_id)
            img = f"<a href=\"{e(src)}\"><img src=\"{e(src)}\" alt=\"{e(cp.get('label', ''))}\"></a>" if src else ""
            out.append(
                f"<div class=\"shot\">{img}<div><b>#{cp['index']} {e(str(cp.get('label', '')))}</b><br>"
                f"<span class=\"n\">{e(str(cp.get('page', '')))} · {e(str(cp.get('url', '')))}</span></div></div>"
            )
        out.append("</div>")
    rows = _rows(events, session_id)
    out.append("<h2>操作明细</h2>")
    has_notes = any(row[6] for row in rows)
    if has_notes:
        out.append(
            "<p class=\"note\">备注里标了「同一次输入/点击/选择」的事件，是浏览器随同一次用户操作自动触发的；"
            "原始事件、截图和 DOM 都保留，生成脚本时跳过。"
            f"标了「{UNSTABLE_NOTE}」的点击只能靠临时浮层（tooltip、弹层等）或页面位置查找，浮层消失或页面结构一变就失效，"
            "<code>jw generate</code> 会把它们列在 <code>unstable_steps</code> 里。</p>"
        )
    header = "<th>#</th><th>时间</th><th>标签页</th><th>操作</th><th>详情</th>"
    if has_notes:
        header += "<th>备注</th>"
    header += "<th>证据</th>"
    out.append(f"<table><tr>{header}</tr>")
    if not rows:
        out.append(f"<tr><td colspan=\"{7 if has_notes else 6}\">这次录制没有记录到任何操作。</td></tr>")
    for seq, elapsed, page, _kind, action, detail, note, shot, dom in rows:
        links = []
        if shot:
            links.append(f"<a href=\"{e(shot)}\">截图</a>")
        if dom:
            links.append(f"<a href=\"{e(dom)}\">DOM</a>")
        evidence = " ".join(links) or "-"
        row_class = ""
        if note.startswith("同一次"):
            row_class = ' class="echo"'
        elif note:
            row_class = ' class="unstable"'
        note_cell = f"<td>{e(note)}</td>" if has_notes else ""
        out.append(
            f"<tr{row_class}><td class=\"n\">{e(str(seq))}</td><td class=\"n\">{e(elapsed)}</td>"
            f"<td>{e(str(page))}</td><td>{e(action)}</td><td>{e(detail)}</td>"
            f"{note_cell}<td>{evidence}</td></tr>"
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
    "read_events",
    "render_html",
    "render_markdown",
    "summarize",
    "write_reports",
]
