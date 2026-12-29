import os
import tempfile
import time
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet, InvalidToken

from api.base import Chaoxing
from scripts.resume_session import MAX_AGE, transfer


class TestResumeSession(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(root))
        self.enterContext(patch.dict(os.environ, {
            "CHAOXING_RESUME_KEY": Fernet.generate_key().decode(),
            "GITHUB_REPOSITORY": "owner/repo", "GITHUB_REF": "refs/heads/main",
            "GITHUB_RUN_ID": "100", "GITHUB_RUN_ATTEMPT": "2", "RUNNER_TEMP": root,
            "GITHUB_ENV": "next.env", "CHAOXING_COURSE_LIST": "11,22",
            "CHAOXING_TIKU_SUBMIT": "false", "CHAOXING_PASSWORD": "not-for-transfer",
        }))
        self.cookies = Path("cookies.txt")
        self.session = Path("cx-session.bin")
        self.cookies.write_text("_uid=123;session=original-account")
        transfer("save")
        self.cookies.unlink()
        os.environ["CHAOXING_RESUME_FROM"] = "100-2"

    def test_keeps_correct_session_when_account_changes(self):
        self.assertNotIn(b"original-account", self.session.read_bytes())
        plaintext = Fernet(os.environ["CHAOXING_RESUME_KEY"].encode()).decrypt(self.session.read_bytes())
        self.assertNotIn(b"not-for-transfer", plaintext)
        os.environ.update(CHAOXING_COOKIE="_uid=456", CHAOXING_COURSE_LIST="33", CHAOXING_TIKU_SUBMIT="true")
        transfer("restore")
        self.assertEqual(self.cookies.read_text(), "_uid=123;session=original-account")
        settings = Path("next.env").read_text()
        self.assertIn("\n11,22\n", settings)
        self.assertIn("\nfalse\n", settings)
        self.assertNotIn("original-account", settings)

    def test_refuses_wrong_run_attempt_or_branch(self):
        for changes in ({"CHAOXING_RESUME_FROM": "101-2"}, {"CHAOXING_RESUME_FROM": "100-1"},
                        {"GITHUB_REF": "refs/heads/other"}, {"GITHUB_REPOSITORY": "owner/fork"}):
            with patch.dict(os.environ, changes), self.assertRaises(ValueError):
                transfer("restore")
            self.assertFalse(self.cookies.exists())

    def test_expired_or_modified_artifact_is_rejected(self):
        with patch("time.time", return_value=time.time() + MAX_AGE + 1):
            with self.assertRaises(InvalidToken):
                transfer("restore")
        self.session.write_bytes(b"not a session")
        with self.assertRaises(InvalidToken):
            transfer("restore")
        self.assertFalse(self.cookies.exists())

    def test_expired_login_cannot_fall_back_to_new_password(self):
        client = Mock()
        client._validate_cookie_session.return_value = False
        with patch("api.base.SessionManager.update_cookies"):
            result = Chaoxing.login(client, login_with_cookies=True)
        self.assertFalse(result["status"])
        client.login.assert_not_called()
