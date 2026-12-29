from __future__ import annotations

import os

DEFAULT_BANK_PATH = "tiku/bank.json"
DEFAULT_CACHE_PATH = "tiku/cache.json"

# 题库配置的环境变量约定: CHAOXING_TIKU_XXX -> [tiku] 节里的 xxx
# GitHub Actions 只需要把 secrets 映射成这些环境变量, 密码/token 就不会进仓库
TIKU_ENV_PREFIX = "CHAOXING_TIKU_"
TIKU_ENV_ALIASES = {
    "bank": "local_bank",
    "bank_path": "local_bank",
    "local_bank_path": "local_bank",
    "cache": "cache_file",
    "cache_path": "cache_file",
    "threshold": "local_threshold",
    "fuzzy": "local_fuzzy",
    "go_auth": "go_authorization",
    "sf_key": "siliconflow_key",
    "export": "export_bank",
}

# [tiku] 配置的兜底默认值(优先级: 默认值 < config.ini < 环境变量 < 命令行)
DEFAULT_TIKU_CONFIG: dict = {
    "provider": "",  # 留空=不启用题库; auto=按已配置的凭据自动组回退链
    "submit": "false",
    "skip_answered": "false",
    "cover_rate": "0.9",
    "delay": "1.0",
    "true_list": "正确,对,√,是,true,t,yes,y,1",
    "false_list": "错误,错,×,否,不对,不正确,false,f,no,n,0",
    "local_bank": DEFAULT_BANK_PATH,
    "local_fuzzy": "true",
    "local_threshold": "0.86",
    "cache_file": DEFAULT_CACHE_PATH,
    "export_bank": "false",
}


def collect_tiku_config_from_env(env: dict = None) -> dict:
    """收集 CHAOXING_TIKU_XXX 环境变量, 转成 [tiku] 配置键。"""
    env = os.environ if env is None else env
    conf: dict = {}
    no_submit = False
    for key, value in env.items():
        if not str(key).upper().startswith(TIKU_ENV_PREFIX):
            continue
        raw = "" if value is None else str(value).strip()
        if not raw:
            continue
        name = str(key)[len(TIKU_ENV_PREFIX) :].strip().lower()
        if name == "no_submit":
            no_submit = raw.lower() in {"true", "1", "yes", "on"}
        else:
            conf[TIKU_ENV_ALIASES.get(name, name)] = raw
    if no_submit:
        conf["submit"] = "false"
    return conf
