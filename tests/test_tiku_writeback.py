import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest import mock

from api.tiku_bank import LocalBank
from scripts import tiku_writeback


class TestTikuWriteback(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ))
        for key in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_DIR",
                    "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
            os.environ.pop(key, None)

    def test_retry_merges_only_run_changes_with_latest_branch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            origin, author, checkout, artifact = (root / name for name in
                                                  ("origin", "author", "checkout", "artifact"))
            self.git(root, "init", "--bare", str(origin))
            self.git(root, "init", "--initial-branch=main", str(author))
            self.git(author, "config", "user.name", "Test")
            self.git(author, "config", "user.email", "test@example.invalid")
            self.git(author, "remote", "add", "origin", origin.as_uri())
            original_bank = {"Reviewed question?": "A", "Imported question?": "A"}
            original_cache = {"Cached question?": "A", "Deleted question?": "A", "Wrong draft?": "A"}
            self.publish(author, original_bank, original_cache, "Initial bank")
            baseline = self.git(author, "rev-parse", "HEAD")
            self.git(root, "clone", "--branch", "main", "--depth=1", origin.as_uri(), str(checkout))

            incoming_bank = {**original_bank, "Reviewed question?": "B", "Imported question?": "B"}
            incoming_cache = {**original_cache, "Cached question?": "B", "New question?": "D", "Wrong new?": "C"}
            incoming_cache.pop("Wrong draft?")
            self.save(artifact / "bank.json", incoming_bank)
            self.save(artifact / "cache.json", incoming_cache)
            (artifact / "graded-wrong.jsonl").write_text(
                '["Wrong draft?", "A"]\n["Wrong new?", "C"]\n["Cached question?", "A"]\n', encoding="utf-8")

            # A push after checkout makes the first write-back commit stale.
            actual_git = tiku_writeback.git
            push_attempts = 0

            def racing_git(*args, **kwargs):
                nonlocal push_attempts
                if args[0] == "push":
                    push_attempts += 1
                    if push_attempts == 1:
                        latest_bank = {**original_bank, "Reviewed question?": "C", "Other question?": "C"}
                        self.publish(author, latest_bank, {"Cached question?": "C", "Wrong draft?": "A"},
                                     "Concurrent correction")
                return actual_git(*args, **kwargs)

            with chdir(checkout), mock.patch.object(tiku_writeback, "git", side_effect=racing_git), \
                    mock.patch.object(tiku_writeback.time, "sleep"):
                tiku_writeback.write_back(artifact, "refs/heads/main")

            self.assertEqual(push_attempts, 2)
            published = self.git(checkout, "rev-parse", "HEAD")
            self.assertEqual(self.git(origin, "rev-parse", "refs/heads/main"), published)
            cache = json.loads((checkout / "tiku/cache.json").read_text(encoding="utf-8"))
            self.assertEqual(cache, {"Cached question?": "C", "New question?": "D"})
            bank = LocalBank(checkout / "tiku/bank.json", fuzzy=False)
            bank.load()
            self.assertEqual(bank.lookup("Reviewed question?"), "C")
            self.assertEqual(bank.lookup("Other question?"), "C")
            self.assertEqual(bank.lookup("Imported question?"), "B")
            self.assertEqual(bank.lookup("New question?"), "D")
            self.assertIsNone(bank.lookup("Wrong new?"))
            new_entry = next(entry for entry in bank if entry["question"] == "New question?")
            self.assertEqual(new_entry["auto_answer"], "D")

            self.git(checkout, "checkout", "--detach", baseline)
            with chdir(checkout):
                tiku_writeback.write_back(artifact, "refs/heads/main")
            self.assertEqual(self.git(origin, "rev-parse", "refs/heads/main"), published)

    def test_wrong_answers_are_not_merged_and_newer_edits_survive(self):
        with tempfile.TemporaryDirectory() as tmpdir, chdir(tmpdir):
            self.save(tiku_writeback.BANK, {"手工题": "甲"})
            self.save(tiku_writeback.CACHE, {"旧题": "乙", "并发题": "新答案", "保留题": "丙"})
            tiku_writeback.apply_run_changes(
                {}, tiku_writeback.bank_entries({"导入题": "甲"}),
                {"旧题": "乙", "并发题": "旧答案"},
                {"错题": "甲", "正确题": "丁"},
                {("错题", "甲"), ("旧题", "乙"), ("并发题", "旧答案"), ("导入题", "甲"), ("手工题", "甲")},
            )
            self.assertEqual(tiku_writeback.read_json(tiku_writeback.CACHE),
                             {"并发题": "新答案", "保留题": "丙", "正确题": "丁"})
            self.assertEqual(set(tiku_writeback.read_json(tiku_writeback.BANK)), {"手工题", "正确题"})

    @staticmethod
    def git(directory, *args):
        return subprocess.run(["git", *args], cwd=directory, check=True, capture_output=True,
                              encoding="utf-8").stdout.strip()

    @staticmethod
    def save(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def publish(self, author, bank, cache, message):
        self.save(author / "tiku/bank.json", bank)
        self.save(author / "tiku/cache.json", cache)
        self.git(author, "add", "tiku")
        self.git(author, "commit", "-m", message)
        self.git(author, "push", "origin", "main")
