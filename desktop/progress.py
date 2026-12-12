"""Profile stages, timings, and a deadline check before accepting model output."""
import time

MODEL_WAIT_SECONDS = 30


class ProfileDeadlineError(RuntimeError):
    pass


class ProfileProgress:
    def __init__(self, emit, clock=time.monotonic, timing_kind="profile_timing", model_limit=MODEL_WAIT_SECONDS):
        self.emit, self.clock = emit, clock
        self.model_limit = model_limit
        self.timing_kind = timing_kind
        self.started = clock()
        self.stage_started = self.started
        self.stage = self.text = None
        self.timings = []

    def __call__(self, stage, text):
        now = self.clock()
        if self.stage:
            duration = now - self.stage_started
            if self.stage == "model" and duration > self.model_limit:
                raise ProfileDeadlineError(f"单批画像请求超过 {self.model_limit} 秒，已终止，原有画像未覆盖")
            record = {"stage": self.stage, "text": self.text, "seconds": round(duration, 3)}
            self.timings.append(record)
            self.emit("stage_done", **record)
        self.stage, self.text, self.stage_started = stage, text, now
        self.emit("stage", stage=stage, text=text, elapsed=round(now - self.started, 3),
                  limit_seconds=self.model_limit if stage == "model" else None)

    def finish(self, text="画像处理完成"):
        self("complete", text)
        self.emit(self.timing_kind, stages=self.timings, seconds=round(self.clock() - self.started, 3))


TaskProgress = ProfileProgress
