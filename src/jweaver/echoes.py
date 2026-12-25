from __future__ import annotations

_CLICK_WINDOW_MS = 2_000
_CHECKED = "checked"
_SELECTED = "selectedText"
_FILES = "files"


def _element(event: dict) -> dict:
    el = event.get("el")
    return el if isinstance(el, dict) else {}


def _scope(event: dict) -> tuple:
    page = str(event.get("page") or "")
    frame = event.get("frame")
    if isinstance(frame, dict):
        return (page, str(frame.get("name") or ""), str(frame.get("url") or ""))
    return (page,)


def _text(value: object) -> str:
    return " ".join(str(value or "").split())


def _element_key(event: dict) -> tuple:
    el = _element(event)
    scope = _scope(event)
    tag = str(el.get("tag") or "")
    for attr in ("id", "css", "path"):
        value = el.get(attr)
        if value:
            return (scope, tag, attr, str(value))
    rect = el.get("rect") if isinstance(el.get("rect"), dict) else {}
    return (
        scope,
        tag,
        str(el.get("name") or ""),
        str(el.get("type") or ""),
        rect.get("x"),
        rect.get("y"),
        rect.get("width"),
        rect.get("height"),
    )


def _control_keys(event: dict) -> set[tuple]:
    el = _element(event)
    scope = _scope(event)
    keys = {(scope, "element", _element_key(event))}
    if el.get("id"):
        keys.add((scope, "id", str(el["id"])))
    label = _text(el.get("label"))
    if label:
        keys.add((scope, "label", label))
    return keys


def _click_keys(event: dict) -> set[tuple]:
    el = _element(event)
    scope = _scope(event)
    tag = str(el.get("tag") or "")
    if tag == "label":
        keys = set()
        attrs = el.get("attrs") if isinstance(el.get("attrs"), dict) else {}
        if attrs.get("for"):
            keys.add((scope, "id", str(attrs["for"])))
        text = _text(el.get("text"))
        if text:
            keys.add((scope, "label", text))
        return keys
    if tag in ("input", "select", "textarea"):
        return _control_keys(event)
    return set()


def _click_kind(event: dict) -> str:
    return "label" if _element(event).get("tag") == "label" else "control"


def _is_duplicate_click(previous: dict, event: dict) -> bool:
    if _click_kind(previous["event"]) != _click_kind(event):
        return True
    return _element(event).get("tag") == "select"


def _within(previous: dict, event: dict, limit_ms: int) -> bool:
    start = previous["event"].get("t")
    end = event.get("t")
    if not isinstance(start, int) or not isinstance(end, int):
        return True
    return 0 <= end - start <= limit_ms


def _value(event: dict) -> tuple[str, bool]:
    return str(event.get("value", "")), bool(event.get("masked"))


def _is_text_input(event: dict) -> bool:
    el = _element(event)
    tag = str(el.get("tag") or "")
    type_ = str(el.get("type") or "").lower()
    return tag != "select" and type_ not in ("checkbox", "radio", "file")


def _is_select(event: dict) -> bool:
    return _element(event).get("tag") == "select"


def _match(pending: dict[tuple, dict], keys: set[tuple], allow_label: bool) -> dict | None:
    for key in keys:
        if key[1] in ("id", "element") and key in pending:
            return pending[key]
    if allow_label:
        for key in keys:
            if key[1] == "label" and key in pending:
                return pending[key]
    return None


def find_echoes(events: list[dict]) -> dict[int, str]:
    """Map event seq to the reason it repeats a prior user action.

    Echo events stay in events.jsonl and keep their evidence. Script generation
    skips them so one user action becomes one replay step.
    """
    echoes: dict[int, str] = {}
    last_values: dict[tuple, tuple[str, bool]] = {}
    pending: dict[tuple, dict] = {}

    def remember(event: dict) -> None:
        entry = {"event": event}
        for key in _click_keys(event):
            pending[key] = entry

    def forget() -> None:
        pending.clear()

    def mark(event: dict, reason: str) -> None:
        seq = event.get("seq")
        if isinstance(seq, int):
            echoes[seq] = reason

    for event in events:
        kind = str(event.get("type") or "")
        if kind == "click":
            keys = _click_keys(event)
            if not keys:
                forget()
                continue
            previous = _match(pending, keys, True)
            if previous is not None:
                if _is_duplicate_click(previous, event) and _within(previous, event, _CLICK_WINDOW_MS):
                    mark(event, "同一次点击")
                    for key in keys:
                        if key[1] in ("id", "element"):
                            pending[key] = previous
                    continue
            forget()
            remember(event)
            continue
        if kind == "input":
            forget()
            if _is_text_input(event):
                last_values[_element_key(event)] = _value(event)
            continue
        if kind == "change":
            if event.get(_CHECKED) is not None:
                keys = _control_keys(event)
                previous = _match(pending, keys, not any(key[1] == "id" for key in keys))
                if previous is not None:
                    if _within(previous, event, _CLICK_WINDOW_MS):
                        mark(event, "同一次点击")
                forget()
                continue
            if _is_select(event) or _SELECTED in event:
                keys = _control_keys(event)
                previous = _match(pending, keys, not any(key[1] == "id" for key in keys))
                if previous is not None:
                    mark(previous["event"], "同一次选择")
                forget()
                continue
            if _FILES in event:
                forget()
                continue
            key = _element_key(event)
            value = _value(event)
            if last_values.get(key) == value:
                mark(event, "同一次输入")
            else:
                last_values[key] = value
            forget()
            continue
        forget()

    return echoes


__all__ = ["find_echoes"]
