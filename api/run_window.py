"""Actions 预留时间给题库回写。本地运行默认没有截止时间。"""

import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event

_stop_signal: ContextVar[Event | None] = ContextVar("course_stop", default=None)


class WorkerStopped(Exception):
    """同一课程中其他线程已请求停止。"""


@contextmanager
def stop_on(signal: Event):
    token = _stop_signal.set(signal)
    try:
        yield
    finally:
        _stop_signal.reset(token)



class PauseForResume(Exception):
    """还有任务待处理，本轮到达截止时间。"""


def checkpoint() -> None:
    signal = _stop_signal.get()
    if signal is not None and signal.is_set():
        raise WorkerStopped
    deadline = os.environ.get("CHAOXING_STOP_AT")
    if deadline and time.time() >= int(deadline):
        raise PauseForResume
