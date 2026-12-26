import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from jweaver.recorder_js import RECORDER_JS, RESIDENT_JS


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 做语法检查")
def test_recorder_js_is_valid_javascript(tmp_path: Path) -> None:
    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 做语法检查")
def test_resident_js_is_valid_javascript(tmp_path: Path) -> None:
    script = tmp_path / "resident.js"
    script.write_text(RESIDENT_JS, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_recorder_never_writes_to_site_storage() -> None:
    lowered = RECORDER_JS.lower()
    assert "localstorage" not in lowered
    assert "sessionstorage" not in lowered
    assert "document.cookie" not in lowered
    assert "__jweaverReport" in RECORDER_JS


def test_recorder_masks_passwords_and_offers_teardown() -> None:
    assert "type || '').toLowerCase() === 'password'" in RECORDER_JS
    assert "data-jweaver-sensitive" in RECORDER_JS
    assert "J.stop = function" in RECORDER_JS
    assert "J.setUiVisible" in RECORDER_JS
    assert "a.name === 'value') continue" in RECORDER_JS
    assert RECORDER_JS.lstrip().startswith("(() => {")
    assert sys.version_info >= (3, 11)


def test_resident_never_writes_to_site_storage() -> None:
    lowered = RESIDENT_JS.lower()
    assert "localstorage" not in lowered
    assert "sessionstorage" not in lowered
    assert "document.cookie" not in lowered


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 跑界面测试")
def test_checkpoint_button_click_sends_checkpoint_and_hides_ui(tmp_path: Path) -> None:
    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    harness = Path(__file__).with_name("recorder_ui_test.js")
    result = subprocess.run(["node", str(harness), str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CHECKPOINT_OK" in result.stdout
    assert "NO_CLICK_EVENT" in result.stdout
    assert "UI_HIDDEN" in result.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 跑界面测试")
def test_resident_buttons_send_commands_and_stay_out_of_events(tmp_path: Path) -> None:
    script = tmp_path / "recorder.js"
    script.write_text(RECORDER_JS, encoding="utf-8")
    resident = tmp_path / "resident.js"
    resident.write_text(RESIDENT_JS, encoding="utf-8")
    harness = Path(__file__).with_name("recorder_ui_test.js")
    result = subprocess.run(
        ["node", str(harness), str(script), str(resident)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for marker in ("IDLE_START_OK", "STOP_OK", "GENERATE_OK", "UI_CLICKS_NOT_RECORDED"):
        assert marker in result.stdout
