import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from api.run_window import PauseForResume, checkpoint
from api.runner import jobs


class TestRunWindow(unittest.TestCase):
    def test_deadline_is_opt_in_and_inclusive(self):
        with patch.dict(os.environ), patch("api.run_window.time.time", return_value=123):
            os.environ.pop("CHAOXING_STOP_AT", None)
            checkpoint()
            os.environ["CHAOXING_STOP_AT"] = "124"
            checkpoint()
            os.environ["CHAOXING_STOP_AT"] = "123"
            with self.assertRaises(PauseForResume):
                checkpoint()

    def test_long_video_stops_at_deadline_with_server_progress(self):
        client = Mock()
        client.video_progress_log.return_value = (False, 200)
        job = {"objectid": "id", "name": "video", "playTime": 125000}
        with patch("api.base.SessionManager.get_session") as session, \
                patch("api.platform.media.tqdm") as progress, \
                patch.dict(os.environ, CHAOXING_STOP_AT="1"):
            session.return_value.get.return_value.json.return_value = {
                "status": "success", "duration": 3600, "dtoken": "", "crc": "", "key": ""}
            with self.assertRaises(PauseForResume):
                main.Chaoxing.study_video(client, {}, job, {})
        self.assertEqual(progress.call_args.kwargs["initial"], 125)

    def test_pause_inside_video_drains_queue_without_retry(self):
        client = Mock()
        client.get_job_list.return_value = ([{"type": "video", "jobid": "1"}], {})
        client.study_video.side_effect = PauseForResume
        tasks = [main.ChapterTask(i, {"title": str(i), "has_finished": i == 0}) for i in range(20)]
        processor = main.JobProcessor(client, {"title": "course"}, tasks, {"jobs": 2, "speed": 1})
        with self.assertRaises(PauseForResume):
            processor.run()
        self.assertEqual(tasks[0].result, main.ChapterResult.SUCCESS)
        self.assertTrue(all(task.tries == 0 for task in tasks))
        self.assertTrue(processor.stopped.is_set())
        self.assertTrue(all(t.result is main.ChapterResult.PENDING for t in tasks[1:]))
        self.assertLessEqual(client.study_video.call_count, 2)

    def test_worker_error_is_not_a_pause(self):
        task = main.ChapterTask(0, {"title": "chapter", "has_finished": False})
        processor = main.JobProcessor(Mock(), {}, [task], {"jobs": 1, "speed": 1})
        with patch.object(jobs, "process_chapter", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                processor.run()

    def test_only_pause_requests_resume_and_still_exports_bank(self):
        client = Mock()
        client.login.return_value = {"status": True}
        client.get_course_list.return_value = [{"title": "course", "courseId": "1"}]
        for paused in (False, True):
            with self.subTest(paused=paused), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "output"
                output.touch()
                with patch.dict(os.environ, GITHUB_OUTPUT=str(output)), \
                        patch.object(main, "init_config", return_value=({"course_list":["1"]}, {}, {})), \
                        patch.object(main, "init_chaoxing", return_value=client), \
                        patch.object(main, "Notification") as notify, \
                        patch.object(main, "configure_console_logger"), \
                        patch.object(main, "export_tiku_bank") as export, \
                        patch.object(main, "process_course", side_effect=PauseForResume if paused else None):
                    main.main()
                self.assertEqual(output.read_text(), "paused=true\n" if paused else "")
                export.assert_called_once()
                sender = notify.return_value.get_notification_from_config.return_value
                self.assertEqual(sender.send.call_count, 0 if paused else 1)


BASH = shutil.which("bash") if os.name == "posix" else shutil.which("bash", path=str(
    Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin"
))


class TestResumeWorkflow(unittest.TestCase):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/main.yml").read_text(encoding="utf-8")

    def test_dispatch_requires_successful_writeback_and_isolates_permissions(self):
        before, resume = self.workflow.split("\n  Resume:", 1)
        self.assertNotIn("actions: write", before)
        for key in ("CHAOXING_COOKIE", "CHAOXING_USERNAME", "CHAOXING_PASSWORD"):
            self.assertIn("!inputs.resume_from && secrets." + key, before)
        self.assertIn("run-id: ${{ steps.window.outputs.run_id }}", before)
        self.assertIn("retention-days: 1", before)
        self.assertNotIn("path: cookies.txt", before)
        self.assertIn("actions: write", resume)
        self.assertNotIn("secrets.", resume)
        self.assertNotIn("actions/checkout", resume)
        self.assertIn("needs: [SpeedRun, WriteBack]", resume)
        self.assertIn("needs.WriteBack.result == 'success'", resume)
        self.assertIn("needs.SpeedRun.result == 'success'", resume)
        self.assertIn("needs.SpeedRun.outputs.resume == 'true'", resume)
        self.assertIn("steps.study.outputs.paused == 'true' && env.DRY_RUN != 'true'", before)

    @unittest.skipUnless(BASH, "requires Bash on a runner")
    def test_plan_and_dispatch_with_mock_github(self):
        def shell(step):
            block = self.workflow.split("- name: " + step + "\n", 1)[1].split("run: |\n", 1)[1]
            return textwrap.dedent(block.split("\n\n", 1)[0])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = {"course_list": "1,2", "submit": "false", "skip_answered": "true",
                      "speed": "1.5", "provider": "a'$(exit 1)", "bank_url": "once", "resume_left": "1"}
            (root / "event").write_text(json.dumps({"inputs": inputs}))
            env = dict(PATH=os.environ["PATH"], GITHUB_EVENT_PATH="event", GITHUB_OUTPUT="output",
                       GITHUB_STEP_SUMMARY="summary", GITHUB_REF_NAME="feature/one",
                       GITHUB_REPOSITORY="owner/repo", GITHUB_REF_TYPE="branch",
                       RESUME_SOURCE="101-2", HAS_RESUME_KEY="true")
            if os.name == "nt":
                env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
                env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]
            for left, mode, expected in [("0", "auto", ""), ("1", "qr", "resume=true\n"), ("1", "cookie", "resume=true\n")]:
                env.update(RESUME_LEFT=left, CHAOXING_LOGIN_MODE=mode)
                (root / "output").write_text("")
                subprocess.run([BASH, "-ec", shell("记录暂停原因")], env=env, cwd=root, check=True)
                self.assertEqual((root / "output").read_text(), expected)
            script = "gh() { cat > payload; }\n" + shell("在当前分支续跑")
            if os.name == "nt":
                script = 'python3() { python "$@"; }\n' + script
            subprocess.run([BASH, "-ec", script], env=env, cwd=root, check=True)
            inputs.pop("bank_url")
            inputs["resume_left"] = "0"
            inputs["resume_from"] = "101-2"
            self.assertEqual(json.loads((root / "payload").read_text()),
                             {"ref": "feature/one", "inputs": inputs})
