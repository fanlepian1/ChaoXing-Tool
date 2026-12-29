import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import main
from api.runner import jobs
from api.run_report import render_markdown


class TestRunReport(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.report_path = Path(directory) / "run-report.json"
        self.enterContext(mock.patch.object(
            sys, "argv", ["main.py", "--report", str(self.report_path), "-l", "10,20,30"]
        ))
        self.platform = self.enterContext(mock.patch.object(main, "init_chaoxing")).return_value
        self.platform.login.return_value = {"status": True}
        self.platform.get_course_list.return_value = [
            {"title": title, "courseId": course_id, "clazzId": "1", "cpi": "1"}
            for title, course_id in [("第一门 | 课程", "10"), ("第二门课程", "20"), ("第三门课程", "30")]
        ]
        for dependency in ("Notification", "configure_console_logger", "export_tiku_bank", "logger"):
            self.enterContext(mock.patch.object(main, dependency))

    def test_records_chapters_and_renders_an_actions_table(self):
        self.platform.get_course_list.return_value = self.platform.get_course_list.return_value[:1]
        self.platform.get_course_point.return_value = {"points": [
            {"title": "第一章", "has_finished": True},
            {"title": "未开放\n第二章 <教材>", "has_finished": False},
            {"title": "第三章", "has_finished": False},
        ]}
        self.enterContext(mock.patch.object(
            jobs, "process_chapter", side_effect=lambda _platform, _course, point, _speed, _completed: {
                "第一章": main.ChapterResult.SUCCESS,
                "未开放\n第二章 <教材>": main.ChapterResult.NOT_OPEN,
                "第三章": main.ChapterResult.ERROR,
            }[point["title"]],
        ))
        self.enterContext(mock.patch.object(jobs.time, "sleep"))

        main.main()

        report = json.loads(self.report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "finished")
        self.assertEqual(
            [chapter["status"] for chapter in report["courses"][0]["chapters"]],
            ["success", "not_open", "error"],
        )
        summary = render_markdown(report)
        self.assertIn("| 第一门 &#124; 课程 | 已记录章节结果 | 1 | 0 | 1 | 1 |", summary)
        self.assertIn("未开放 第二章 &#60;教材&#62;", summary)
        self.assertIn("第三章 | 失败 |", summary)

    def test_retains_earlier_results_after_a_course_error(self):
        self.platform.get_course_point.side_effect = [
            {"points": [{"title": "第一章", "has_finished": True}]},
            RuntimeError("platform unavailable"),
        ]

        with self.assertRaisesRegex(RuntimeError, "platform unavailable"):
            main.main()

        report = json.loads(self.report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")
        first, second, third = report["courses"]
        self.assertEqual(first["chapters"], [{"title": "第一章", "status": "success"}])
        self.assertEqual(second["status"], "started")
        self.assertEqual(third["status"], "pending")
        self.assertIn("| 第二门课程 | 章节结果未完整记录 | — | — | — | — |", render_markdown(report))

    def test_listing_courses_skips_the_report(self):
        sys.argv.append("--list-courses")
        self.enterContext(mock.patch.object(main, "write_course_table"))

        main.main()

        self.assertFalse(self.report_path.exists())
        self.platform.get_course_point.assert_not_called()
