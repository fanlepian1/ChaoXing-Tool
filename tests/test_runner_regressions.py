"""通过真实选课、调度和任务分发路径验证故障边界。"""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from api.base import Chaoxing, SessionManager, StudyResult
from api.decode import decode_course_card, decode_course_list, decode_questions_info
from api.exceptions import InputFormatError
from api.platform.options import choice_letters
from api.run_report import CourseReport
from api.run_window import PauseForResume
from api.runner.bootstrap import init_chaoxing
from api.runner.courses import describe_courses, filter_courses
from api.runner.jobs import (
    ChapterResult,
    ChapterTask,
    JobProcessor,
    process_chapter,
    process_course,
)
from api.runner.settings import init_config, resolve_tiku_config
from scripts import tiku_tool


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.course = {"courseId": "100", "clazzId": "200", "title": "课程", "cpi": "3"}
        self.point = {"title": "第一节", "id": "4", "has_finished": False}

    def test_course_id_and_class_id_in_real_markup(self):
        html = """<div class="course"><input class="courseId" value="100">
          <input class="clazzId" value="200"><a href="page?cpi=3"></a>
          <span class="course-name">课程</span></div>"""
        courses = decode_course_list(html + html + html.replace("200", "201"))
        self.assertEqual(len(filter_courses(courses, "100")), 2)
        self.assertEqual(filter_courses(courses, "200"), [courses[0]])
        self.assertIn("classId = 200", describe_courses(courses))
        self.assertEqual(courses[0]["cpi"], "3")

    def test_qr_upload_is_explicit_for_both_steps(self):
        from scripts import qr_login

        for flag, handler in [("--prepare", "prepare"), ("--wait", "wait_for_scan")]:
            for args, expected in [([], False), (["--no-upload"], False), (["--upload"], True)]:
                with (
                    patch.object(sys, "argv", ["qr_login.py", flag, *args]),
                    patch.object(qr_login, handler, return_value=0) as run,
                ):
                    self.assertEqual(qr_login.main(), 0)
                    self.assertIs(run.call_args.args[1], expected)

    def test_list_courses_does_not_initialize_providers(self):
        with patch("api.runner.bootstrap.Tiku") as provider:
            init_chaoxing({"list_courses": True, "use_cookies": True}, {"provider": "AI"})
        provider.assert_not_called()

    def test_invalid_config_and_output_collisions(self):
        config = resolve_tiku_config({"delay": "nan", "local_threshold": "-2", "cover_rate": "-1"}, env={})
        self.assertEqual((config["delay"], config["local_threshold"], config["cover_rate"]), (1, 0.86, 0.9))
        for args in [
            ["--report", "tiku/bank.json"],
            ["--tiku-cache-file", "tiku/bank.json"],
            ["--list", ",,"],
        ]:
            with (
                self.subTest(args=args),
                patch.dict(os.environ, {}, clear=True),
                patch.object(sys, "argv", ["main.py", *args]),
            ):
                with self.assertRaises(InputFormatError):
                    init_config()
        config = resolve_tiku_config(
            {}, env={"CHAOXING_TIKU_NO_SUBMIT": "true", "CHAOXING_TIKU_SUBMIT": "true"}
        )
        self.assertEqual(config["submit"], "false")

    def test_incomplete_task_card_is_not_success(self):
        client = Chaoxing()
        client.rate_limiter = Mock()
        with patch.object(SessionManager, "get_session") as session:
            response = session.return_value.get.return_value
            for status, text in [(500, ""), (200, "mArg = {broken"), (200, "passport2.chaoxing.com/login")]:
                response.status_code = status
                response.text = text
                self.assertEqual(process_chapter(client, self.course, self.point, 1), ChapterResult.ERROR)

    def test_card_context_and_names_survive_parsing(self):
        def card(i):
            return (
                "mArg = "
                + json.dumps(
                    {
                        "defaults": {"ktoken": str(i)},
                        "attachments": [
                            {
                                "job": True,
                                "type": "video",
                                "mid": "m",
                                "jobid": str(i),
                                "property": {"name": "a }; b"},
                            }
                        ],
                    },
                    indent=2,
                )
                + ";"
            )

        tasks, _ = decode_course_card(card(1))
        self.assertEqual(tasks[0]["name"], "a }; b")
        client = Chaoxing()
        client.rate_limiter = Mock()
        client.study_video = Mock(return_value=StudyResult.SUCCESS)
        with patch.object(SessionManager, "get_session") as session:
            session.return_value.get.side_effect = [
                Mock(status_code=200, text=card(i) if i < 2 else "") for i in range(7)
            ]
            self.assertEqual(process_chapter(client, self.course, self.point, 1), ChapterResult.SUCCESS)
        self.assertEqual([call.args[2]["ktoken"] for call in client.study_video.call_args_list], ["0", "1"])

    def test_retry_does_not_repeat_completed_work(self):
        client = Mock()
        client.get_job_list.return_value = (
            [{"type": "workid", "jobid": "q"}, {"type": "document", "jobid": "d"}],
            {},
        )
        client.study_work.return_value = StudyResult.SUCCESS
        client.study_document.side_effect = [requests.Timeout(), StudyResult.SUCCESS]
        task = ChapterTask(0, self.point)
        with patch("api.runner.jobs.time.sleep"):
            JobProcessor(client, self.course, [task], {"jobs": 1}).run()
        self.assertEqual(task.result, ChapterResult.SUCCESS)
        client.study_work.assert_called_once()
        self.assertEqual(client.study_document.call_count, 2)

    def test_worker_failure_stops_another_running_task(self):
        from api.run_window import checkpoint

        ready = threading.Event()
        tasks = [ChapterTask(i, dict(self.point, id=i)) for i in range(2)]
        processor = JobProcessor(Mock(), self.course, tasks, {"jobs": 2})

        def run_one(client, course, point, speed, completed):
            if point["id"] == 0:
                self.assertTrue(ready.wait(2))
                raise RuntimeError("original failure")
            ready.set()
            self.assertTrue(processor.stopped.wait(2))
            checkpoint()
            self.fail("运行中的任务未响应取消")

        with patch("api.runner.jobs.process_chapter", side_effect=run_one):
            with self.assertRaisesRegex(RuntimeError, "original failure"):
                processor.run()
        self.assertEqual([t.result for t in tasks], [ChapterResult.ERROR, ChapterResult.PENDING])
        checkpoint()

    def test_interrupted_course_preserves_chapter_results(self):
        report = CourseReport("课程")
        client = Mock()
        client.get_course_point.return_value = {"points": [dict(self.point, has_finished=True), self.point]}
        client.get_job_list.side_effect = PauseForResume
        with self.assertRaises(PauseForResume):
            process_course(client, self.course, {"jobs": 1}, report)
        self.assertEqual([c.status for c in report.chapters], ["success", "pending"])

    def test_options_do_not_drop_english_initial_or_accept_partial_matches(self):
        options = "A. CPU\nB. GPU\nC. MPU"
        self.assertEqual(choice_letters("GPU", options, multiple=False), "B")
        self.assertEqual(choice_letters("C", options, multiple=False), "C")
        self.assertEqual(choice_letters("AC", options, multiple=True), "AC")
        self.assertEqual(choice_letters("CPU\n无匹配项", options, multiple=True), "")

    def test_bad_forms_do_not_produce_partial_payloads(self):
        block = '<div class="singleQuesId" data="42"><div class="TiMu" data="0"></div></div>'
        for html in ["<html></html>", "<form>" + block + block + "</form>"]:
            with self.assertRaises(ValueError):
                decode_questions_info(html)

    def test_import_with_bom_and_quoted_csv_and_failed_batch(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, bank = root / "input.csv", root / "bank.json"
        source.write_text('题目,题型,答案\n"题,一",单选,"甲,乙"\n', encoding="utf-8-sig")
        args = ["import", "--bank", str(bank), "--input", str(source)]
        self.assertEqual(tiku_tool.main(args), 0)
        self.assertEqual(json.loads(bank.read_text(encoding="utf8"))["题,一"]["answer"], "甲,乙")
        old = bank.read_bytes()
        source.write_text("新题,新答案", encoding="utf-8")
        self.assertEqual(tiku_tool.main([*args, str(root / "missing.json")]), 1)
        self.assertEqual(bank.read_bytes(), old)
