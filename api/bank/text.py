from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

# 题干首部的题号 / 题型标签 / 分值后缀, 这些与题目本身无关, 归一化时去掉。
#
# 注意: 题号**必须带分隔符或括号**才算题号。否则 "3D打印技术" 会被削成 "d打印技术",
# "1921年中国共产党成立" 会变成 "年中国共产党成立" —— 这样不同题目会归一化成同一个 key,
# 导致精确匹配假命中(静默给出错误答案), 而且导入/保存时还会把两道题合并成一条。
_RE_LEADING_NUMBER = re.compile(
    r"^\s*(?:"
    r"[（(\[]\s*\d{1,4}\s*[)）\]]"  # (1) / （12） / [3]
    r"|\d{1,4}\s*[、.．,，:：]"  # 1、 / 12. / 3：
    r"|\d{1,4}\s*[)）\]]"  # 1) / 2） / 3]
    r"|第\s*\d{1,4}\s*题"  # 第3题
    r")\s*(?![0-9])"  # "3.5GHz" 这种小数不算题号
    # 注意: 刻意**不**处理 "3.5 题干" 这种小节编号 —— 它和 "3.5 英寸是几厘米"
    # 这类"内容是小数"的题干无法区分, 处理了就必然错答, 宁可漏配(交给包含式模糊兜底)。
)
# 题型标签: 只有括号里是**题型词**或**短编号**时才当标签剥掉。
# 否则 "[0,1]区间上的函数" / "【0,1】区间上的函数有界" / "【2024】大事记" 这种题面会被削成同一个 key,
# 造成精确匹配假命中(静默错答案)与导入时丢题 —— 这与题号过度删减是同一类事故。
# 说明: 括号里的纯数字只认 1~3 位(题号/序号), 4 位很可能是年份(内容)所以保留。
_LABEL_WORDS = (
    r"(?:单选题|多选题|判断题|填空题|简答题|选择题|多项选择题|单项选择|多项选择|不定项选择题|"
    r"名词解释|论述题|计算题|分析题|单选|多选|判断|填空|简答|选择|题目|题干)"
)
_RE_TAG = re.compile(
    r"^\s*(?:"
    r"【\s*(?:\d{1,3}|" + _LABEL_WORDS + r")\s*】"
    r"|\[\s*(?:\d{1,3}|" + _LABEL_WORDS + r")\s*\]"
    r"|[（(]\s*(?:\d{1,3}|" + _LABEL_WORDS + r")\s*[)）]"
    r")\s*"
)
_RE_SCORE_SUFFIX = re.compile(r"\s*[（(]\s*\d+(?:\.\d+)?\s*分\s*[)）]\s*$")
# 分值也可能出现在题面**开头**(题库导出常见: "（2.0分）下列说法正确的是")
_RE_SCORE_PREFIX = re.compile(r"^\s*[（(]\s*\d+(?:\.\d+)?\s*分\s*[)）]\s*")
_RE_VARIANT = str.maketrans({"⻛": "风", "⻔": "门", "⻋": "车", "⻢": "马", "⺠": "民", "⻓": "长"})
# 全角 ASCII -> 半角
_FULLWIDTH = str.maketrans({chr(0xFF01 + i): chr(0x21 + i) for i in range(0x5E)})
_WHITESPACE_RE = re.compile(r"\s+")

# 中文/全角标点先规范化成 ASCII 对应物, 再分类:
#   6—4 与 6-4 视为同一题、3。14 与 3.14 视为同一题、1、2 与 1,2 视为同一题;
#   (0,1) 与 [0,1] 的差异保留(【】是 [] 的中文写法, 视为同一种括号)
_CANONICALIZE = {
    "\u3002": ".",
    "\u3001": ",",
    "\u00b7": ".",
    "\uff0e": ".",
    "\u2014": "-",
    "\u2013": "-",
    "\u2212": "-",
    "\u2010": "-",
    "\u2011": "-",
    "\u3010": "[",
    "\u3011": "]",
    "\u3014": "[",
    "\u3015": "]",
}
# 波浪号在中文里是范围号(3～5), 统一成连字符; 必须在 _FULLWIDTH 之前处理,
# 否则它会被转成 ASCII 的 `~`(承载语义的字符), 导致 a～b 与 ab 不再匹配
_PRE_CANONICALIZE = str.maketrans({"\uff5e": "-", "\u301c": "-"})
# 纯格式噪音: 精确匹配时直接丢弃
_DROP_CHARS = frozenset(" \t\r\n\u3000\u2026\uff5e\u2027「」『』《》")
# 引号类: 平时是格式噪音(「“一带一路”」), 但夹在数字中间时算内容(3“5 不能等于 35)
_QUOTE_CHARS = frozenset("\"'“”‘’`")
# 括号类: 精确匹配时保留(区分 (0,1) 与 [0,1]), 模糊匹配时允许两边"只有括号不同"
_NOISE_CHARS = frozenset("()[]{}（）〈〉")
# 承载语义的 ASCII 运算符
_SIGNIFICANT_CHARS = frozenset("+-*/=%&|^_~@#$<>")
# 句读/数值共用的一批标点: ?/! 永远算句读; . , : ; 只在"两侧都是数字"或
# "两侧都是 ASCII 字母数字"时算内容(3.5 / 1,2 / 点(x,y)), 否则算句读丢弃
_SENTENCE_PUNCT = frozenset("?!")
# 运算符: 与 ?/! 相邻时说明它们在运算符里(如 !=、<=), 不能当句读丢掉
_OPERATOR_CHARS = frozenset("=<>+-*/%")
_AMBIGUOUS_PUNCT = frozenset(".,:;")


# 纯文本题库的行分隔符(按优先级)与题型别名
def _is_word_char(ch: str) -> bool:
    """词字符: 字母/数字/汉字等, 归一化后原样保留。"""
    return ch.isalnum()


def compact_text(text: Any) -> str:
    """把题面归一化成**无损**的精确匹配键。

    步骤: 去题号/题型标签/分值 -> 统一异体字与全半角 -> 中文标点规范化 -> 去空白;
          词字符(字母/数字/汉字)原样保留; 句读标点丢弃; 括号/运算符等编码成 `~<十六进制>,`。

    为什么 token 要带分隔符: 键里数字与 a-f 是**原样保留**的, 若 token 不以分隔符结束,
    正则会把后面的内容字符一起吞掉(`~283~2e5~29` 会被读成 `~283`), 导致签名与宽松形式被破坏。
    """
    if text is None:
        return ""
    s = str(text).translate(_PRE_CANONICALIZE).translate(_FULLWIDTH).strip()
    for _ in range(3):
        new = _RE_TAG.sub("", s)
        new = _RE_LEADING_NUMBER.sub("", new)
        new = _RE_SCORE_PREFIX.sub("", new)
        new = _RE_SCORE_SUFFIX.sub("", new)
        if new == s:
            break
        s = new
    s = s.translate(_RE_VARIANT)
    s = _WHITESPACE_RE.sub("", s)
    chars = [_CANONICALIZE.get(ch, ch) for ch in s.lower()]
    parts = []
    length = len(chars)
    for index, ch in enumerate(chars):
        if _is_word_char(ch):
            parts.append(ch)
            continue
        if ch in _DROP_CHARS:
            continue
        if ch in _SENTENCE_PUNCT:
            # 问号/叹号平时是句读(题末问号不影响题目身份), 但 `!=`、`<=` 这种运算符,
            # 以及 `1?2` 这种夹在数字之间的, 都算内容 —— 否则 5!=3 会与 5=3 合并
            prev_ch = chars[index - 1] if index > 0 else ""
            next_ch = chars[index + 1] if index + 1 < length else ""
            operator_neighbour = prev_ch in _OPERATOR_CHARS or next_ch in _OPERATOR_CHARS
            if operator_neighbour or (prev_ch.isdigit() and next_ch.isdigit()):
                parts.append(f"~{ord(ch):x},")
            continue
        if ch in _QUOTE_CHARS:
            prev_ch = chars[index - 1] if index > 0 else ""
            next_ch = chars[index + 1] if index + 1 < length else ""
            if prev_ch.isdigit() and next_ch.isdigit():
                parts.append(f"~{ord(ch):x},")
            continue
        if ch in _AMBIGUOUS_PUNCT:
            prev_ch = chars[index - 1] if index > 0 else ""
            next_ch = chars[index + 1] if index + 1 < length else ""
            both_digits = prev_ch.isdigit() and next_ch.isdigit()
            both_ascii_word = (
                prev_ch.isascii() and prev_ch.isalnum() and next_ch.isascii() and next_ch.isalnum()
            )
            if both_digits or both_ascii_word:
                parts.append(f"~{ord(ch):x},")
            continue
        parts.append(f"~{ord(ch):x},")
    return "".join(parts)


def _tokens(key: str) -> list[str]:
    """取回精确键里的编码 token(带分隔符, 不会吞掉后面的内容字符)。"""
    return re.findall(r"~([0-9a-f]{1,6}),", key)


def _token_char(token: str) -> str | None:
    try:
        code = int(token, 16)
    except (TypeError, ValueError):
        return None
    if code < 0 or code > 0x10FFFF:
        return None
    return chr(code)


@lru_cache(maxsize=8192)
def loose_key(key: str) -> str:
    """精确键 -> 只保留词字符的宽松形式(用于模糊匹配)。"""
    return re.sub(r"~[0-9a-f]{1,6},", "", key)


@lru_cache(maxsize=8192)
def noise_signature(key: str) -> str:
    """格式噪音(括号类)签名: 用于区分"只有括号种类不同"的不同题目。"""
    return "".join(f"~{token}," for token in _tokens(key) if _token_char(token) in _NOISE_CHARS)


@lru_cache(maxsize=8192)
def significant_signature(key: str) -> str:
    """承载语义的标点签名(运算符 + 紧邻数字的数值标点): 只要不同就判为不同题目。"""
    return "".join(f"~{token}," for token in _tokens(key) if _token_char(token) not in _NOISE_CHARS)


def _is_ascii_word(ch: str) -> bool:
    return bool(ch) and ch.isascii() and ch.isalnum()


_NEGATION_CHARS = frozenset("不非无未没别勿")


def _containment_changes_polarity(shorter: str, longer: str) -> bool:
    """包含匹配多出来的那段是否含否定词。

    '不属于面向对象语言的是' 完整包含了 '属于面向对象语言的是', 但两者答案正好相反 ——
    中文切口没有"词边界"可以判, 所以用否定词做护栏。
    """
    start = longer.find(shorter)
    if start < 0:
        return False
    extra = longer[:start] + longer[start + len(shorter) :]
    return any(ch in _NEGATION_CHARS for ch in extra)


def _containment_cuts_word(shorter: str, longer: str) -> bool:
    """包含匹配是否切在 ASCII 字母数字串中间(那种匹配不可信:
    'm 是什么单位' 是 'cm 是什么单位' 的子串, 但两道题答案不同)。"""
    start = longer.find(shorter)
    if start < 0:
        return False
    end = start + len(shorter)
    cut_left = start > 0 and _is_ascii_word(longer[start - 1]) and _is_ascii_word(longer[start])
    cut_right = end < len(longer) and _is_ascii_word(longer[end - 1]) and _is_ascii_word(longer[end])
    return cut_left or cut_right


def clean_title(text: Any) -> str:
    """清理题面里与题目无关的部分(题号/题型标签/分值), 但保留原文(含标点)。

    用于写入缓存或发给第三方题库前的预处理: 题号与分值经常导致外部题库匹配失败,
    而标点(尤其全角标点)是题库索引的一部分, 这里刻意不做转换。
    """
    if text is None:
        return ""
    s = str(text).strip()
    for _ in range(3):
        new = _RE_TAG.sub("", s)
        new = _RE_LEADING_NUMBER.sub("", new)
        new = _RE_SCORE_PREFIX.sub("", new)
        new = _RE_SCORE_SUFFIX.sub("", new)
        if new == s:
            break
        s = new
    return s.strip()
