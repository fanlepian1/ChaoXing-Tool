"""Actions 预留时间给题库回写。本地运行默认没有截止时间。"""

import os
import time


class PauseForResume(Exception):
    """还有任务待处理，本轮到达截止时间。"""


def checkpoint() -> None:
    deadline = os.environ.get("CHAOXING_STOP_AT")
    if deadline and time.time() >= int(deadline):
        raise PauseForResume
