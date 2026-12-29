# -*- coding: utf-8 -*-
import enum
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from requests import RequestException

from api.base import Chaoxing, StudyResult
from api.live import Live
from api.live_process import LiveProcessor
from api.logger import logger
from api.run_report import ChapterReport
from api.run_window import PauseForResume, WorkerStopped, checkpoint, stop_on

from .courses import class_id, stdin_is_interactive


class ChapterResult(enum.Enum):
    SUCCESS = 0
    ERROR = 1
    NOT_OPEN = 2
    PENDING = 3


def process_job(chaoxing: Chaoxing, course: dict, job: dict, job_info: dict, speed: float) -> StudyResult:
    """处理单个任务点"""
    checkpoint()
    if job["type"] == "unsupported":
        return StudyResult.UNCONFIRMED
    # 视频任务
    if job["type"] == "video":
        logger.trace(f"识别到视频任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        # 超星的接口没有返回当前任务是否为Audio音频任务
        video_result = chaoxing.study_video(course, job, job_info, _speed=speed, _type="Video")
        if video_result == StudyResult.TIMEOUT:
            return video_result
        if video_result.is_failure():
            logger.warning("当前任务非视频任务, 正在尝试音频任务解码")
            video_result = chaoxing.study_video(course, job, job_info, _speed=speed, _type="Audio")
        if video_result.is_failure():
            logger.warning(f"出现异常任务 -> 任务章节: {course['title']} 任务ID: {job['jobid']}, 已跳过")
        return video_result
    # 文档任务
    elif job["type"] == "document":
        logger.trace(f"识别到文档任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        return chaoxing.study_document(course, job)
    # 测验任务
    elif job["type"] == "workid":
        logger.trace(f"识别到章节检测任务, 任务章节: {course['title']}")
        return chaoxing.study_work(course, job, job_info)
    # 阅读任务
    elif job["type"] == "read":
        logger.trace(f"识别到阅读任务, 任务章节: {course['title']}")
        return chaoxing.study_read(course, job, job_info)
    # 直播任务
    elif job["type"] == "live":
        logger.trace(f"识别到直播任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        try:
            # 准备直播所需参数
            defaults = {
                "userid": chaoxing.get_uid(),
                "clazzId": course.get("clazzId"),
                "knowledgeid": job_info.get("knowledgeid"),
            }

            # 创建直播对象
            live = Live(attachment=job, defaults=defaults, course_id=course.get("courseId"))

            # process_job 已在章节的线程池内运行，直接调用以便将暂停信号传回队列。
            return StudyResult.SUCCESS if LiveProcessor.run_live(live, speed) else StudyResult.ERROR
        except (PauseForResume, WorkerStopped):
            raise
        except Exception as e:
            logger.error(f"处理直播任务时出错: {str(e)}")
            return StudyResult.ERROR

    logger.error(f"未知任务类型: {job['type']}")
    return StudyResult.ERROR


@dataclass(order=True)
class ChapterTask:
    index: int
    point: dict[str, Any] = field(compare=False)
    result: ChapterResult = field(default=ChapterResult.PENDING, compare=False)
    tries: int = field(default=0, compare=False)
    completed_jobs: set[tuple] = field(default_factory=set, compare=False)


def process_chapter(chaoxing, course, point, speed, completed_jobs=None) -> ChapterResult:
    logger.info("当前章节: {}", point["title"])
    if point["has_finished"]:
        return ChapterResult.SUCCESS
    checkpoint()
    chaoxing.rate_limiter.limit_rate(random_time=True, random_min=0, random_max=0.2)
    jobs, info = chaoxing.get_job_list(course, point)
    if info.get("notOpen"):
        return ChapterResult.NOT_OPEN
    if info.get("error"):
        return ChapterResult.ERROR

    # 只并行不同章节。在当前章内按平台顺序处理，后续任务失败时不重放已成功的任务。
    completed = completed_jobs if completed_jobs is not None else set()
    outcome = ChapterResult.SUCCESS
    for job in jobs:
        context = job.get("_card_info", info)
        identity = job.get("jobid") or job.get("objectid")
        key = (job["type"], identity)
        if identity and key in completed:
            continue
        try:
            result = process_job(chaoxing, course, job, context, speed)
        except RequestException as exc:
            logger.warning("任务点请求失败：{}", type(exc).__name__)
            result = StudyResult.ERROR
        if result in (StudyResult.TIMEOUT, StudyResult.UNCONFIRMED):
            outcome = ChapterResult.PENDING
        elif result.is_success():
            if identity:
                completed.add(key)
        elif outcome is not ChapterResult.PENDING:
            outcome = ChapterResult.ERROR
    return outcome


class JobProcessor:
    """每轮最多同时处理 jobs 个章节。只在整轮结束后重试，给前置章节解锁的机会。"""

    max_tries = 5

    def __init__(self, chaoxing, course, tasks, config):
        self.chaoxing = chaoxing
        self.course = course
        self.tasks = tasks
        self.speed = config.get("speed", 1)
        self.worker_num = max(1, int(config.get("jobs") or 4))
        self.locked_action = config.get("notopen_action", "retry")
        self.failed_tasks = []
        self.stopped = threading.Event()

    def _run_one(self, task):
        if self.stopped.is_set():
            return
        try:
            with stop_on(self.stopped):
                task.result = process_chapter(
                    self.chaoxing, self.course, task.point, self.speed, task.completed_jobs
                )
        except WorkerStopped:
            return
        except RequestException as exc:
            logger.warning("章节请求失败：{}", type(exc).__name__)
            task.result = ChapterResult.ERROR
        except PauseForResume:
            self.stopped.set()
            raise
        except BaseException:
            task.result = ChapterResult.ERROR
            self.stopped.set()
            raise

    def _retry(self, task):
        if task.result == ChapterResult.NOT_OPEN:
            if self.locked_action == "continue":
                return False
            if self.locked_action == "ask" and stdin_is_interactive() and task.tries + 1 < self.max_tries:
                if input(f"{task.point['title']} 未开放，重试？[y/N] ").strip().lower() not in ("y", "yes"):
                    return False
        if task.result not in (ChapterResult.ERROR, ChapterResult.NOT_OPEN):
            return False
        task.tries += 1
        if task.tries >= self.max_tries:
            if task.result == ChapterResult.ERROR:
                self.failed_tasks.append(task)
            logger.warning("章节未完成，已达到尝试上限：{}", task.point["title"])
            return False
        return True

    def run(self):
        pending = self.tasks
        with ThreadPoolExecutor(max_workers=self.worker_num, thread_name_prefix="chapter") as pool:
            while pending:
                futures = []
                try:
                    for task in pending:
                        if self.stopped.is_set():
                            break
                        futures.append(pool.submit(self._run_one, task))
                    for future in as_completed(futures):
                        future.result()
                except BaseException:
                    self.stopped.set()
                    for future in futures:
                        future.cancel()
                    raise
                pending = [task for task in pending if self._retry(task)]
                if pending:
                    checkpoint()
                    time.sleep(1)


def process_course(chaoxing, course, config, report=None) -> list[ChapterTask]:
    checkpoint()
    course = {**course, "clazzId": class_id(course)}
    logger.info("开始学习课程: {}", course["title"])
    points = chaoxing.get_course_point(course["courseId"], course["clazzId"], course["cpi"])["points"]
    if not points:
        raise ValueError("未解析到任何章节，请检查课程页面与登录状态")
    tasks = [ChapterTask(i, point) for i, point in enumerate(points)]
    try:
        JobProcessor(chaoxing, course, tasks, config).run()
    finally:
        if report is not None:
            report.chapters = [ChapterReport(task.point["title"], task.result.name.lower()) for task in tasks]
    return tasks
