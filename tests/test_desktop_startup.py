"""Real Windows worker startup, with its live control pipe kept open."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("module", ["numpy", "tools.history_collector"])
def test_live_stop_monitor_does_not_block_native_import(module):
    code = '''
import faulthandler
faulthandler.dump_traceback_later(6, exit=True)
import desktop.worker as worker
def run(request):
    __import__(request['module'])
    print('IMPORT_READY',flush=True)
worker.run=run
worker.main()
faulthandler.cancel_dump_traceback_later()
'''
    process = subprocess.Popen([sys.executable, "-u", "-c", code],
        cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    try:
        process.stdin.write(json.dumps({"module": module}) + "\n")
        process.stdin.flush()
        # Keep stdin open as in the GUI; communicate(input=...) closes it and
        # would fail to reproduce the original blocked-reader bug.
        process.wait(timeout=8)
        stdout, stderr = process.stdout.read(), process.stderr.read()
        assert process.returncode == 0 and "IMPORT_READY" in stdout, stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()


def test_named_contact_import_skips_screen_and_ocr_dependencies():
    code = '''
import sys
import tools.history_collector
for name in ('numpy','pywinauto','pyautogui','rapidocr_onnxruntime'):
    assert name not in sys.modules, name
'''
    result = subprocess.run([sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=8)
    assert result.returncode == 0, result.stderr


def test_control_lines_retains_commands_in_same_packet():
    from desktop.control import control_lines
    assert list(control_lines(io.StringIO('request\nstop\n'))) == ['request\n', 'stop\n']
