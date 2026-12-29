import json
import os
import threading
from pathlib import Path
from typing import Optional

from api.logger import logger
from api.storage import write_json


class CacheDAO:
    """
    @Author: SocialSisterYi
    @Reference: https://github.com/SocialSisterYi/xuexiaoyi-to-xuexitong-tampermonkey-proxy
    """

    DEFAULT_CACHE_FILE = os.environ.get("CHAOXING_CACHE_FILE") or "cache.json"
    _lock = threading.RLock()

    def __init__(self, file: Optional[str] = None):
        self.cache_file = Path(file or os.environ.get("CHAOXING_CACHE_FILE") or self.DEFAULT_CACHE_FILE)
        with self._lock:
            if not self.cache_file.is_file():
                try:
                    self._write_cache({})
                except OSError as exc:
                    logger.warning("无法创建缓存：{}", exc)

    def _read_cache(self) -> dict:
        """拒绝损坏或类型错误的内容，避免下次写入覆盖原始文件。"""
        if not self.cache_file.exists():
            return {}
        with self.cache_file.open(encoding="utf-8-sig") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError("答案缓存必须为 JSON 对象")
        return data

    def _write_cache(self, data: dict) -> None:
        write_json(self.cache_file, data, indent=4, newline=False)

    def get_cache(self, question: str) -> Optional[str]:
        try:
            with self._lock:
                answer = self._read_cache().get(question)
            return answer if isinstance(answer, str) else None
        except (OSError, ValueError) as exc:
            logger.warning("缓存不可读，保留原文件：{}", exc)
            return None

    def add_cache(self, question: str, answer: str) -> None:
        try:
            with self._lock:
                data = self._read_cache()
                data[question] = answer
                self._write_cache(data)
        except (OSError, ValueError) as exc:
            logger.warning("缓存未写入，保留原文件：{}", exc)

    def apply_grades(self, attempts: dict, pending: dict, grades: dict) -> int:
        """只收录本次确实使用且判对的外部答案，淘汰与错答一致的旧缓存。"""
        rejected = {(title, answer) for qid, (title, answer) in attempts.items() if grades.get(qid) is False}
        confirmed = {
            title: answer
            for qid, (title, answer) in attempts.items()
            if grades.get(qid) is True and pending.get(qid) == answer and (title, answer) not in rejected
        }
        with self._lock:
            data = self._read_cache()
            removed = False
            for title, answer in rejected:
                if data.get(title) == answer:
                    del data[title]
                    removed = True
            if confirmed or removed:
                data.update(confirmed)
                self._write_cache(data)
            # Actions 在另一个 checkout 中合并变更。明确记录错答，不能把快照中
            # 所有缺失的键都当成删除请求（缓存文件可能缺失或损坏）。
            grade_log = os.environ.get("CHAOXING_GRADE_LOG")
            if rejected and grade_log:
                with Path(grade_log).open("a", encoding="utf-8") as stream:
                    for pair in sorted(rejected):
                        stream.write(json.dumps(pair, ensure_ascii=False) + "\n")
        return len(confirmed)
