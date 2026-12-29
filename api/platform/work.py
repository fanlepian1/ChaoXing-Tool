"""章节检测的生命周期。仅获取表单可以重试，提交回执不明确时停下核对。"""

import time
from dataclasses import dataclass, field

import requests

from api.answer import Tiku
from api.answer_check import completion_count, completion_parts
from api.decode import decode_questions_info
from api.logger import logger
from api.run_window import checkpoint
from api.tiku_bank import clean_title
from api.work_grades import receipt_grades, review_grades

from .options import choice_letters
from .types import StudyResult

WORK_URL = "https://mooc1.chaoxing.com/mooc-ans/api/work"
SAVE_URL = "https://mooc1.chaoxing.com/mooc-ans/work/addStudentWorkNew"
HEADERS = {
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Origin": "https://mooc1.chaoxing.com",
}


def work_params(_course, _job, _job_info):
    return {
        "api": "1",
        "workId": _job["jobid"].replace("work-", ""),
        "jobid": _job["jobid"],
        "originJobId": _job["jobid"],
        "needRedirect": "true",
        "skipHeader": "true",
        "knowledgeid": str(_job_info["knowledgeid"]),
        "ktoken": _job_info["ktoken"],
        "cpi": _job_info["cpi"],
        "ut": "s",
        "clazzId": _course["clazzId"],
        "type": "",
        "enc": _job["enc"],
        "mooc2": "1",
        "courseid": _course["courseId"],
    }


def answer_fields(question: dict, answer: str | None, tiku: Tiku) -> dict:
    if not answer:
        return {}
    key = f"answer{question['id']}"
    kind = question["type"]
    if kind == "completion":
        fields = question.get("blank_fields", [key])
        count = completion_count(fields, question["title"])
        parts = completion_parts(answer, count)
        if not fields or not parts:
            return {}
        values = [" ".join(parts)] if len(fields) == 1 else parts
        return dict(zip(fields, values, strict=True))
    if kind in ("single", "multiple"):
        answer = choice_letters(answer, question["options"], multiple=kind == "multiple")
    elif kind == "judgement":
        answer = "true" if tiku.judgement_select(answer) else "false"
    return {key: answer} if answer else {}


@dataclass
class WorkForm:
    data: dict
    items: list[dict]
    pending: dict | None
    attempts: dict = field(default_factory=dict)
    preserved: int = 0
    partial: bool = False

    def fill(self, tiku: Tiku, delay: float):
        for q in self.items:
            checkpoint()
            self.data.update(q["answerField"])
            fields = q.get("blank_fields")
            if existing := q.get("existing_answers"):
                self.data.update(existing)
                self.preserved += 1
                if fields is not None and (not fields or not set(fields).issubset(existing)):
                    self.partial = True
                continue
            if fields == [] or q["type"] == "unknown":
                self.partial = True
                continue
            if delay:
                time.sleep(delay)
                checkpoint()
            answer = tiku.query(q, pending_cache=self.pending)
            values = answer_fields(q, answer, tiku)
            if values:
                self.data.update(values)
                self.attempts[q["id"]] = (clean_title(q["title"]) or q["title"], answer)
        coverage = (self.preserved + len(self.attempts)) / len(self.items)
        logger.info("章节检测题库覆盖率： {:.0%}", coverage)
        submit = self.pending is not None and not self.partial and coverage >= tiku.COVER_RATE
        self.data["pyFlag"] = "" if submit else "1"
        if not submit and self.pending is not None:
            logger.info("存在未完整填写的题目或覆盖率不足，本次仅保存草稿")
        return submit or self.preserved < len(self.items)


class WorkService:
    def __init__(self, session: requests.Session, tiku: Tiku, delay: float):
        self.session = session
        self.tiku = tiku
        self.delay = delay

    def fetch(self, params) -> WorkForm | None:
        for wait in (0, 2, 4):
            if wait:
                time.sleep(wait)
            checkpoint()
            try:
                response = self.session.get(WORK_URL, params=params)
                if response.status_code != 200:
                    continue
                if "教师未创建完成该测验" in response.text:
                    return None
                data = decode_questions_info(response.text, read_answers=self.tiku.SKIP_ANSWERED)
                items = data.pop("questions")
                if items:
                    pending = {} if self.tiku.SUBMIT else None
                    return WorkForm(data, items, pending)
            except (requests.RequestException, ValueError) as exc:
                logger.warning("获取章节检测失败：{}", type(exc).__name__)
        return None

    def run(self, course, job, info) -> StudyResult:
        params = work_params(course, job, info)
        form = self.fetch(params)
        if form is None:
            logger.warning("未取得有效的章节检测表单")
            return StudyResult.ERROR
        if not form.fill(self.tiku, self.delay):
            return StudyResult.SUCCESS
        checkpoint()
        submitted = form.data["pyFlag"] == ""
        action = "提交" if submitted else "保存"
        try:
            response = self.session.post(SAVE_URL, data=form.data, headers=HEADERS)
            response.raise_for_status()
            receipt = response.json()
            if not isinstance(receipt, dict) or "status" not in receipt:
                raise ValueError("缺少回执状态")
        except (requests.RequestException, ValueError) as exc:
            logger.warning("无法确认{}结果，跳过重复请求：{}", action, type(exc).__name__)
            return StudyResult.UNCONFIRMED
        if str(receipt["status"]).lower() not in ("true", "1"):
            logger.error("{}答题失败", action)
            return StudyResult.ERROR
        logger.info("{}答题成功", action)
        if submitted and form.attempts:
            try:
                self.record_grades(form, params, receipt)
            except Exception as exc:
                logger.warning("已提交，无法记录批改结果：{}", type(exc).__name__)
        return StudyResult.SUCCESS

    def record_grades(self, form, params, receipt):
        grades = receipt_grades(receipt)
        if form.attempts.keys() - grades.keys():
            try:
                review = self.session.get(WORK_URL, params=params)
                if review.status_code == 200:
                    for qid, correct in review_grades(review.text, form.items).items():
                        grades[qid] = grades.get(qid, True) and correct
            except Exception as exc:
                logger.warning("未能读取批改页，未确认的答案不入库：{}", type(exc).__name__)
        count = self.tiku.cache_dao().apply_grades(form.attempts, form.pending, grades)
        wrong = sum(grades.get(qid) is False for qid in form.attempts)
        unknown = len(form.attempts.keys() - grades.keys())
        logger.info("章节检测批改：错题 {}，未确认 {}，新增缓存 {}", wrong, unknown, count)
