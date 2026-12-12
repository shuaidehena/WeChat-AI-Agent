"""One operation at a time, isolated from the Tk UI thread."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

from desktop.data import ROOT, read_env, effective_environment

PREFIX = "@@DESKTOP@@"


class TaskManager:
    def __init__(self, root_dir=ROOT):
        self.root_dir = Path(root_dir)
        self._command_lock = threading.Lock()
        self.events = queue.Queue()
        self.process = None
        self.stopping = False
        self.secrets = []

    @property
    def busy(self):
        # Stay busy until the UI has consumed the exit event.
        return self.process is not None

    def start(self, operation: str, **options):
        if self.busy:
            raise RuntimeError("请先停止或等待当前任务完成")
        executable = Path(sys.executable)
        if executable.name.lower() == "pythonw.exe":
            executable = executable.with_name("python.exe")
        env = {**read_env(self.root_dir / ".env"), **effective_environment()}
        values = env
        self.secrets = [value for key, value in values.items()
                        if ("API_KEY" in key or "TOKEN" in key) and value]
        env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
                   WECHAT_SHOW_CONTENT="0", WECHAT_SAVE_DEBUG_PROMPT="0",
                   WECHAT_DESKTOP_ROOT=str(self.root_dir))
        self.process = subprocess.Popen(
            [str(executable), "-u", "-m", "desktop.worker"], cwd=ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.stopping = False
        self.process.stdin.write(json.dumps({"operation": operation, **options}, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        threading.Thread(target=self._read, args=(self.process,), daemon=True).start()

    def _read(self, process):
        for line in process.stdout:
            line = line.rstrip()
            for secret in self.secrets:
                line = line.replace(secret, "[已隐藏]")
            if line.startswith(PREFIX):
                try:
                    self.events.put(("event", json.loads(line[len(PREFIX):])))
                    continue
                except ValueError:
                    pass
            self.events.put(("log", line))
        code = process.wait()
        self.events.put(("exit", code))

    def stop(self):
        if self.process and self.process.poll() is None and not self.stopping:
            self.stopping = True
            try:
                self.send_command("stop")
            except (BrokenPipeError, OSError, RuntimeError):
                pass

    def send_command(self, cmd: str):
        if not isinstance(cmd, str) or "\n" in cmd or "\r" in cmd:
            raise ValueError("控制命令必须是单行文本")
        with self._command_lock:
            if not self.process or self.process.poll() is not None:
                raise RuntimeError("任务未运行")
            self.process.stdin.write(cmd + "\n")
            self.process.stdin.flush()

    def force_stop(self):
        if self.process and self.process.poll() is None:
            self.stopping = True
            self.process.kill()

    def release(self):
        if self.process:
            for stream in (self.process.stdin, self.process.stdout):
                stream.close()
        self.process = None


class MultiTaskHub:
    """Independent subprocess slots; one consumer owns each event queue."""
    SLOTS = ("agent", "job", "draft")

    def __init__(self, root_dir=ROOT):
        self.slots = {name: TaskManager(root_dir) for name in self.SLOTS}
        self._lock = threading.RLock()

    def __getitem__(self, slot):
        if slot not in self.slots:
            raise ValueError("无效任务槽位")
        return self.slots[slot]

    def start(self, slot, operation, **options):
        with self._lock:
            return self[slot].start(operation, **options)

    def send_command(self, cmd, slot="agent"):
        return self[slot].send_command(cmd)

    def stop(self, slot, force=False):
        return self[slot].force_stop() if force else self[slot].stop()

    def close(self):
        for manager in self.slots.values():
            manager.stop()
        for manager in self.slots.values():
            if manager.process:
                try:
                    manager.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    manager.force_stop()
                    manager.process.wait(timeout=2)
                manager.release()
