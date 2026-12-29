# -*- coding: utf-8 -*-
"""本地题库引擎。

职责:
    1. 加载/保存本地题库文件(默认 ``tiku/bank.json``), 支持一个或多个题库文件;
    2. 题目文本归一化 + 精确匹配 + 相似度模糊匹配, 用于命中题库里题面略有差异的题目;
    3. 与 ``cache.json``(运行时自动积累的答案缓存)互转, 让题库可以持续长大。

题库文件支持的几种写法(可以混用, 也可以是这些结构的列表)::

    {                                    # 1. 最简: 题目 -> 答案
        "题干内容": "A"
    }

    {                                    # 2. 带元信息
        "题干内容": {"answer": "A", "type": "single", "source": "xxx"}
    }

    [                                    # 3. TikuAdapter / 常见导出结构
        {"question": "题干", "answer": ["A", "B"]},
        {"title": "题干", "answer": "对"}
    ]

本模块只依赖标准库, 方便单测与独立脚本(scripts/tiku_tool.py)复用。
"""

from api.bank.settings import (
    DEFAULT_BANK_PATH as DEFAULT_BANK_PATH,
    DEFAULT_CACHE_PATH as DEFAULT_CACHE_PATH,
    DEFAULT_TIKU_CONFIG as DEFAULT_TIKU_CONFIG,
    TIKU_ENV_PREFIX as TIKU_ENV_PREFIX,
    TIKU_ENV_ALIASES as TIKU_ENV_ALIASES,
    collect_tiku_config_from_env as collect_tiku_config_from_env,
)
from api.bank.text import (
    compact_text as compact_text,
    clean_title as clean_title,
    loose_key as loose_key,
    noise_signature as noise_signature,
    significant_signature as significant_signature,
)
from api.bank.formats import (
    answer_to_text as answer_to_text,
    collect_entries as collect_entries,
    split_paths as split_paths,
    load_bank_file as load_bank_file,
    load_bank_file_with_stats as load_bank_file_with_stats,
    parse_text_entries as parse_text_entries,
    parse_bank_text as parse_bank_text,
    looks_like_json as looks_like_json,
    looks_like_json_fragment as looks_like_json_fragment,
    JSON_SUFFIXES as JSON_SUFFIXES,
    TEXT_TYPE_ALIASES as TEXT_TYPE_ALIASES,
    TEXT_SEPARATORS as TEXT_SEPARATORS,
    _path_key as _path_key,
)
from api.bank.store import LocalBank as LocalBank, merge_bank_files as merge_bank_files
