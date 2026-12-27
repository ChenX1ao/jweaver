from __future__ import annotations

import re

LINE_MIN = 2
LINE_MAX = 40
MAX_LINES = 80

VISIBLE_LINES_JS = r"""
() => {
  const ui = document.getElementById('__jweaver_ui');
  const previous = ui ? ui.style.display : '';
  if (ui) ui.style.display = 'none';
  try {
    const body = document.body;
    const raw = body ? body.innerText : '';
    const seen = new Set();
    const lines = [];
    for (const item of raw.split('\n')) {
      const line = item.trim();
      if (line.length < 2 || line.length > 40 || seen.has(line)) continue;
      seen.add(line);
      lines.push(line);
      if (lines.length >= 80) break;
    }
    return lines;
  } finally {
    if (ui) ui.style.display = previous;
  }
}
"""

_WORD_TEXT = re.compile(r"[^\W\d_]", re.UNICODE)
_DATE_TEXT = re.compile(
    r"\d{1,4}\s*[年./-]\s*\d{1,2}\s*[月./-]\s*\d{1,2}日?"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*日"
    r"|\d{1,2}\s*[:：]\s*\d{2}"
)
_NUMBER_TEXT = re.compile(r"[\d\s.,:%+\-]+")
_DIGITS = re.compile(r"\d")


def visible_lines(text: str) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not LINE_MIN <= len(line) <= LINE_MAX or line in seen:
            continue
        seen.add(line)
        lines.append(line)
        if len(lines) >= MAX_LINES:
            break
    return lines


def is_volatile_text(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return True
    if _NUMBER_TEXT.fullmatch(value):
        return True
    if len(_DIGITS.findall(value)) >= 3:
        return True
    return bool(_DATE_TEXT.search(value))


def is_key_text(text: str) -> bool:
    value = str(text or "").strip()
    return (
        LINE_MIN <= len(value) <= LINE_MAX
        and not is_volatile_text(value)
        and bool(_WORD_TEXT.search(value))
    )


__all__ = [
    "LINE_MAX",
    "LINE_MIN",
    "MAX_LINES",
    "VISIBLE_LINES_JS",
    "is_key_text",
    "is_volatile_text",
    "visible_lines",
]
