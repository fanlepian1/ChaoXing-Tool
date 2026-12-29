# -*- coding: utf-8 -*-
import configparser
import math
import os
import pathlib
from typing import Any

from api.exceptions import InputFormatError
from api.logger import logger
from api.tiku_bank import (
    DEFAULT_BANK_PATH,
    DEFAULT_CACHE_PATH,
    DEFAULT_TIKU_CONFIG,
    collect_tiku_config_from_env,
    split_paths,
)

from .cli import parse_args, str_to_bool


def load_config_from_file(config_path):
    """从配置文件加载设置"""
    config = configparser.ConfigParser(interpolation=None)
    with open(config_path, encoding="utf-8-sig") as stream:
        config.read_file(stream)
    common = dict(config["common"]) if "common" in config else {}
    tiku = dict(config["tiku"]) if "tiku" in config else {}
    notify = dict(config["notification"]) if "notification" in config else {}
    for key in ("use_cookies", "verbose"):
        if key in common:
            common[key] = str_to_bool(common[key])
    return common, tiku, notify


COMMON_ENV_MAP = {
    "CHAOXING_USERNAME": "username",
    "CHAOXING_PASSWORD": "password",
    "CHAOXING_COURSE_LIST": "course_list",
    "CHAOXING_SPEED": "speed",
    "CHAOXING_JOBS": "jobs",
    "CHAOXING_NOTOPEN_ACTION": "notopen_action",
    "CHAOXING_USE_COOKIES": "use_cookies",
    "CHAOXING_VERBOSE": "verbose",
}

NOTIFICATION_ENV_MAP = {
    "CHAOXING_NOTIFY_PROVIDER": "provider",
    "CHAOXING_NOTIFY_URL": "url",
    "CHAOXING_NOTIFY_TG_CHAT_ID": "tg_chat_id",
}

TIKU_NUMERIC_KEYS = ("cover_rate", "delay", "local_threshold", "local_api_timeout")


def collect_notification_config_from_env(env: dict = None) -> dict:
    """收集推送通知相关的环境变量。"""
    env = os.environ if env is None else env
    conf: dict[str, str] = {}
    for env_key, conf_key in NOTIFICATION_ENV_MAP.items():
        raw = env.get(env_key)
        if raw is not None and str(raw).strip():
            conf[conf_key] = str(raw).strip()
    return conf


def build_tiku_config_from_args(args) -> dict:
    """把命令行里的题库参数转成 [tiku] 配置键(只收集显式传入的)。"""
    conf: dict[str, Any] = {}
    mapping = [
        ("tiku_provider", "provider"),
        ("tiku_tokens", "tokens"),
        ("tiku_url", "url"),
        ("tiku_endpoint", "endpoint"),
        ("tiku_key", "key"),
        ("tiku_model", "model"),
        ("tiku_go_authorization", "go_authorization"),
        ("tiku_siliconflow_key", "siliconflow_key"),
        ("tiku_local_bank", "local_bank"),
        ("tiku_local_api", "local_api"),
        ("tiku_cache_file", "cache_file"),
    ]
    for arg_name, conf_key in mapping:
        value = getattr(args, arg_name, None)
        if value is not None and str(value).strip():
            conf[conf_key] = str(value).strip()
    if getattr(args, "tiku_submit", None) is not None:
        conf["submit"] = "true" if args.tiku_submit else "false"
    if getattr(args, "tiku_skip_answered", None) is not None:
        conf["skip_answered"] = "true" if args.tiku_skip_answered else "false"
    if getattr(args, "tiku_cover_rate", None) is not None:
        conf["cover_rate"] = args.tiku_cover_rate
    if getattr(args, "tiku_delay", None) is not None:
        conf["delay"] = args.tiku_delay
    if getattr(args, "tiku_export_bank", False):
        conf["export_bank"] = "true"
    for item in getattr(args, "tiku_opt", None) or []:
        if "=" not in item:
            logger.warning("忽略无效的 --tiku-opt (应为 KEY=VALUE)")
            continue
        key, _, value = item.partition("=")
        key = key.strip().lower()
        if key:
            conf[key] = value.strip()
    return conf


def resolve_auto_provider(tiku_config: dict) -> str:
    """provider=auto 时, 按已配置的凭据自动组一条回退链(离线优先)。"""
    chain = ["TikuLocal"]
    if tiku_config.get("go_authorization") or str_to_bool(tiku_config.get("go_enabled", "true")):
        chain.append("TikuGo")
    if tiku_config.get("tokens"):
        chain.append("TikuYanxi")
    if tiku_config.get("url"):
        chain.append("TikuAdapter")
    if tiku_config.get("siliconflow_key"):
        chain.append("SiliconFlow")
    if tiku_config.get("endpoint") and tiku_config.get("key"):
        chain.append("AI")
    return ",".join(chain)


def resolve_tiku_config(file_config: dict = None, args=None, env: dict = None) -> dict:
    """合并题库配置并做类型归整。"""
    conf: dict[str, Any] = dict(DEFAULT_TIKU_CONFIG)
    for key, value in (file_config or {}).items():
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if not text:
                # 配置文件里的空值(模板里大量存在):
                #  - 键必须保留: AI 等 provider 会硬索引 http_proxy 这类键, 键缺失会让它初始化失败;
                #  - 但不覆盖已有默认值(例如 cache_file 仍用默认路径)。
                conf.setdefault(key, "")
                continue
            conf[key] = text
        else:
            conf[key] = value
    conf.update(collect_tiku_config_from_env(env))
    if args is not None:
        conf.update(build_tiku_config_from_args(args))

    for key in TIKU_NUMERIC_KEYS:
        if key in conf:
            try:
                value = float(conf[key])
                if not math.isfinite(value) or value < 0:
                    raise ValueError(key)
                if key in ("cover_rate", "local_threshold") and value > 1:
                    raise ValueError(key)
                if key == "local_api_timeout" and value == 0:
                    raise ValueError(key)
                conf[key] = value
            except (TypeError, ValueError):
                # 保留合理默认值, 而不是把字符串塞给 time.sleep / 比较运算
                if key in DEFAULT_TIKU_CONFIG:
                    conf[key] = float(DEFAULT_TIKU_CONFIG[key])
                    logger.warning(f"题库配置 {key} 数值无效, 已回退默认值 {conf[key]}")
                else:
                    conf.pop(key)
                    logger.warning(f"题库配置 {key} 数值无效, 已忽略")

    provider = str(conf.get("provider") or "").strip()
    if provider.lower() == "auto":
        provider = resolve_auto_provider(conf)
    if args is not None and getattr(args, "no_tiku", False):
        provider = ""
    conf["provider"] = provider
    return conf


def describe_tiku_config(tiku_config: dict) -> str:
    """生成一份脱敏后的题库配置摘要, 便于在日志/Actions 里核对。"""
    visible = set(DEFAULT_TIKU_CONFIG) | {"local_api_timeout", "check_llm_connection"}
    return ", ".join(
        f"{key}={value if key in visible else '****'}"
        for key, value in sorted(tiku_config.items())
        if value is not None and str(value).strip()
    )


def build_common_config(args, file_config: dict = None) -> dict:
    """合并 common 配置: 文件 -> 环境变量 -> 命令行。"""
    conf: dict[str, Any] = dict(file_config or {})

    for env_key, conf_key in COMMON_ENV_MAP.items():
        raw = os.environ.get(env_key)
        if raw is None or not str(raw).strip():
            continue
        value = str(raw).strip()
        if conf_key in ("speed",):
            try:
                conf[conf_key] = float(value)
            except ValueError:
                logger.warning(f"环境变量 {env_key}={value} 数值无效, 已忽略")
        elif conf_key in ("jobs",):
            try:
                conf[conf_key] = int(value)
            except ValueError:
                logger.warning(f"环境变量 {env_key}={value} 不是整数, 已忽略")
        elif conf_key in ("use_cookies", "verbose"):
            conf[conf_key] = str_to_bool(value)
        else:
            conf[conf_key] = value

    if args is not None:
        if args.username:
            conf["username"] = args.username.strip()
        if args.password:
            conf["password"] = args.password.strip()
        if args.list:
            conf["course_list"] = args.list
        if args.speed is not None:
            conf["speed"] = float(args.speed)
        if args.jobs is not None:
            conf["jobs"] = int(args.jobs)
        if args.notopen_action:
            conf["notopen_action"] = args.notopen_action
        if args.use_cookies:
            conf["use_cookies"] = True
        if args.verbose:
            conf["verbose"] = True

    conf.setdefault("use_cookies", False)
    conf.setdefault("verbose", False)
    conf.setdefault("notopen_action", "retry")
    try:
        speed = float(conf.get("speed") or 1.0)
        conf["speed"] = min(2.0, max(1.0, speed)) if math.isfinite(speed) else 1.0
    except (TypeError, ValueError):
        conf["speed"] = 1.0
    try:
        conf["jobs"] = max(1, int(conf.get("jobs", 4) or 4))
    except (TypeError, ValueError):
        conf["jobs"] = 4
    course_list = conf.get("course_list")
    if isinstance(course_list, str):
        ids = [item.strip() for item in course_list.split(",") if item.strip()]
        if course_list.strip() and not ids:
            raise InputFormatError("选课列表只有分隔符，无法确定课程范围")
        conf["course_list"] = ids
    return conf


def init_config():
    """初始化配置"""
    args = parse_args()
    if args.auto_sign:
        logger.warning("--auto-sign 是旧版未实现的参数，本次不会自动签到")

    file_common: dict = {}
    file_tiku: dict = {}
    file_notify: dict = {}
    if args.config:
        file_common, file_tiku, file_notify = load_config_from_file(args.config)
        logger.info(f"已加载配置文件: {args.config}")
    else:
        logger.info("未指定配置文件, 使用命令行参数/环境变量运行")

    common_config = build_common_config(args, file_common)
    # 把"只打印课程表"这个开关放进配置里, 免得 main() 再去引用 args(它拿不到)
    common_config["list_courses"] = bool(getattr(args, "list_courses", False))
    common_config["report_path"] = args.report
    tiku_config = resolve_tiku_config(file_tiku, args, os.environ)
    # 通知: 空值(模板里的 url=)不覆盖, 且环境变量优先级高于配置文件
    notification_config = {
        key: value for key, value in (file_notify or {}).items() if value is not None and str(value).strip()
    }
    notification_config.update(collect_notification_config_from_env())
    bank_paths = {pathlib.Path(p).resolve() for p in split_paths(tiku_config["local_bank"])}
    if pathlib.Path(tiku_config["cache_file"]).resolve() in bank_paths:
        raise InputFormatError("题库与缓存不能使用同一文件")
    if args.report:
        paths = [
            *split_paths(tiku_config["local_bank"]),
            tiku_config["cache_file"],
            DEFAULT_BANK_PATH,
            DEFAULT_CACHE_PATH,
            "tiku/rejected_completions.json",
            "config.ini",
            "cookies.txt",
            "chaoxing.log",
            args.config,
        ]
        if args.report.resolve() in {pathlib.Path(p).resolve() for p in paths if p}:
            raise InputFormatError("进度报告路径不能覆盖题库、缓存、配置或会话文件")
    return common_config, tiku_config, notification_config
