"""注入脚本的质量底线：语法正确、不往网站存储里写东西、关键机制都在。"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from jweaver.recorder_js import RECORDER_JS


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 做语法检查")
def test_recorder_js_is_valid_javascript(tmp_path: Path) -> None:
    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_recorder_never_writes_to_site_storage() -> None:
    """录制内容只能回到 jweaver；网站自己的脚本读不到。"""
    lowered = RECORDER_JS.lower()
    assert "localstorage" not in lowered
    assert "sessionstorage" not in lowered
    assert "document.cookie" not in lowered
    assert "__jweaverReport" in RECORDER_JS


def test_recorder_masks_passwords_and_offers_teardown() -> None:
    assert "type || '').toLowerCase() === 'password'" in RECORDER_JS
    assert "data-jweaver-sensitive" in RECORDER_JS
    assert "J.stop = function" in RECORDER_JS          # 可完整卸载
    assert "J.setIndicator" in RECORDER_JS              # 截图时能暂时藏起角标
    assert "a.name === 'value') continue" in RECORDER_JS  # 属性表里不泄露表单值
    assert RECORDER_JS.lstrip().startswith("(() => {")  # 不污染全局，只留一个 window.__jweaver
    assert sys.version_info >= (3, 11)
