"""从提交回执和批改页读取逐题结果，缺失的题目视为未判分。"""

import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup

from api.tiku_bank import compact_text


def _record(grades, qid, correct):
    if qid and correct is not None:
        # 任一明确的错题标记优先，包括多空中只有一空错的情况。
        grades[qid] = grades.get(qid, True) and correct


def _score(earned, maximum=None):
    try:
        earned = Decimal(str(earned))
        if not earned.is_finite():
            return None
        if earned <= 0:
            return False
        maximum = Decimal(str(maximum))
        if maximum.is_finite() and maximum > 0:
            return earned == maximum
    except InvalidOperation:
        pass
    return None


def receipt_grades(receipt: dict) -> dict[str, bool]:
    grades = {}
    data = receipt.get("data")
    for group in (receipt, data):
        if isinstance(group, list):
            group = {"questions": group}
        if not isinstance(group, dict):
            continue
        for name in ("questions", "questionResults", "results", "questionList"):
            rows = group.get(name)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                qid = str(row.get("questionId") or row.get("qid") or row.get("id") or "")
                for flag in ("isCorrect", "correct", "isRight", "isWrong"):
                    if flag == "correct" and not isinstance(row.get(flag), bool):
                        continue  # 有些回执在 correct 中存的是参考答案
                    value = str(row.get(flag)).lower()
                    if value in ("true", "false", "1", "0"):
                        _record(grades, qid, (value in ("true", "1")) != (flag == "isWrong"))
                earned = row.get("studentScore", row.get("userScore"))
                maximum = row.get("fullScore", row.get("maxScore", row.get("totalScore")))
                if earned is not None and maximum is None:
                    maximum = row.get("score")
                _record(grades, qid, _score(earned if earned is not None else row.get("score"), maximum))
    return grades


def _title_key(title):
    return compact_text(re.sub(r"^\s*\d+\s*(?=【)", "", title))


def review_grades(html: str, questions: list[dict]) -> dict[str, bool]:
    soup = BeautifulSoup(html, "lxml")
    grades = {}
    titles = Counter(_title_key(q["title"]) for q in questions)
    unique = {_title_key(q["title"]): q["id"] for q in questions
              if titles[_title_key(q["title"])] == 1 and q["title"].strip()}
    blocks = soup.select(".singleQuesId") or soup.select(".TiMu, .questionLi, [data-question-id]")
    for block in blocks:
        qid = block.get("data-question-id") or block.get("qid") or block.get("questionid")
        if "singleQuesId" in block.get("class", []):
            qid = qid or block.get("data")
        if not qid:
            field = block.select_one('input[name="questionId"], input[name^="answertype"]')
            if field:
                qid = (field.get("value") if field["name"] == "questionId"
                       else field["name"].removeprefix("answertype"))
        if not qid:
            title = block.select_one(".Zy_TItle, .mark_name")
            if title:
                qid = unique.get(_title_key(title.get_text(strip=True)))
        if not qid:
            continue
        if block.select_one(".cuo, .bandui, .banDui, .partCorrect, .marking_wrong, .marking_half"):
            _record(grades, qid, False)
        elif block.select_one(".fr.dui, .Py_answer .dui, .marking_right"):
            _record(grades, qid, True)
        for score in block.select(".Py_answer .score, .studentScore, .mark_score, [data-student-score]"):
            raw = score.get("data-student-score", score.get_text(strip=True))
            match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:/\s*(\d+(?:\.\d+)?))?\s*分?", raw)
            if match:
                _record(grades, qid, _score(match[1], match[2] or score.get("data-full-score")))
    return grades
