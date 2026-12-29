import re
from re import sub
from typing import Any, Optional

import requests

from api.logger import logger
from api.tiku_bank import (
    DEFAULT_BANK_PATH,
    DEFAULT_CACHE_PATH,
    LocalBank,
    answer_to_text,
    split_paths,
)

from .core import Tiku


class TikuLocal(Tiku):
    """本地题库(自带题库)。

    数据来源有两层, 可以同时使用:
        1. 仓库内的本地题库文件 ``tiku/bank.json``(可写多个, 英文逗号分隔), 精确/模糊匹配;
        2. 可选的自建题库接口 ``local_api``, 兼容 TikuAdapter 与常见 ``{question: ...}`` 查询接口。

    这样题库完全属于你自己: 不依赖第三方额度、不会被限流, 每次运行积累的答案还能通过
    ``main.py --tiku-export-bank`` 回写进本地题库, 越跑越准。

    可用配置项(写在 [tiku] 节或环境变量 CHAOXING_TIKU_XXX):
        local_bank        本地题库文件, 逗号分隔(默认 tiku/bank.json)
        local_fuzzy       是否启用模糊匹配(默认 true)
        local_threshold   模糊匹配阈值 0.5~1.0(默认 0.86)
        local_api         自建题库接口地址, 留空则只用本地文件
        local_api_method  请求方式 GET/POST(默认 POST)
        local_api_timeout 接口超时秒数(默认 8)
        export_bank       运行结束后是否把答案缓存合并回本地题库(默认 false)
    """

    def __init__(self, config_path: Optional[str] = None) -> None:
        super().__init__(config_path)
        self.name = "本地题库"
        self.bank: Optional[LocalBank] = None
        self._api_url = ""
        self._api_method = "POST"
        self._api_timeout = 8.0

    # ------------------------------------------------------------ 初始化
    @staticmethod
    def _as_bool(value, default: bool = False) -> bool:
        if value is None:
            return default
        return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}

    def _init_tiku(self):
        conf = self._conf or {}
        bank_paths = split_paths(conf.get("local_bank")) or [DEFAULT_BANK_PATH]
        fuzzy = self._as_bool(conf.get("local_fuzzy"), True)
        similarity = self._as_bool(conf.get("local_similarity"), False)
        try:
            threshold = float(conf.get("local_threshold", 0.9))
        except (TypeError, ValueError):
            logger.warning(f"{self.name}配置 local_threshold 无效, 使用默认值 0.9")
            threshold = 0.9
        try:
            contain_rate = float(conf.get("local_contain_rate", 0.75))
        except (TypeError, ValueError):
            logger.warning(f"{self.name}配置 local_contain_rate 无效, 使用默认值 0.75")
            contain_rate = 0.75
        try:
            min_length = int(conf.get("local_min_length", 5))
        except (TypeError, ValueError):
            min_length = 8
        try:
            self._api_timeout = float(conf.get("local_api_timeout", 8))
        except (TypeError, ValueError):
            self._api_timeout = 8.0

        self._api_url = str(conf.get("local_api") or "").strip()
        self._api_method = str(conf.get("local_api_method") or "POST").strip().upper()

        self.bank = LocalBank(
            paths=bank_paths,
            fuzzy=fuzzy,
            threshold=threshold,
            contain_rate=contain_rate,
            similarity=similarity,
            min_length=min_length,
        )
        count = self.bank.load()
        for issue in getattr(self.bank, "issues", []):
            logger.warning(f"{self.name}题库提示: {issue}")
        if count:
            logger.info(
                f"{self.name}已加载 {count} 条题目: {', '.join(bank_paths)}"
                f" (模糊匹配={'开' if fuzzy else '关'}"
                f"{', 相似度兜底=开, 阈值=' + str(threshold) if similarity else ''}"
                f", 包含比例={contain_rate})"
            )
        else:
            logger.warning(
                f"{self.name}题库文件为空或不存在: {', '.join(bank_paths)}，"
                f"本次仅依赖答案缓存{'与自建接口' if self._api_url else ''}"
            )
        if self._api_url:
            logger.info(f"{self.name}已启用自建题库接口: {self._api_method}")
        if not count and not self._api_url:
            logger.warning(
                f"{self.name}没有任何数据来源, 建议把题库导入 {DEFAULT_BANK_PATH} "
                f"(可用 scripts/tiku_tool.py import)"
            )

    # ------------------------------------------------------------ 查询
    # 匹配形如 "A. 选项内容" / "B、选项内容" / "C) 选项内容" 的选项行
    _OPTION_LINE_RE = re.compile(r"^([A-Za-z])\s*[.、:：)）]?\s*(.*)$")

    def _option_index(self, options) -> dict:
        """把当前题目的选项解析成 {字母: 选项文本}。"""
        index: dict[str, str] = {}
        if not options:
            return index
        for line in str(options).split("\n"):
            line = line.strip()
            if not line:
                continue
            match = self._OPTION_LINE_RE.match(line)
            if match:
                letter = match.group(1).upper()
                if letter not in index:
                    index[letter] = match.group(2).strip()
        return index

    def _normalize_answer_for_question(self, answer: Optional[str], q_info: dict) -> Optional[str]:
        """按当前题目的选项把字母答案规整成**选项文本**。

        两类常见题库响应会被救回来:
            * 多选连写: "AB" -> "选项A内容\\n选项B内容"(旧逻辑会解析失败, 退化成随机作答);
            * 单个字母: "A" -> 选项A内容(交给 base.py 按当前卷面重新定位, 避免子序列误配)。
        只在每个字符都是合法选项字母时转换, 其余情况原样返回(例如题库直接存了选项原文)。
        """
        if not answer:
            return answer
        index = self._option_index(q_info.get("options"))
        if not index:
            return answer
        letters = str(answer).strip().replace(" ", "").replace("\n", "").upper()
        if not letters or len(letters) > len(index) + 2:
            return answer
        if any(ch not in index for ch in letters):
            return answer
        parts = [index[ch] or ch for ch in letters]
        normalized = "\n".join(parts)
        logger.debug(f"{self.name}字母答案已展开为选项文本: {answer} -> {normalized!r}")
        return normalized

    def query_local(self, q_info: dict) -> Optional[str]:
        """只查本地题库文件(不发网络请求)。"""
        title = str(q_info.get("title") or "")
        answer = self._lookup_bank(title)
        if not answer and q_info.get("options"):
            # 有些题库把选项一起作为索引, 再试一次"题干+选项"
            answer = self._lookup_bank(f"{title} {q_info['options']}")
        if not answer:
            return None
        return self._normalize_answer_for_question(answer, q_info)

    def _query(self, q_info: dict) -> Optional[str]:
        # Tiku.query 已执行本地查找和类型校验，此处只访问可选的外部接口。
        if not self._api_url:
            return None
        return self._normalize_answer_for_question(self._query_api(q_info), q_info)

    def _lookup_bank(self, question: str) -> Optional[str]:
        if not self.bank or not question:
            return None
        try:
            answer = self.bank.lookup(question)
        except Exception as e:
            logger.error(f"{self.name}本地查询异常: {e}")
            return None
        if answer:
            logger.info(f"{self.name}本地命中: {question[:30]}... -> {answer}")
        return answer

    def _query_api(self, q_info: dict) -> Optional[str]:
        q_type = q_info.get("type")
        type_map = {"single": 0, "multiple": 1, "completion": 2, "judgement": 3}
        payload = {
            "question": q_info.get("title", ""),
            "type": type_map.get(q_type, 4),
        }
        options = q_info.get("options")
        if options:
            payload["options"] = [
                sub(r"^[A-Za-z]\.?、?\s?", "", line) for line in str(options).split("\n") if line.strip()
            ]
        try:
            if self._api_method == "GET":
                res = requests.get(
                    self._api_url, params={"question": q_info.get("title", "")}, timeout=self._api_timeout
                )
            else:
                res = requests.post(self._api_url, json=payload, timeout=self._api_timeout)
        except requests.exceptions.RequestException as e:
            logger.error(f"{self.name}自建接口请求失败: {type(e).__name__}")
            return None
        if res.status_code != 200:
            logger.error(f"{self.name}自建接口返回异常状态码: {res.status_code}")
            return None
        try:
            payload_json = res.json()
        except ValueError:
            logger.error(f"{self.name}自建接口返回非 JSON")
            return None
        answer = self._dig_answer(payload_json)
        if answer:
            logger.info(f"{self.name}自建接口命中: {q_info.get('title', '')[:30]}... -> {answer}")
        return answer

    @classmethod
    def _dig_answer(cls, node, depth: int = 0) -> Optional[str]:
        """在任意嵌套的接口响应里挖出答案字段(多答案会完整拼起来)。"""
        if node is None or depth > 4:
            return None
        if isinstance(node, dict):
            for key in (
                "bestAnswer",
                "answer",
                "答案",
                "data",
                "result",
                "results",
                "selectedOptions",
                "answerText",
                "correctAnswer",
                "content",
            ):
                if key in node:
                    got = cls._dig_answer(node[key], depth + 1)
                    if got:
                        return got
            return None
        if isinstance(node, list):
            # 多选题接口可能返回 ["A","C"], 需要全部保留(用换行分隔)
            parts = [p for p in (cls._dig_answer(item, depth + 1) for item in node) if p]
            return "\n".join(parts) if parts else None
        if isinstance(node, (int, float)) and node in (0, 1):
            return None  # 接口里的 code/plat 之类的标志位, 不是答案
        text = answer_to_text(node)
        return text if text else None

    # ------------------------------------------------------------ 导出
    def export_cache_to_bank(
        self, cache_path: Optional[str] = None, bank_path: Optional[str] = None, overwrite: Any = "auto"
    ) -> dict:
        """把答案缓存合并回本地题库文件。

        overwrite 默认 "auto": 只补新题 + 更新之前由缓存写进去的条目, 保护你人工核对过的答案,
        同时避免"上次自动写错了就永远改不回来"。
        返回 {'added','overwritten','skipped','entries','output'}
        """
        if not self.bank:
            self.bank = LocalBank(
                paths=split_paths((self._conf or {}).get("local_bank")) or [DEFAULT_BANK_PATH]
            )
            self.bank.load()
        cache_path = cache_path or (self._conf or {}).get("cache_file") or DEFAULT_CACHE_PATH
        result = self.bank.import_cache(cache_path, overwrite=overwrite)
        output = self.bank.save(bank_path)
        result["output"] = output
        if output is None:
            logger.error(f"{self.name}题库文件解析失败, 已跳过写回(不覆盖原文件)")
        return result
