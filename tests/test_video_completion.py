"""视频计时结束后必须等平台确认，且不能无限占用工作线程。"""

import io
import os
import re
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, call, patch

from tqdm import tqdm

import main
from api.base import Chaoxing, StudyResult
from api.run_window import PauseForResume


class TestVideoCompletion(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.study_video = Chaoxing.study_video.__get__(self.client)
        self.job = {"type": "video", "jobid": "1", "objectid": "v", "name": "4.3.mp4", "playTime": 721000}
        self.course = {"title": "course"}
        session = self.enterContext(patch("api.base.SessionManager.get_session"))
        session.return_value.get.return_value.json.return_value = {
            "status": "success", "duration": 721, "dtoken": "", "crc": "", "key": ""}
        self.sleep = self.enterContext(patch("api.platform.media.time.sleep"))
        self.progress = self.enterContext(patch("api.platform.media.tqdm"))
        self.log = self.client.video_progress_log

    def actions_progress(self, start, ticks):
        self.job["playTime"] = start * 1000
        self.log.side_effect = lambda *args, **kw: (args[6] == 721 and "_isdrag" not in kw, 200)
        with patch.dict(os.environ, GITHUB_ACTIONS="true"), patch("api.platform.media.tqdm", tqdm), \
                patch("api.platform.media.time") as clock, redirect_stderr(io.StringIO()) as output:
            clock.time.side_effect = [0] + [t for tick in ticks for t in (tick, tick)]
            result = self.client.study_video(self.course, self.job, {})
        self.assertEqual(result, StudyResult.SUCCESS)
        return output.getvalue().splitlines()

    def test_actions_prints_each_percent_once(self):
        lines = self.actions_progress(0, range(1, 722))
        self.assertEqual(len(lines), 101)
        self.assertEqual([int(re.search(r"(\d+)%", line)[1]) for line in lines], list(range(101)))
        self.assertIn("4.3.mp4:   1%", lines[1])
        self.assertIn("12:01/12:01", lines[-1])

    def test_actions_resume_skips_unchanged_and_intermediate_percentages(self):
        lines = self.actions_progress(360, [1, 2, 358, 360, 361])
        self.assertEqual([int(re.search(r"(\d+)%", line)[1]) for line in lines], [49, 50, 99, 100])

    def test_local_progress_still_refreshes_every_tick(self):
        self.job["playTime"] = 719000
        self.log.side_effect = [(False, 200), (False, 200), (True, 200)]
        with patch.dict(os.environ, GITHUB_ACTIONS="false"), patch("api.platform.media.time") as clock:
            clock.time.side_effect = [0, 1, 1, 2, 2]
            self.client.study_video(self.course, self.job, {})
        self.assertEqual(self.progress.return_value.__enter__.return_value.refresh.call_count, 2)
        self.progress.write.assert_not_called()

    def test_unconfirmed_end_has_bounded_retries(self):
        self.log.side_effect = [(False, 200)] * 5 + [AssertionError("片尾重复上报")]
        result = self.client.study_video(self.course, self.job, {})
        self.assertEqual(result, StudyResult.TIMEOUT)
        self.assertEqual(self.log.call_count, 5)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(10), call(15)])

    def test_late_confirmation_stops_immediately(self):
        self.log.side_effect = [(False, 200), (False, 200), (True, 200)]
        result = self.client.study_video(self.course, self.job, {})
        self.assertEqual(result, StudyResult.SUCCESS)
        self.sleep.assert_called_once_with(5)

    def test_reaches_end_from_earlier_position(self):
        self.job["playTime"] = 720000
        self.log.side_effect = [(False, 200), (False, 200), (True, 200)]
        with patch("api.platform.media.time") as clock:
            clock.time.side_effect = [100, 101, 101]
            result = self.client.study_video(self.course, self.job, {})
        self.assertEqual(result, StudyResult.SUCCESS)
        self.assertEqual([c.args[6] for c in self.log.call_args_list[1:]], [720, 721])

    def test_http_failure_is_not_a_confirmation_timeout(self):
        self.log.side_effect = [(False, 200), (False, 500)]
        self.assertEqual(self.client.study_video(self.course, self.job, {}), StudyResult.ERROR)
        self.sleep.assert_not_called()

    def test_resume_deadline_still_interrupts_confirmation(self):
        self.log.return_value = (False, 200)
        with patch("api.platform.media.checkpoint", side_effect=[None, PauseForResume]):
            with self.assertRaises(PauseForResume):
                self.client.study_video(self.course, self.job, {})
        self.assertEqual(self.log.call_count, 2)

    def test_unconfirmed_video_does_not_restart_as_audio_or_retry_chapter(self):
        self.client.study_video = Mock(return_value=StudyResult.TIMEOUT)
        self.client.study_document.return_value = StudyResult.SUCCESS
        self.client.get_job_list.side_effect = [([self.job], {}), ([{"type": "document", "jobid": "2"}], {})]
        tasks = [main.ChapterTask(i, {"title": str(i), "has_finished": False}) for i in range(2)]
        processor = main.JobProcessor(self.client, self.course, tasks, {"jobs": 1, "speed": 1})
        processor.run()
        self.client.study_video.assert_called_once_with(self.course, self.job, {}, _speed=1, _type="Video")
        self.assertEqual(tasks[0].result, main.ChapterResult.PENDING)
        self.assertEqual(tasks[1].result, main.ChapterResult.SUCCESS)
        self.assertEqual(processor.failed_tasks, [])
