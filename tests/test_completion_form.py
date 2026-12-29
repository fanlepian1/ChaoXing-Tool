import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from api.answer import AI, CacheDAO, Tiku, TikuFallback, _completion_prompt
from api.base import Chaoxing, SessionManager, StudyResult
from api.decode import decode_questions_info
from api.tiku_bank import compact_text


def completion_html(count, editors):
    return f"""
    <div class="singleQuesId" data="123">
      <div class="TiMu newTiMu" data="2">
        <div class="Zy_TItle clearfix">【填空题】测试题____</div>
        <ul class="Zy_ulTk">
          {editors}
          <input type="hidden" name="tiankongsize123" value="{count}">
        </ul>
        <input type="hidden" name="answertype123" value="2">
      </div>
    </div>
    """


class TestCompletionForm(unittest.TestCase):
    def test_rejected_answer_skips_local_cache_and_first_provider(self):
        question = dict(title="题干____", type="completion", blank_fields=["field"])
        first, second = Tiku(), Tiku()
        first.query_local = Mock(return_value="旧答案")
        first._query = Mock(return_value="旧答案")
        second._query = Mock(return_value="新答案")
        wrong = {compact_text(question["title"]): {"旧答案"}}
        with patch("api.providers.core._rejected_completions", return_value=wrong), patch("api.providers.core.CacheDAO") as cache:
            cache.return_value.get_cache.return_value = "旧答案"
            self.assertEqual(TikuFallback([first, second]).query(question), "新答案")
            cache.return_value.add_cache.assert_called_once_with(question["title"], "新答案")
            self.assertIsNone(first.query(question))
            self.assertEqual(cache.return_value.add_cache.call_count, 1)
            self.assertEqual(first.query(dict(question, title="另一题____")), "旧答案")

    def test_multiple_gaps_in_one_editor(self):
        question = dict(title="____相统一、____相统一", type="completion", blank_fields=["field"])
        wrong = {compact_text(question["title"]): {"旧答案"}}
        with patch("api.providers.core._rejected_completions", return_value=wrong):
            prompt = _completion_prompt(question)
            self.assertIn("2 空", prompt)
            self.assertIn('["答案1", "答案2"]', prompt)
            self.assertIn("旧答案", prompt)
            self.assertNotIn("合成一个字符串", prompt)

    def run_form(self, html, answers, submit=False):
        session = Mock()
        session.get.return_value.status_code = 200
        session.get.return_value.text = f'<form>{html}</form>'
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = {"status": True, "msg": "ok"}
        tiku = Tiku()
        tiku.query = Mock(side_effect=answers)
        tiku.SUBMIT = submit
        tiku.COVER_RATE = 1.0
        with patch.object(SessionManager, "get_session", return_value=session):
            result = Chaoxing(tiku=tiku).study_work(
                {"clazzId": "1", "courseId": "2"}, {"jobid": "work-3", "enc": "test"},
                {"knowledgeid": "4", "ktoken": "test", "cpi": "5"},
            )
        self.assertEqual(result, StudyResult.SUCCESS)
        session.post.assert_called_once()
        return session.post.call_args.kwargs["data"]

    def test_save_single_blank_alongside_choice(self):
        html = completion_html(1, '<textarea name="answerEditor1231"></textarea>') + """
        <div class="singleQuesId" data="456">
          <div class="TiMu" data="0">
            <div class="Zy_TItle">选择题</div>
            <ul><li>A. 甲</li><li>B. 乙</li></ul>
          </div>
        </div>
        """
        data = self.run_form(html, ["3.14 + 2，单位 m/s", "乙"])
        self.assertEqual(data["answerEditor1231"], "3.14 + 2，单位 m/s")
        self.assertEqual(data["tiankongsize123"], "1")
        self.assertEqual(data["answertype123"], "2")
        self.assertNotIn("answer123", data)
        self.assertEqual(data["answer456"], "B")
        self.assertEqual(data["pyFlag"], "1")

    def test_multi_blank_uses_numeric_order_before_editor_initialization(self):
        html = completion_html(2, """
          <script id="answerEditor1232" type="text/plain"></script>
          <script id="answerEditor1231" type="text/plain"></script>
        """)
        data = self.run_form(html, ["New York\r\n3.14"], submit=True)
        self.assertEqual(data["answerEditor1231"], "New York")
        self.assertEqual(data["answerEditor1232"], "3.14")
        self.assertEqual(data["pyFlag"], "")

    def test_four_gaps_one_editor_uses_space_separated_key(self):
        html = completion_html(1, '<textarea name="answerEditor1231"></textarea>').replace(
            "测试题____", "____相统一、____相统一、____相统一、____相统一。")
        parts = ["思想性与实践性", "社会性与协同性", "统一性与多样性", "主导性与主体性"]
        for separator in ("\n", "、", " "):
            data = self.run_form(html, [separator.join(parts)])
            self.assertEqual(data["answerEditor1231"], " ".join(parts))
            self.assertEqual(data["tiankongsize123"], "1")
            self.assertNotIn("answerEditor1232", data)
        data = self.run_form(html, ["思想性与实践性"], submit=True)
        self.assertNotIn("answerEditor1231", data)
        self.assertEqual(data["pyFlag"], "1")

    def test_more_real_editors_than_initial_count_and_legacy_delimiters(self):
        html = completion_html(1, """
          <textarea name="answerEditor1231"></textarea>
          <script>UE.getEditor("answerEditor1233"); UE.getEditor('answerEditor1232');</script>
          <textarea name="answerEditor1234"></textarea>
        """).replace("测试题____", "____、____、____、____")
        for answer in ("甲、乙、丙、丁", "甲 乙 丙 丁", "甲\n乙\n丙\n丁"):
            data = self.run_form(html, [answer])
            self.assertEqual(data["tiankongsize123"], "4")
            self.assertEqual([data[f"answerEditor123{i}"] for i in range(1, 5)], list("甲乙丙丁"))

    def test_one_editor_does_not_split_punctuation_inside_one_answer(self):
        data = self.run_form(completion_html(1, ""), ["观念、行为和习惯"])
        self.assertEqual(data["answerEditor1231"], "观念、行为和习惯")

    def test_rejected_multi_answer_cannot_return_with_different_separator(self):
        question = dict(title="____和____", type="completion", blank_fields=["one"])
        provider = Tiku()
        provider._query = Mock(return_value="甲\n乙")
        with patch("api.providers.core._rejected_completions", return_value={compact_text(question["title"]): {"甲、乙"}}), \
                patch("api.providers.core.CacheDAO") as cache:
            cache.return_value.get_cache.return_value = "甲 乙"
            self.assertIsNone(provider.query(question))
            cache.return_value.add_cache.assert_not_called()

    def test_incomplete_answers_or_editors_do_not_count_towards_coverage(self):
        for editors, answer in [("", "甲"), ("", "甲\n\n乙"), ("", "甲\n乙\n丙"),
                                ('<textarea name="answerEditor1231"></textarea>', "甲\n乙")]:
            with self.subTest(editors=editors, answer=answer):
                data = self.run_form(completion_html(2, editors), [answer], submit=True)
                self.assertFalse(any(name.startswith("answerEditor") for name in data))
                self.assertEqual(data["pyFlag"], "1")

    def test_legacy_field(self):
        html = completion_html(1, "").replace('name="tiankongsize123"', 'name="answer123"')
        data = self.run_form(html, ["甲"])
        self.assertEqual(data["answer123"], "甲")

    def test_bad_cache_and_incomplete_provider_fall_back_to_ai(self):
        question = decode_questions_info(f'<form>{completion_html(2, "")}</form>')["questions"][0]
        ai = AI()
        ai.config_set({"endpoint": "https://example.invalid/v1", "key": "test", "model": "test"})
        first = Tiku()
        first._query = Mock(return_value="一个答案")
        chain = TikuFallback([first, ai])
        with tempfile.TemporaryDirectory() as directory, patch("api.providers.models.OpenAI") as client:
            ai.init_tiku()
            cache = Path(directory) / "cache.json"
            cache.write_text(json.dumps({"测试题____": "旧答案"}), encoding="utf-8")
            create = client.return_value.chat.completions.create
            choice = Mock()
            choice.message.content = '{"Answer": ["甲", "乙"]}'
            create.return_value.choices = [choice]
            with patch.object(CacheDAO, "DEFAULT_CACHE_FILE", str(cache)):
                self.assertEqual(chain.query(question), "甲\n乙")
            self.assertIn("2 空", create.call_args.kwargs["messages"][0]["content"])
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8"))["测试题____"], "甲\n乙")
