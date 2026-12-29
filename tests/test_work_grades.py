import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from api.answer import Tiku
from api.base import Chaoxing, SessionManager, StudyResult
from api.tiku_bank import LocalBank
from api.work_grades import review_grades


def question(qid, kind=0, fields=""):
    return f"""
    <div class="singleQuesId" data="{qid}">
      <div class="TiMu" data="{kind}">
        <div class="Zy_TItle">题目{qid}</div>
        {fields or '<ul><li>A. 甲</li><li>B. 乙</li></ul>'}
      </div>
    </div>"""


def editor(qid, index, text):
    return f'<textarea name="answerEditor{qid}{index}">{text}</textarea>'


class TestWorkGrades(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = root / "cache.json"
        self.cache.write_text("{}", encoding="utf-8")
        self.grade_log = root / "graded-wrong.jsonl"
        self.enterContext(patch.dict(os.environ, CHAOXING_CACHE_FILE=str(self.cache),
                                    CHAOXING_GRADE_LOG=str(self.grade_log)))
        self.session = Mock()
        self.enterContext(patch.object(SessionManager, "get_session", return_value=self.session))
        self.tiku = Tiku()
        self.tiku.SUBMIT = True
        self.tiku.COVER_RATE = 1.0
        self.tiku._query = Mock(return_value="甲")

    def test_unknown_submission_outcome_is_not_repeated(self):
        self.session.post.side_effect = requests.Timeout()
        self.run_work(question(1), expected=StudyResult.UNCONFIRMED)
        self.assertEqual(self.cached(), {})
        self.session.post.assert_called_once()

    def test_missing_answers_are_never_guessed(self):
        self.tiku.COVER_RATE = 0.5
        self.tiku._query.side_effect = ["甲", None]
        data = self.run_work(question(1) + question(2))
        self.assertEqual(data["pyFlag"], "")
        self.assertEqual(data["answer1"], "A")
        self.assertEqual(data["answer2"], "")

    def cached(self):
        return json.loads(self.cache.read_text(encoding="utf-8"))

    def run_work(self, html, receipt=None, review="", expected=StudyResult.SUCCESS):
        form = Mock(status_code=200, text=f"<form>{html}</form>")
        page = review if isinstance(review, Exception) else Mock(status_code=200, text=review)
        self.session.get.side_effect = [form, page]
        self.session.post.return_value.status_code = 200
        self.session.post.return_value.json.return_value = receipt or {"status": True}
        result = Chaoxing(tiku=self.tiku).study_work(
            {"clazzId": "1", "courseId": "2"}, {"jobid": "work-3", "enc": "test"},
            {"knowledgeid": "4", "ktoken": "test", "cpi": "5"},
        )
        self.assertEqual(result, expected)
        if self.session.post.called:
            self.session.post.assert_called_once()
            return self.session.post.call_args.kwargs["data"]

    def test_only_confirmed_correct_answers_reach_export(self):
        def check_pending(*args, **kwargs):
            self.assertEqual(self.cached(), {})
            return self.session.post.return_value

        self.session.post.side_effect = check_pending
        receipt = {"status": True, "data": {"questionResults": [
            {"questionId": 3, "score": "2", "fullScore": "4"},
            {"questionId": 1, "isCorrect": True},
            {"questionId": 2, "isCorrect": False},
            {"questionId": 4, "score": "2.0", "fullScore": "2"},
        ]}}
        data = self.run_work("".join(question(i) for i in range(1, 5)), receipt)
        self.assertEqual(data["pyFlag"], "")
        self.assertEqual(self.session.get.call_count, 1)
        self.assertEqual(self.cached(), {"题目1": "甲", "题目4": "甲"})
        self.assertEqual([json.loads(s) for s in self.grade_log.read_text(encoding="utf-8").splitlines()],
                         [["题目2", "甲"], ["题目3", "甲"]])
        bank = LocalBank(self.cache.with_name("bank.json"), fuzzy=False)
        bank.import_cache(self.cache)
        self.assertEqual(len(bank), 2)
        self.assertIsNone(bank.lookup("题目2"))

    def test_review_matches_by_id_and_unique_title_not_position(self):
        review = """
        <div class="singleQuesId" data="2"><div class="Py_answer"><i class="fr cuo"></i></div></div>
        <div class="singleQuesId"><div class="Zy_TItle">题目1</div><i class="fr dui"></i></div>
        <div class="singleQuesId" data="3"><i class="fr dui"></i><i class="fr cuo"></i></div>
        <div class="singleQuesId" data="4"><span class="studentScore">0.0分</span></div>"""
        html = question(1, 2, editor(1, 1, "")) + question(2) + question(3) + question(4)
        self.run_work(html, review=review)
        self.assertEqual(self.cached(), {"题目1": "甲"})
        self.assertEqual(self.session.get.call_count, 2)
        self.assertEqual(self.session.get.call_args_list[0], self.session.get.call_args_list[1])

    def test_failed_review_never_reposts_or_caches_unknown_answers(self):
        self.run_work(question(1), review=requests.Timeout())
        self.assertEqual(self.cached(), {})
        self.assertFalse(self.grade_log.exists())

    def test_success_without_grades_and_wrong_cached_answer(self):
        self.cache.write_text(json.dumps({"题目2": "乙", "其他": "丙"}), encoding="utf-8")
        self.run_work(question(1) + question(2), {"status": True, "score": 100},
                      review='<div class="singleQuesId" data="2"><i class="fr cuo"></i></div>')
        self.assertEqual(self.cached(), {"其他": "丙"})

    def test_failed_submission_does_not_write(self):
        self.run_work(question(1), {"status": False}, expected=StudyResult.ERROR)
        self.assertEqual(self.cached(), {})
        self.assertEqual(self.session.get.call_count, 1)

    def test_save_only_preserves_previous_cache_behavior_and_default_overwrite(self):
        self.tiku.SUBMIT = False
        data = self.run_work(question(1, 2, editor(1, 1, "手填")))
        self.assertEqual(data["answerEditor11"], "甲")
        self.assertEqual(data["pyFlag"], "1")
        self.assertEqual(self.cached(), {"题目1": "甲"})
        self.assertEqual(self.session.get.call_count, 1)

    def test_existing_fields_survive_and_count_as_covered(self):
        self.tiku.SKIP_ANSWERED = True
        html = (
            question(1, 0, '<input type="hidden" name="answer1" value="B">')
            + question(2, 1, '<input type="checkbox" name="answer2" checked value="A">'
                             '<input type="checkbox" name="answer2" value="B">'
                             '<input type="checkbox" name="answer2" checked value="C">')
            + question(3, 3, '<ul><li><span class="num_option check_answer" data="false"></span></li></ul>')
            + question(4, 2, editor(4, 1, "已有") + editor(4, 2, "0"))
            + question(5, 4, '<textarea name="answer5">手写</textarea>')
            + question(6, 2, editor(6, 1, "&lt;p&gt;&amp;nbsp;&lt;br&gt;&lt;/p&gt;"))
        )
        data = self.run_work(html)
        self.tiku._query.assert_called_once()
        self.assertEqual(data["pyFlag"], "")
        self.assertEqual([data[f"answer{i}"] for i in (1, 2, 3, 5)], ["B", "AC", "false", "手写"])
        self.assertEqual([data[f"answerEditor{i}"] for i in (41, 42, 61)], ["已有", "0", "甲"])
        self.assertEqual(self.cached(), {})

    def test_partial_completion_is_preserved_without_final_submission(self):
        self.tiku.SKIP_ANSWERED = True
        self.tiku.COVER_RATE = 0
        html = question(1, 2, editor(1, 1, "已填") + editor(1, 2, "")) + question(2)
        data = self.run_work(html)
        self.assertEqual(data["answerEditor11"], "已填")
        self.assertNotIn("answerEditor12", data)
        self.assertEqual(data["pyFlag"], "1")
        self.assertEqual(self.cached(), {})
        self.tiku._query.assert_called_once()

    def test_all_filled_draft_skips_post_and_lookup(self):
        self.tiku.SKIP_ANSWERED = True
        self.tiku.SUBMIT = False
        self.run_work(question(1, 3, '<input type="radio" name="answer1" checked value="false">'))
        self.session.post.assert_not_called()
        self.tiku._query.assert_not_called()

    def test_ambiguous_title_never_assigns_a_grade(self):
        items = [{"title": "同题", "id": str(i)} for i in (1, 2)]
        html = '<div class="TiMu"><div class="Zy_TItle">同题</div><i class="fr dui"></i></div>'
        self.assertEqual(review_grades(html, items), {})
