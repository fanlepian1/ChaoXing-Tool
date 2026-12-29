# -*- coding: utf-8 -*-
import os
import sys

from api.base import Chaoxing as Chaoxing
from api.exceptions import InputFormatError, LoginError
from api.logger import configure_console_logger, logger
from api.notification import Notification
from api.run_report import CourseReport, RunReport
from api.run_window import PauseForResume
from api.runner.bootstrap import _credential_shape as _credential_shape
from api.runner.bootstrap import export_tiku_bank, init_chaoxing
from api.runner.bootstrap import sanitize_credentials as sanitize_credentials
from api.runner.courses import _split_course_ids as _split_course_ids
from api.runner.courses import describe_courses, filter_courses, write_course_table
from api.runner.courses import mask_proof as mask_proof
from api.runner.courses import stdin_is_interactive as stdin_is_interactive
from api.runner.jobs import ChapterResult, process_course
from api.runner.jobs import ChapterTask as ChapterTask
from api.runner.jobs import JobProcessor as JobProcessor
from api.runner.jobs import process_chapter as process_chapter
from api.runner.jobs import process_job as process_job
from api.runner.settings import build_common_config as build_common_config
from api.runner.settings import (
    build_tiku_config_from_args as build_tiku_config_from_args,
)
from api.runner.settings import (
    collect_notification_config_from_env as collect_notification_config_from_env,
)
from api.runner.settings import describe_tiku_config as describe_tiku_config
from api.runner.settings import init_config
from api.runner.settings import load_config_from_file as load_config_from_file
from api.runner.settings import parse_args as parse_args
from api.runner.settings import resolve_auto_provider as resolve_auto_provider
from api.runner.settings import resolve_tiku_config as resolve_tiku_config
from api.runner.settings import str_to_bool as str_to_bool


def main():
    """主程序入口"""
    tiku_config: dict = {}
    notification = None
    report_path = None
    report = None
    started = False
    try:
        # 初始化配置
        common_config, tiku_config, notification_config = init_config()
        report_path = common_config.get("report_path")
        if report_path is not None and not common_config.get("list_courses"):
            report = RunReport()
        configure_console_logger("DEBUG" if common_config.get("verbose", False) else "INFO")

        # 初始化超星实例
        chaoxing = init_chaoxing(common_config, tiku_config)

        # 设置外部通知
        notification = Notification()
        notification.config_set(notification_config)
        notification = notification.get_notification_from_config()
        notification.init_notification()

        # 检查当前登录状态
        _login_state = chaoxing.login(login_with_cookies=common_config.get("use_cookies", False))
        if not _login_state["status"]:
            message = str(_login_state.get("msg", ""))
            raise LoginError(message)

        # 获取所有的课程列表
        all_course = chaoxing.get_course_list()

        # 只要课程表(--list-courses): 登录后打印出来就退出, 方便抄正确的 ID
        if common_config.get("list_courses"):
            logger.info(describe_courses(all_course))
            table_path = write_course_table(all_course)
            if table_path:
                logger.info(f"课程表已写入 {table_path}(工作流里会作为 artifact 上传, 内容不做打码)")
            return

        # 过滤要学习的课程
        if not all_course:
            raise InputFormatError("未读取到课程，请检查登录状态或选课情况")
        course_task = filter_courses(all_course, common_config.get("course_list"))
        if report is not None:
            report.courses = [CourseReport(course["title"]) for course in course_task]

        # 开始学习
        started = True
        unfinished = 0
        logger.info(f"课程列表过滤完毕, 当前课程任务数量: {len(course_task)}")
        for index, course in enumerate(course_task):
            course_report = report.courses[index] if report is not None else None
            if course_report is not None:
                course_report.status = "started"
            tasks = process_course(chaoxing, course, common_config, course_report)
            unfinished += sum(task.result != ChapterResult.SUCCESS for task in tasks)
            if course_report is not None:
                course_report.status = "finished"
        if report is not None:
            report.status = "finished"

        message = (
            f"本轮处理结束，仍有 {unfinished} 个章节未确认完成，请查看日志"
            if unfinished
            else "本轮所有章节已处理，实际完成状态请以平台为准"
        )
        logger.info(message)
        notification.send(f"chaoxing : {message}")

    except PauseForResume:
        if report is not None:
            report.status = "interrupted"
        logger.info("本轮运行时间已到，仍有未完成的任务。下次运行将读取学习通已记录的进度")
        if output := os.environ.get("GITHUB_OUTPUT"):
            with open(output, "a", encoding="utf-8") as stream:
                stream.write("paused=true\n")
    except KeyboardInterrupt:
        if report is not None:
            report.status = "interrupted"
        logger.warning("运行已被用户中断")
        raise
    except Exception as exc:
        logger.error("运行失败：{}", type(exc).__name__)
        if notification is not None:
            try:
                notification.send(f"chaoxing 运行失败：{type(exc).__name__}")
            except Exception:
                logger.warning("发送失败通知时发生异常")
        raise
    finally:
        if report is not None:
            try:
                report.write(report_path)
                logger.info("课程进度报告已写入 {}", report_path)
            except OSError as e:
                logger.warning("无法写入课程进度报告: {}", e)

        if started:
            export_tiku_bank(tiku_config)


if __name__ == "__main__":
    try:
        main()
    except (InputFormatError, LoginError, FileNotFoundError) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(130)
