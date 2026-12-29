from __future__ import annotations

import csv
import json
import os
import re
from collections.abc import Iterable
from io import StringIO
from pathlib import Path
from typing import Any

from .text import compact_text

# 常见题库导出/接口里答案字段的别名
_ANSWER_KEYS = (
    "answer",
    "答案",
    "bestAnswer",
    "answerText",
    "correct",
    "correctAnswer",
    "right",
    "value",
    "content",
    "selectedOptions",
    "blanks",
    "isCorrect",
)
_QUESTION_KEYS = ("question", "title", "题干", "题目", "questionTitle", "stem", "queston")
_TYPE_KEYS = ("type", "questionType", "题型", "qtype")
# 这些键自身是元信息, 不能当成"题目文本"来收录
_META_KEYS = {
    str(key).strip().lower()
    for key in set(_ANSWER_KEYS) | set(_TYPE_KEYS) | {"plat", "code", "msg", "message", "times", "source"}
}

TEXT_SEPARATORS = ("----", "$$", "\t", "==>", "==", "|", " - ", "：")
TEXT_TYPE_ALIASES = {
    "single": "single",
    "单选": "single",
    "单选题": "single",
    "multiple": "multiple",
    "多选": "multiple",
    "多选题": "multiple",
    "judgement": "judgement",
    "判断": "judgement",
    "判断题": "judgement",
    "completion": "completion",
    "填空": "completion",
    "填空题": "completion",
}


def answer_to_text(answer: Any) -> str | None:
    """把各种形态的答案统一成字符串(base.py 用换行分隔多答案)。"""
    if answer is None:
        return None
    if isinstance(answer, bool):
        return "正确" if answer else "错误"
    if isinstance(answer, str):
        text = answer.strip()
        return text or None
    if isinstance(answer, (int, float)):
        return str(answer)
    if isinstance(answer, dict):
        for key in ("bestAnswer", "selectedOptions", "blanks"):
            if key in answer:
                got = answer_to_text(answer[key])
                if got:
                    return got
        if "isCorrect" in answer:
            return answer_to_text(bool(answer["isCorrect"]))
        for key in _ANSWER_KEYS:
            if key in answer:
                got = answer_to_text(answer[key])
                if got:
                    return got
        return None
    if isinstance(answer, (list, tuple)):
        parts = [p for p in (answer_to_text(item) for item in answer) if p]
        return "\n".join(parts) if parts else None
    if isinstance(answer, (set, frozenset)):
        parts = sorted(p for p in (answer_to_text(item) for item in answer) if p)
        return "\n".join(parts) if parts else None
    return str(answer).strip() or None


def _pick(mapping: dict, keys: Iterable[str]) -> Any:
    """按 keys 的顺序取值(忽略大小写): 题库导出里 `QUESTION`/`Answer`/`isCorrect` 这类混写很常见。"""
    lowered = {str(item).strip().lower(): value for item, value in mapping.items()}
    for key in keys:
        found = lowered.get(str(key).strip().lower())
        if found is not None:
            return found
    return None


def _entry_from_question_answer(
    question: Any,
    answer: Any,
    qtype: Any = None,
    source: str | None = None,
    own_source: Any = None,
    own_auto: Any = None,
) -> dict | None:
    # 注: 纯文本行里带的内部字段(_line)不会进 entry
    text = str(question).strip() if question is not None else ""
    if not text:
        return None
    ans = answer_to_text(answer)
    if not ans:
        return None
    key = compact_text(text)
    if not key:
        return None
    entry = {"question": text, "answer": ans, "key": key}
    if qtype:
        entry["type"] = str(qtype).strip()
    # 条目自带的来源优先于文件名: 它记录的是"这条答案从哪来"(cache:xxx / manual / 某个题库),
    # 被文件名覆盖掉的话, 回写时就没法区分"缓存自动写的"和"人工核对的"了
    source_value = own_source if (isinstance(own_source, str) and own_source.strip()) else source
    if source_value:
        entry["source"] = str(source_value).strip()
    if own_auto is not None and str(own_auto).strip():
        entry["auto_answer"] = str(own_auto).strip()
    return entry


def collect_entries(payload: Any, source: str | None = None, stats: dict | None = None) -> list[dict]:
    """把任意一种题库 JSON 结构摊平成 entry 列表。

    stats 传入一个 dict 时, 会写入 {"skipped_empty": 有题目但没答案的条目数},
    方便调用方提示用户"你的题库里有几条答案为空"而不是静默丢掉。
    """
    entries: list[dict] = []

    def note_skipped() -> None:
        if stats is not None:
            stats["skipped_empty"] = stats.get("skipped_empty", 0) + 1

    def walk(node: Any) -> None:
        if node is None:
            return
        if isinstance(node, dict):
            # 形如 {"question": ..., "answer": ...} 的单条记录
            q_key = _pick(node, _QUESTION_KEYS)
            a_key = _pick(node, _ANSWER_KEYS)
            if q_key is not None and a_key is not None and not isinstance(q_key, (dict, list)):
                entry = _entry_from_question_answer(
                    q_key,
                    a_key,
                    _pick(node, _TYPE_KEYS),
                    source,
                    own_source=node.get("source"),
                    own_auto=node.get("auto_answer"),
                )
                if entry:
                    entries.append(entry)
                else:
                    note_skipped()
                return  # 已当作单条记录处理完, 不能再按"题目->答案"映射扫一遍
            # 形如 {"answer": {...}, "plat": 0} 的包装
            if a_key is not None and isinstance(a_key, (dict, list)):
                walk(a_key)
                return
            # 普通映射: 题目 -> 答案
            for key, value in node.items():
                if str(key).strip().lower() in _META_KEYS:
                    continue
                if isinstance(value, (dict, list)):
                    if isinstance(value, dict):
                        inner = _pick(value, _ANSWER_KEYS)
                        if inner is not None:
                            entry = _entry_from_question_answer(
                                key,
                                inner,
                                _pick(value, _TYPE_KEYS),
                                source,
                                own_source=value.get("source"),
                                own_auto=value.get("auto_answer"),
                            )
                            if entry:
                                entries.append(entry)
                                continue
                    walk(value)
                    continue
                entry = _entry_from_question_answer(key, value, None, source)
                if entry:
                    entries.append(entry)
                else:
                    note_skipped()  # 有题目但答案为空, 记下来提示用户而不是静默丢弃
            return
        if isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return entries


def _read_text(path: Any) -> str:
    """读取文本文件, 容忍 UTF-8 BOM(Windows 记事本/Excel 另存的题库都会带 BOM)。"""
    return Path(path).read_text(encoding="utf-8-sig")


JSON_SUFFIXES = (".json", ".jsonl")


def looks_like_json(text: str) -> bool:
    """内容是否"像 JSON"。

    只看首个字符是 {/[ 是不够的: 纯文本题库的第一行经常是 "[单选题]题干----A",
    甚至带引号("[判断题]What's this----正确")。这里采用"JSON 优先 + 文本兜底"的策略:
    只要严格解析成功就按 JSON 走, 解析失败时再判断能不能当文本题库读(见 load_bank_file_with_stats),
    并且用 _looks_like_json_fragment 把"JSON 碎片"这种伪题目挡掉。
    """
    if not text:
        return False
    head = text.lstrip()[:1]
    return head in ("{", "[")


def _line_looks_like_json_junk(line: str) -> bool:
    """整行以 {/[ 开头、却又没有任何文本题库分隔符 -> 几乎肯定是坏 JSON 的碎片。"""
    stripped = str(line or "").strip()
    if not stripped or stripped[0] not in "{[":
        return False
    return not any(sep in stripped for sep in TEXT_SEPARATORS)


def looks_like_json_fragment(question: Any, line: Any = None) -> bool:
    """判断一条"题目"其实是不是被截断的 JSON 碎片(那种条目绝不能进题库)。

    只挡真正的碎片, 不误杀合法题面(例如 `[选] 关于 HTTP 的说法：正确的是`、
    `["一带一路"]指的是什么倡议`、`字典 {"a": 1} 在 Python 里叫什么`)。
    """
    text = str(question or "").strip()
    if not text:
        return True
    if line is not None and _line_looks_like_json_junk(str(line)):
        return True
    if text[0] not in "{[":  # 不以 {/[ 开头的一律当正常题目
        return False
    # {/[ 紧跟引号, 且没有闭合的括号 -> 是被截断的 JSON 片段
    if re.match(r'^\s*[\[{]\s*["\']', text):
        if text[0] == "{" and "}" not in text:
            return True
        if text[0] == "[" and "]" not in text:
            return True
        return False
    return False


def load_bank_file_with_stats(path: str | Path, *, originals: dict | None = None) -> tuple[list[dict], dict]:
    """读取题库文件, 同时回报问题(坏 JSON / 答案为空的条目数), 供上层提示用户。

    格式判定:
        * ``.json`` / ``.jsonl`` 后缀 -> 只能是 JSON, 解析失败就跳过并报 bad_json
          (绝不退化成文本解析: 截断的 JSON 会被切成"JSON 片段当题目/答案"的垃圾条目,
           那些垃圾条目还能模糊命中真题);
        * 其他后缀 -> 内容像 JSON 则按 JSON 解析, 否则按纯文本(题目----答案)解析。
    """
    stats: dict = {}
    p = Path(path)

    def read_payload(payload):
        entries = collect_entries(payload, source=p.name, stats=stats)
        if payload not in ({}, []) and not entries:
            stats["unsupported"] = True
        if originals is not None and isinstance(payload, dict):
            for entry in entries:
                title = entry["question"]
                if title in payload:
                    # 简写、额外元数据、数组答案只用于原样写回，不参与索引和比较。
                    originals[entry["key"]] = (entry.copy(), payload[title])
        return entries

    if not p.is_file():
        return [], stats
    try:
        raw = _read_text(p)
    except (OSError, UnicodeError) as exc:
        stats["read_error"] = str(exc)
        return [], stats
    if not raw.strip():
        stats["empty_file"] = True
        return [], stats

    if p.suffix.lower() == ".csv" and not looks_like_json(raw):
        try:
            rows, stats["skipped_lines"] = parse_csv(raw)
        except csv.Error as exc:
            return [], {"read_error": str(exc)}
        return collect_entries(rows, source=p.name, stats=stats), stats
    is_json_name = p.suffix.lower() in JSON_SUFFIXES
    if p.suffix.lower() == ".jsonl":
        # 行分隔 JSON: 每行一个对象/数组, 坏行跳过(其余仍然可用)
        entries_jsonl: list[dict] = []
        bad_lines = 0
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                bad_lines += 1
                continue
            entries_jsonl.extend(read_payload(item))
        if bad_lines:
            stats["skipped_lines"] = stats.get("skipped_lines", 0) + bad_lines
        if not entries_jsonl and bad_lines:
            stats["bad_json"] = True
        return entries_jsonl, stats
    if is_json_name or looks_like_json(raw):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            if is_json_name:
                stats["bad_json"] = True
                return [], stats
            # 后缀不是 .json 却以 {/[ 开头: 可能是纯文本题库(首行 [单选题]…), 也可能是截断的 JSON。
            # 试着按文本解析, 但必须把"JSON 碎片"这种伪题目挡掉, 否则会拿 JSON 片段当答案。
            text_entries, skipped = parse_bank_text(raw)
            if text_entries:
                if skipped:
                    stats["skipped_lines"] = skipped
                return collect_entries(text_entries, source=p.name, stats=stats), stats
            stats["bad_json"] = True
            return [], stats
        return read_payload(payload), stats

    entries, skipped = parse_bank_text(raw)
    if skipped:
        stats["skipped_lines"] = skipped
    if not entries:
        return [], stats
    return collect_entries(entries, source=p.name, stats=stats), stats


def load_bank_file(path: str | Path) -> list[dict]:
    """读取单个题库文件(见 load_bank_file_with_stats), 返回条目列表。"""
    entries, _stats = load_bank_file_with_stats(path)
    return entries


def parse_csv(text: str) -> tuple[list[dict], int]:
    """兼容首列题目、末列答案的旧格式，同时保留引号内的逗号、换行。"""
    rows = []
    skipped = 0
    for index, row in enumerate(csv.reader(StringIO(text), strict=True)):
        if not row or not any(field.strip() for field in row):
            continue
        if len(row) == 1:
            extra, bad = parse_bank_text(row[0])
            rows.extend(extra)
            skipped += bad
            continue
        title, answer = row[0].strip(), row[-1].strip()
        if index == 0 and title.lower() in _QUESTION_KEYS and answer.lower() in _ANSWER_KEYS:
            continue
        if not title or not answer:
            skipped += 1
            continue
        item = {"question": title, "answer": answer}
        for value in row[1:-1]:
            if kind := TEXT_TYPE_ALIASES.get(value.strip().lower()):
                item["type"] = kind
                break
        rows.append(item)
    return rows, skipped


def parse_text_entries(text: str) -> tuple[list[dict], int]:
    """解析纯文本题库, 返回 (entries, 跳过的行数)。

    支持的行格式(自动识别分隔符)::

        题目内容----答案
        题目内容$$答案
        题目内容<TAB>答案
        题目内容,答案              (csv: 第一列题目 + 最后一列答案)
        题目内容|答案|单选          (最后一列可选, 表示题型)
    """
    entries: list[dict] = []
    skipped = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        question = ""
        answer = ""
        q_type = None

        for sep in TEXT_SEPARATORS:
            if sep in line:
                head, _, tail = line.partition(sep)
                question, answer = head.strip(), tail.strip()
                # 形如 "答案|单选" 的尾列: 抽出题型
                for inner_sep in ("|", ",", "\t"):
                    if inner_sep in answer:
                        parts = [part.strip() for part in answer.split(inner_sep) if part.strip()]
                        if len(parts) >= 2 and parts[-1].lower() in TEXT_TYPE_ALIASES:
                            q_type = TEXT_TYPE_ALIASES[parts[-1].lower()]
                            answer = inner_sep.join(parts[:-1])
                        break
                break
        if not question:
            parts = [part.strip() for part in line.split(",") if part.strip()]
            if len(parts) >= 2:
                question, answer = parts[0], parts[-1]
                for part in parts[1:-1]:
                    if part.lower() in TEXT_TYPE_ALIASES:
                        q_type = TEXT_TYPE_ALIASES[part.lower()]
                        break
        if question and answer:
            entry = {"question": question, "answer": answer, "_line": line}
            if q_type:
                entry["type"] = q_type
            entries.append(entry)
        else:
            skipped += 1
    return entries, skipped


def _path_key(path: Any) -> str:
    """路径归一化(解析为绝对路径 + 统一大小写)用于比较, 避免换个写法就绕过写保护。"""
    try:
        resolved = Path(path).resolve()
    except OSError:
        resolved = Path(path)
    return os.path.normcase(str(resolved))


def parse_bank_text(raw: str) -> tuple[list[dict], int]:
    """按纯文本题库格式解析, 并过滤掉"其实是被截断的 JSON 碎片"的伪条目。

    返回 (可用条目, 被跳过的行数)。被过滤掉的伪条目也会计入跳过数, 避免"悄悄少了几道题"。
    """
    entries, skipped = parse_text_entries(raw)
    credible = [
        item for item in entries if not looks_like_json_fragment(item.get("question"), item.get("_line"))
    ]
    skipped += len(entries) - len(credible)
    return credible, skipped


def split_paths(value: Any) -> list[str]:
    """把 ``a.json,b.json`` / list / None 统一成路径列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = [str(v) for v in value]
    else:
        items = [part for part in re.split(r"[,;\n]", str(value)) if part.strip()]
    return [it.strip() for it in items if it and it.strip()]
