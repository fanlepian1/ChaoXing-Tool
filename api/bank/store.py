from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterable, Iterator
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from api.storage import write_json

from .formats import (
    JSON_SUFFIXES,
    _entry_from_question_answer,
    _path_key,
    _read_text,
    collect_entries,
    load_bank_file_with_stats,
    split_paths,
)
from .settings import DEFAULT_BANK_PATH, DEFAULT_CACHE_PATH
from .text import (
    _containment_changes_polarity,
    _containment_cuts_word,
    clean_title,
    compact_text,
    loose_key,
    noise_signature,
    significant_signature,
)


class LocalBank:
    """本地题库: 多文件加载 + 精确/模糊匹配 + 可写回。

    匹配策略(逐级放开, 但**默认不会给出错答案**):
        1. 精确匹配: 归一化后完全一致 —— 覆盖题号/标签/分值/标点/全半角/空白差异;
        2. 包含匹配(fuzzy): 归一化后一方完整包含另一方, 且长度比例 >= contain_rate。
           只允许"多几个字/少几个字"的差异(例如题库题面比卷面多了"下列哪一项"),
           不允许中间替换 —— 因为"世界上最大的洋/洲"这类仅差一字的不同题目
           必须判为不命中, 否则会提交错误答案;
        3. 相似度匹配(similarity, 默认关闭): difflib 比率 >= threshold 且带歧义保护。
           开启后对截断严重的 OCR 题面更友好, 但存在"仅差一两字的不同题目"误配风险,
           需要用户自己权衡。
    """

    def __init__(
        self,
        paths: Any = None,
        fuzzy: bool = True,
        threshold: float = 0.9,
        contain_rate: float = 0.75,
        similarity: bool = False,
        min_length: int = 5,
        reload_interval: float = 5.0,
    ) -> None:
        self.paths = [Path(p) for p in (split_paths(paths) or [DEFAULT_BANK_PATH])]
        self.fuzzy = bool(fuzzy)
        self.similarity = bool(similarity)
        self.min_length = max(1, int(min_length or 1))
        try:
            self.threshold = min(1.0, max(0.5, float(threshold)))
        except (TypeError, ValueError):
            self.threshold = 0.9
        try:
            self.contain_rate = min(1.0, max(0.5, float(contain_rate)))
        except (TypeError, ValueError):
            self.contain_rate = 0.75
        self.reload_interval = max(0.0, float(reload_interval or 0))

        self._lock = threading.RLock()
        self._exact: dict[str, dict] = {}
        self._originals: dict[str, tuple[dict, Any]] = {}
        self._loaded_at = 0.0
        self._mtimes: dict[str, float] = {}
        self.loaded_files: list[str] = []
        self.issues: list[str] = []  # 加载时发现的问题(坏 JSON / 空答案条目), 供上层提示
        self.failed_paths: set[str] = set()  # 解析失败的文件: 绝不能被 save() 覆盖掉
        self.last_refusal: str | None = None  # 最近一次 save() 被安全规则拦住的原因

    # ------------------------------------------------------------------ load
    def load(self, force: bool = True) -> int:
        """加载题库, 返回本次加载后的题库条目数。

        加载过程中发现的问题(坏 JSON / 答案为空的条目)会记录在 self.issues 里,
        由上层打日志提示, 而不是静默忽略。
        """
        issues: list[str] = []
        failed_paths: set[str] = set()
        with self._lock:
            self._originals.clear()
            entries: list[dict] = []
            loaded_files: list[str] = []
            for path in self.paths:
                file_entries, stats = load_bank_file_with_stats(path, originals=self._originals)
                if stats.get("unsupported"):
                    issues.append(f"{path}: 题库结构无法识别，拒绝覆盖")
                    failed_paths.add(_path_key(path))
                if stats.get("read_error"):
                    issues.append(f"{path}: 读取失败，拒绝覆盖 ({stats['read_error']})")
                    failed_paths.add(_path_key(path))
                if path.suffix.lower() == ".jsonl" and stats.get("skipped_lines"):
                    issues.append(f"{path}: 有 {stats['skipped_lines']} 行损坏，保留可读条目，拒绝覆盖")
                    failed_paths.add(_path_key(path))
                if stats.get("bad_json"):
                    issues.append(f"{path}: 是 JSON 但解析失败(文件可能被截断或损坏), 已跳过该文件")
                    failed_paths.add(_path_key(path))
                if stats.get("empty_file"):
                    issues.append(f"{path}: 是 0 字节空文件(可能上次写入被中断), 已跳过并拒绝覆盖该文件")
                    failed_paths.add(_path_key(path))
                if stats.get("skipped_empty"):
                    failed_paths.add(_path_key(path))
                    issues.append(
                        f"{path}: 有 {stats['skipped_empty']} 条题目答案为空, 已跳过(建议在题库里补齐或删掉)"
                    )
                if file_entries:
                    entries.extend(file_entries)
                    loaded_files.append(str(path))
                try:
                    self._mtimes[str(path)] = path.stat().st_mtime
                except OSError:
                    self._mtimes.pop(str(path), None)
            # 只保留一个有序索引。重复题以最后一次加载为准，查询和保存使用同一份数据。
            self._exact = {entry["key"]: entry for entry in entries}
            self._loaded_at = time.time()
            self.loaded_files = loaded_files
            self.issues = issues
            self.failed_paths = failed_paths
            return len(self._exact)

    def _maybe_reload(self) -> None:
        if self.reload_interval <= 0:
            return
        if time.time() - self._loaded_at < self.reload_interval:
            return
        changed = False
        for path in self.paths:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = None
            if self._mtimes.get(str(path)) != mtime:
                changed = True
                break
        if changed:
            self.load(force=True)
        else:
            self._loaded_at = time.time()

    # --------------------------------------------------------------- lookup
    def lookup(self, question: Any, qtype: str | None = None) -> str | None:
        """查询答案: 精确 -> 包含式模糊 -> (可选)相似度兜底。"""
        key = compact_text(question)
        if not key:
            return None
        with self._lock:
            self._maybe_reload()
            entry = self._exact.get(key)
            if entry:
                return entry["answer"]
            if not self.fuzzy or len(key) < self.min_length:
                # 过短的题目只允许精确命中: 一字之差就可能是完全不同的题
                return None

            query_loose = loose_key(key)
            query_noise = noise_signature(key)
            query_significant = significant_signature(key)
            if len(query_loose) < self.min_length:
                return None
            candidates: list[tuple[float, dict]] = []
            for entry in self._exact.values():
                other = entry["key"]
                if not other:
                    continue
                other_loose = loose_key(other)
                if len(other_loose) < self.min_length:
                    continue
                # 护栏 1: 两边都带格式噪音(括号/引号)但种类不同 -> 是"只有括号不同"的不同题目
                other_noise = noise_signature(other)
                if query_noise and other_noise and query_noise != other_noise:
                    continue
                # 护栏 2: 承载语义的标点(. , + - 等)只要不同就是不同题目(3.5 vs 35、1+1 vs 11)
                if query_significant != significant_signature(other):
                    continue
                score = self._contain_score(query_loose, other_loose)
                if score is None and self.similarity:
                    score = self._similarity_score(query_loose, other_loose, qtype)
                if score is not None:
                    candidates.append((score, entry))
            return self._pick_best(candidates)

    def _contain_score(self, key: str, other: str) -> float | None:
        """一方完整包含另一方时给分(只容忍多字/少字, 不容忍中间替换)。

        额外规则: 不允许切在 ASCII 字母数字串中间, 否则 'm 是什么单位' 会命中 'cm 是什么单位'。
        """
        if key == other:
            return 1.0
        if key in other:
            shorter, longer = key, other
        elif other in key:
            shorter, longer = other, key
        else:
            return None
        if _containment_cuts_word(shorter, longer):
            return None
        if _containment_changes_polarity(shorter, longer):
            return None
        rate = len(shorter) / len(longer)
        if rate < self.contain_rate:
            return None
        return 0.9 + 0.1 * rate

    def _similarity_score(self, key: str, other: str, qtype: str | None) -> float | None:
        """difflib 相似度(默认关闭): 需要用户显式接受"仅差几个字"的误配风险。"""
        max_len_gap = max(6, int(len(key) * 0.3))
        if abs(len(other) - len(key)) > max_len_gap:
            return None
        matcher = SequenceMatcher(None, key, other)
        if matcher.quick_ratio() < self.threshold:
            return None
        score = matcher.ratio()
        if score < self.threshold:
            return None
        # 安全规则: 只差一两个字的题目, 与"另一道题(正确/错误、属于/不属于 这类否定变体)"无法区分,
        # 一律判为不命中 —— 提交错误答案比不命中更糟。
        edits = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal")
        if edits <= 2:
            return None
        if qtype and self._type_of(other) == str(qtype).strip():
            score += 0.02  # 题型一致的轻微加权
        return score

    def _type_of(self, key: str) -> str | None:
        entry = self._exact.get(key)
        return entry.get("type") if entry else None

    @staticmethod
    def _pick_best(candidates: list[tuple[float, dict]]) -> str | None:
        """挑最优候选; 若两个不同答案的候选分数接近, 说明无法确定, 宁可放弃。"""
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        best_score, best_entry = candidates[0]
        for score, entry in candidates[1:]:
            if entry["answer"] != best_entry["answer"] and score >= best_score - 0.03:
                return None
        return best_entry["answer"]

    # ----------------------------------------------------------------- write
    def add(
        self, question: Any, answer: Any, qtype: Any = None, source: str | None = None, auto: bool = False
    ) -> bool:
        """加入/更新一条题目(内存中), 返回是否发生变化。

        auto=True 表示这次写入来自自动回写(缓存/外部题库), 会记录 auto_answer,
        这样下一轮能够区分"没人动过的自动答案"(可继续更新) 与"人工改过的答案"(必须保留)。
        """
        entry = _entry_from_question_answer(question, answer, qtype, source)
        if not entry:
            return False
        if auto:
            entry["auto_answer"] = entry["answer"]
        else:
            entry.pop("auto_answer", None)
        with self._lock:
            old = self._exact.get(entry["key"])
            self._exact[entry["key"]] = entry
            return old is None or old["answer"] != entry["answer"]

    def merge(self, payload: Any, source: str | None = None, overwrite: Any = True) -> dict:
        """合并任意结构的一次性题库数据。

        overwrite 三种取值:
            * True  —— 一律覆盖(用户显式 import 时的行为);
            * False —— 只补新题, 已有的一律不动;
            * "auto"(默认给 import_cache 用) —— 只覆盖**来源是缓存**的条目(它的 source 以 cache: 开头)。
              这样既不会覆盖人工核对过/导入的答案, 又不会把之前自动写错、后来搜对了的答案永久锁死。
        返回 {"added", "overwritten", "skipped", "entries"}。
        """
        added = overwritten = skipped = 0
        with self._lock:
            for entry in collect_entries(payload, source=source):
                key = entry["key"]
                old = self._exact.get(key)
                if old is not None and not self._can_overwrite(old, overwrite):
                    if old["answer"] != entry["answer"]:
                        skipped += 1
                    continue
                if overwrite is not True:
                    entry["auto_answer"] = entry["answer"]
                # collect_entries 已完成字段清洗，保留来自导入文件的 auto_answer 标记。
                self._exact[key] = entry
                changed = old is None or old["answer"] != entry["answer"]
                if old is None:
                    added += 1
                elif changed:
                    overwritten += 1
        return {"added": added, "overwritten": overwritten, "skipped": skipped, "entries": len(self)}

    @staticmethod
    def _can_overwrite(old_entry: dict, overwrite: Any) -> bool:
        if overwrite is True:
            return True
        if overwrite is False:
            return False
        # "auto": 只覆盖"上一次由系统自动写入、并且之后没人改过"的条目。
        # 判据 1: auto_answer 记录的就是上次自动写的答案, 当前答案与它不同 => 人工改过 => 不能覆盖。
        auto_answer = old_entry.get("auto_answer")
        if auto_answer is not None and str(auto_answer).strip():
            return str(old_entry.get("answer", "")).strip() == str(auto_answer).strip()
        # 判据 2: 没有 auto_answer(旧版本写出的文件, 或人工维护的条目)时**无法证明没人动过**,
        # 于是选择保护数据: 不自动覆盖。需要覆盖时用 --overwrite / import / --sync-cache 显式操作。
        return False

    def import_cache(
        self, cache_path: Any = DEFAULT_CACHE_PATH, source: str | None = None, overwrite: Any = "auto"
    ) -> dict:
        """把答案缓存(cache.json: 题目 -> 答案)合并进题库。

        默认 overwrite="auto": 只补新题 + 更新之前由缓存写进去的条目,
        保护你在题库里人工核对过的答案, 同时避免"上次写错了就永远改不回来"。
        """
        empty = {"added": 0, "overwritten": 0, "skipped": 0, "entries": len(self)}
        path = Path(cache_path)
        if not path.is_file():
            return empty
        try:
            payload = json.loads(_read_text(path))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return empty
        if not isinstance(payload, dict):
            return empty
        return self.merge(payload, source=source or f"cache:{path.name}", overwrite=overwrite)

    def export_to_cache(
        self, cache_path: Any = DEFAULT_CACHE_PATH, overwrite: bool = True, write: bool = True
    ) -> int:
        """把题库里的答案写进答案缓存(题库优先)。

        手动修订后可同步缓存，供未启用本地题库的运行使用。
        改完题库跑一次 `tiku_tool import --sync-cache` 就能让新答案立刻生效。
        返回写入(或更新)的条数。
        """
        path = Path(cache_path)
        self.last_refusal = None
        payload: dict = {}
        if path.exists() and path.suffix.lower() not in JSON_SUFFIXES:
            self.last_refusal = f"{path}: 缓存文件不是 JSON, 为避免改变文件格式已跳过写入"
            return 0
        if path.is_file():
            try:
                loaded = json.loads(_read_text(path))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                self.last_refusal = f"{path}: 缓存文件解析失败, 为避免覆盖已跳过写入"
                return 0
            if not isinstance(loaded, dict):
                self.last_refusal = f"{path}: 缓存文件不是 JSON 对象, 为避免覆盖已跳过写入"
                return 0
            payload = loaded
        written = 0
        with self._lock:
            for entry in self._exact.values():
                # 键必须与 Tiku.query 读缓存用的键一致(它会先做 clean_title 预处理),
                # 否则带题号/分值/题型标签的题库同步后依然命中不了旧条目。
                title = clean_title(entry["question"]) or entry["question"]
                if not overwrite and title in payload:
                    continue
                if payload.get(title) != entry["answer"]:
                    written += 1
                payload[title] = entry["answer"]
        if not write:
            return written
        try:
            write_json(path, payload, indent=4, newline=False)
        except OSError as exc:
            self.last_refusal = f"{path}: 写入失败({exc})"
            return 0
        return written

    def stamp_auto_answers(self, source_prefix: str = "cache:") -> int:
        """给"来源是缓存但没记 auto_answer"的旧格式条目补上 auto_answer。

        这批条目是旧版本自动回写进来的, 补上之后它们就能重新被自动纠正(否则永远按人工条目保护)。
        返回补了多少条。
        """
        stamped = 0
        prefix = str(source_prefix or "").strip().lower()
        with self._lock:
            for entry in self._exact.values():
                if entry.get("auto_answer"):
                    continue
                source = str(entry.get("source") or "").strip().lower()
                if prefix and source.startswith(prefix):
                    entry["auto_answer"] = entry["answer"]
                    stamped += 1
        return stamped

    def save(self, path: Any = None, indent: int = 2, allow_failed_overwrite: bool = False) -> str | None:
        """保存题库到文件(默认第一个路径), 返回写入的文件路径; 因保护而拒绝写入时返回 None。

        三条安全规则:
            1. 按归一化后的题面去重(后写入的答案生效), 文件不会越存越乱;
            2. 加载时解析失败的文件**拒绝写入** —— 否则回写会把用户原始题库(可能只是格式读不对)
               整个覆盖掉;
            3. 已有的非 JSON 题库文件(例如用户自己维护的 `题目----答案` 文本)**拒绝写入** ——
               题库写出永远是 JSON, 静默改写会破坏用户的文件格式。
        确认要覆盖/转换时显式传 allow_failed_overwrite=True。
        """
        target = Path(path) if path else (self.paths[0] if self.paths else Path(DEFAULT_BANK_PATH))
        with self._lock:
            self.last_refusal = None
            if _path_key(target) in self.failed_paths and not allow_failed_overwrite:
                self.last_refusal = f"{target}: 该文件加载时解析失败, 为避免覆盖已跳过写回"
                return None
            if target.is_file() and target.stat().st_size == 0 and not allow_failed_overwrite:
                self.last_refusal = f"{target}: 目标文件是 0 字节(可能是上次写入被中断), 已跳过写回"
                return None
            if target.suffix.lower() not in JSON_SUFFIXES and not allow_failed_overwrite:
                self.last_refusal = (
                    f"{target}: 非 JSON 题库文件(题库写出格式固定为 JSON), "
                    f"为避免改变你的文件格式已跳过写回; "
                    f"可先用 tiku_tool.py import 转成 .json 再作为 local_bank"
                )
                return None
            data: dict[str, Any] = {}
            for entry in self._exact.values():
                original = self._originals.get(entry["key"])
                if original and original[0] == entry:
                    data[entry["question"]] = original[1]
                    continue
                if entry.get("type") or entry.get("source") or entry.get("auto_answer"):
                    item: dict[str, Any] = {"answer": entry["answer"]}
                    if entry.get("type"):
                        item["type"] = entry["type"]
                    if entry.get("source"):
                        item["source"] = entry["source"]
                    if entry.get("auto_answer"):
                        item["auto_answer"] = entry["auto_answer"]
                    data[entry["question"]] = item
                else:
                    data[entry["question"]] = entry["answer"]
            try:
                write_json(target, data, indent=indent, lines=target.suffix.lower() == ".jsonl")
            except OSError as exc:
                self.last_refusal = f"{target}: 写入失败({exc})"
                return None
        return str(target)

    # ------------------------------------------------------------------ misc
    def __len__(self) -> int:
        with self._lock:
            return len(self._exact)

    def __iter__(self) -> Iterator[dict]:
        with self._lock:
            return iter(list(self._exact.values()))

    def stats(self) -> dict:
        with self._lock:
            return {
                "entries": len(self._exact),
                "files": list(self.loaded_files),
                "paths": [str(p) for p in self.paths],
            }


def merge_bank_files(inputs: Iterable[str | Path], output: str | Path, threshold: float = 0.9) -> dict:
    """把多个题库文件合并进一个题库文件(后加载的覆盖先加载的)。

    输出文件如果已经存在, 会先把它本身当作一个输入读进来 —— 否则"合并"会静默销毁里面原有的题目。
    """
    input_list = [str(p) for p in inputs]
    output_key = _path_key(output)
    if output_key not in {_path_key(item) for item in input_list} and Path(output).is_file():
        input_list.insert(0, str(output))
    bank = LocalBank(paths=input_list, fuzzy=False, threshold=threshold, reload_interval=0)
    bank.load()
    failed = any(item in bank.failed_paths for item in [_path_key(i) for i in input_list])
    missing = [item for item in input_list if not Path(item).is_file()]
    if missing:
        bank.issues.append(f"输入文件不存在: {', '.join(missing)}")
        failed = True
    written = None if failed else bank.save(output)
    return {
        "entries": len(bank),
        "output": written,
        "refusal": bank.last_refusal,
        "issues": list(bank.issues),
        "failed": failed,
    }
