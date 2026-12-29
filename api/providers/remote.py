import re
import threading
import time
from typing import Optional

import requests

from api.logger import logger

from .core import Tiku


class TikuYanxi(Tiku):
    # 言溪题库实现
    def __init__(self) -> None:
        super().__init__()
        self.name = "言溪题库"
        self.api = "https://tk.enncy.cn/query"
        self.token = None
        self._token_index = 0  # token队列计数器
        self._times = 100  # 查询次数剩余, 初始化为100, 查询后校对修正

    def _query(self, q_info: dict):
        res = requests.get(
            self.api,
            params={
                "question": q_info["title"],
                "token": self.token,
                # 'type':q_info['type'], #修复478题目类型与答案类型不符（不想写后处理了）
                # 没用，就算有type和options，言溪题库还是可能返回类型不符，问了客服，type仅用于收集
            },
            timeout=15,
        )
        if res.status_code == 200:
            res_json = res.json()
            if not res_json["code"]:
                # 如果是因为TOKEN次数到期, 则更换token
                if self._times == 0 or "次数不足" in res_json["data"]["answer"]:
                    logger.info("TOKEN查询次数不足, 将会更换并重新搜题")
                    self._token_index += 1
                    self.load_token()
                    # 重新查询
                    return self._query(q_info)
                logger.error(
                    f"{self.name}查询失败:\n\t剩余查询数{res_json['data'].get('times', f'{self._times}(仅参考)')}:\n\t消息:{res_json['message']}"
                )
                return None
            self._times = res_json["data"].get("times", self._times)
            return res_json["data"]["answer"].strip()
        else:
            logger.error(f"{self.name}查询失败:\n{res.text}")
        return None

    def load_token(self):
        token_list = str(self._conf.get("tokens") or "").split(",")
        token_list = [item.strip() for item in token_list if item.strip()]
        if not token_list:
            logger.error(f"{self.name}未配置 tokens, 已停用该题库")
            self.DISABLE = True
            return
        if self._token_index >= len(token_list):
            # TOKEN 用完
            logger.error("TOKEN用完, 请自行更换再重启脚本")
            raise PermissionError(f"{self.name} TOKEN 已用完, 请更换")
        self.token = token_list[self._token_index]

    def _init_tiku(self):
        self.load_token()


class TikuGo(Tiku):
    # GO题（网课小工具题库）实现
    def __init__(self) -> None:
        super().__init__()
        self.name = "GO题（网课小工具题库）"
        self.api = "https://q.icodef.com/wyn-nb?v=4"
        self._headers = {"Authorization": "", "Content-Type": "application/x-www-form-urlencoded"}
        self._request_lock = threading.Lock()
        self._last_request_time = 0.0
        self._min_interval = 1.0
        self._retry_times = 3
        self._retry_backoff = 1.2

    def _sleep_for_next_request(self) -> None:
        with self._request_lock:
            now = time.time()
            wait_time = max(0.0, self._last_request_time + self._min_interval - now)
            self._last_request_time = now + wait_time
        if wait_time > 0:
            time.sleep(wait_time)

    def _mark_request_finished(self) -> None:
        with self._request_lock:
            self._last_request_time = time.time()

    def _request_question(self, question: str, attempt: int) -> Optional[requests.Response]:
        try:
            self._sleep_for_next_request()
            res = requests.post(
                self.api, data={"question": question}, headers=self._headers, verify=True, timeout=15
            )
            self._mark_request_finished()
            return res
        except requests.exceptions.RequestException as e:
            logger.error(f"{self.name}查询异常 ({attempt}/{self._retry_times}): {e}")
            self._mark_request_finished()
            return None

    def _parse_response(self, res: requests.Response) -> Optional[dict]:
        if res.status_code != 200:
            logger.error(f"{self.name}查询失败: 状态码 {res.status_code}, 响应: {res.text}")
            return None

        try:
            res_json = res.json()
        except ValueError:
            logger.error(f"{self.name}查询失败: 返回内容不是有效JSON, 响应: {res.text}")
            return None

        try:
            code = int(str(res_json.get("code", "")).strip())
        except ValueError:
            code = 0

        answer = str(res_json.get("data", "")).strip()
        msg = str(res_json.get("msg", "")).strip()
        raw_text = f"{answer} {msg}"
        is_throttled = any(key in raw_text for key in ["流控限制", "速度太快", "并发限制", "忙不过来"])
        return {
            "code": code,
            "answer": answer,
            "msg": msg,
            "is_throttled": is_throttled,
        }

    def _sleep_retry(self, attempt: int, reason: str, include_min_interval: bool = False) -> None:
        if include_min_interval:
            sleep_seconds = max(self._min_interval, self._retry_backoff * attempt)
        else:
            sleep_seconds = self._retry_backoff * attempt
        logger.warning(f"{self.name}{reason}，{sleep_seconds:.1f}s 后重试 ({attempt}/{self._retry_times})")
        time.sleep(sleep_seconds)

    @staticmethod
    def _is_placeholder_answer(answer: str, msg: str) -> bool:
        return "李恒雅" in answer or "李恒雅" in msg

    def _query(self, q_info: dict):
        title = q_info.get("title", "")
        candidates = [
            title,
            re.sub(r"^【[^】]+】\s*", "", title).strip(),
            re.sub(r"^\[[^\]]+\]\s*", "", title).strip(),
        ]
        seen = set()
        normalized_titles = []
        for item in candidates:
            if item and item not in seen:
                seen.add(item)
                normalized_titles.append(item)

        for query_title in normalized_titles:
            answer = self._query_once(query_title)
            if answer:
                return answer
        return None

    def _query_once(self, question: str) -> Optional[str]:
        for attempt in range(1, self._retry_times + 1):
            res = self._request_question(question, attempt)
            if res is None:
                if attempt < self._retry_times:
                    self._sleep_retry(attempt, "查询异常", include_min_interval=True)
                    continue
                break

            parsed = self._parse_response(res)
            if not parsed:
                return None

            code = parsed["code"]
            answer = parsed["answer"]
            msg = parsed["msg"]
            is_throttled = parsed["is_throttled"]

            if code != 1:
                if is_throttled and attempt < self._retry_times:
                    self._sleep_retry(attempt, "触发流控")
                    continue
                logger.info(f"{self.name}未命中或失败: {msg or '未知错误'}")
                return None

            if not answer:
                return None

            # GO题库在未搜到时可能在 data/msg 中返回“李恒雅正在努力撰写中...”。
            if self._is_placeholder_answer(answer, msg):
                if is_throttled and attempt < self._retry_times:
                    self._sleep_retry(attempt, "命中流控提示")
                    continue
                return None

            return answer

        return None

    def _init_tiku(self):
        self._headers["Authorization"] = self._conf.get("go_authorization", self._headers["Authorization"])
        try:
            min_interval = float(self._conf.get("go_min_interval", self._min_interval))
            if min_interval < 0:
                raise ValueError("go_min_interval must be non-negative")
            self._min_interval = min_interval
        except (TypeError, ValueError):
            logger.warning(f"{self.name}配置 go_min_interval 无效，使用默认值 {self._min_interval}")

        try:
            retry_times = int(self._conf.get("go_retry_times", self._retry_times))
            if retry_times < 1:
                raise ValueError("go_retry_times must be >= 1")
            self._retry_times = retry_times
        except (TypeError, ValueError):
            logger.warning(f"{self.name}配置 go_retry_times 无效，使用默认值 {self._retry_times}")

        try:
            retry_backoff = float(self._conf.get("go_retry_backoff", self._retry_backoff))
            if retry_backoff < 0:
                raise ValueError("go_retry_backoff must be non-negative")
            self._retry_backoff = retry_backoff
        except (TypeError, ValueError):
            logger.warning(f"{self.name}配置 go_retry_backoff 无效，使用默认值 {self._retry_backoff}")
