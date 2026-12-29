# -*- coding: utf-8 -*-
import re
from difflib import SequenceMatcher

from loguru import logger

from api.answer_check import cut

_VARIANT_CHAR_MAP = str.maketrans({"⻛": "风", "⻔": "门", "⻋": "车", "⻢": "马"})
# 全角 ASCII -> 半角: 题库/卷面里的 Ａ．/Ｂ． 选项字母必须能识别,
_FULLWIDTH_MAP = str.maketrans({chr(0xFF01 + i): chr(0x21 + i) for i in range(0x5E)})
_RE_OPTION_PREFIX = re.compile(r"^[A-Za-z](?:\s*[.、:：)？）]\s*|\s+|(?=[\u4e00-\u9fff]))")
_RE_DROP_FOR_MATCH = re.compile(r'[，。！？；：,.!?;:()（）\[\]【】"“”‘’\-_/\\|]')


def normalize_text(text) -> str:
    """归一化题面/选项文本用于比较: 去选项字母前缀、去空白与标点、统一异体字与全半角、转小写。"""
    if not isinstance(text, str):
        text = str(text)
    normalized = normalize_fullwidth(text)
    normalized = normalized.translate(_VARIANT_CHAR_MAP)
    normalized = _RE_OPTION_PREFIX.sub("", normalized)
    normalized = re.sub(r"\s+", "", normalized)
    normalized = _RE_DROP_FOR_MATCH.sub("", normalized)
    return normalized.lower()


def normalize_fullwidth(text) -> str:
    """全角 ASCII(尤其是 Ａ．/Ｂ． 选项字母与全角括号)转半角。"""
    if not isinstance(text, str):
        text = str(text)
    return text.translate(_FULLWIDTH_MAP)


def get_option_text(option: str) -> str:
    """去掉选项行的字母前缀, 返回选项正文(兼容全角字母)。"""
    return _RE_OPTION_PREFIX.sub("", normalize_fullwidth(option)).strip()


def is_subsequence(a, o) -> bool:
    """a 的字符是否按顺序都出现在 o 中(用于"答案去掉字母编号后应是选项的子序列"的判定)。"""
    iter_o = iter(o)
    return all(c in iter_o for c in a)


def exact_option_letter(target: str, options: list) -> str:
    """答案与某个选项的正文完全一致时, 直接返回该选项字母, 否则返回空串。

    为什么需要它: 调用方还会用"是否是选项的子序列"逐个匹配, 遇到嵌套文本会先命中错误的选项
    (例: 选项 A「操作系统是一种系统软件」/ C「系统软件」, 答案是 C 时子序列匹配会先命中 A)。
    题库返回的答案经常是选项原文(或由字母展开而来), 这类情况必须先做精确匹配。
    """
    if not target or not options:
        return ""
    target_norm = normalize_text(target)
    if not target_norm:
        return ""
    for option in options:
        if normalize_text(get_option_text(option)) == target_norm:
            return normalize_fullwidth(option)[:1]
    return ""


def best_option_by_similarity(target: str, options: list, threshold: float = 0.8) -> str:
    """相似度兜底: 返回与 target 最接近的选项字母(低于阈值返回空串)。"""
    if not target or not options:
        return ""
    target_norm = normalize_text(target)
    if not target_norm:
        return ""

    best_letter = ""
    best_score = 0.0
    for option in options:
        option_norm = normalize_text(get_option_text(option))
        if not option_norm:
            continue
        score = SequenceMatcher(None, target_norm, option_norm).ratio()
        if score == best_score:
            best_letter = ""
        elif score > best_score:
            best_score = score
            best_letter = normalize_fullwidth(option)[:1]

    if best_letter and best_score >= threshold:
        logger.info(f"相似度兜底匹配成功: {best_letter} (score={best_score:.2f}, threshold={threshold:.2f})")
        return best_letter
    return ""


def match_option(target: str, options: list[str]) -> str:
    """先匹配整个选项或单个编号。子序列有多个候选时不按页面顺序猜测。"""
    target = normalize_fullwidth(target).strip()
    if not target:
        return ""
    if len(target) == 1 and target.isascii() and target.isalpha():
        return target.upper() if any(o[:1].upper() == target.upper() for o in options) else ""
    if letter := exact_option_letter(target, options):
        return letter
    text = get_option_text(target)
    if not text:
        return ""
    candidates = [o[0] for o in options if o and is_subsequence(text, get_option_text(o))]
    if len(candidates) == 1:
        return candidates[0]
    return best_option_by_similarity(text, options) if not candidates else ""


def choice_letters(answer: str, raw_options: str, *, multiple: bool) -> str:
    options = [line.strip() for line in normalize_fullwidth(raw_options).splitlines() if line.strip()]
    answer = normalize_fullwidth(answer).strip()
    if not multiple:
        return match_option(answer, options)
    if exact := exact_option_letter(answer, options):
        return exact
    if re.fullmatch("[A-Z]{2,}", answer):
        parts = list(answer)
    else:
        parts = cut(answer) or []
    matches = [match_option(part, options) for part in parts]
    return "".join(sorted(set(matches))) if all(matches) else ""
