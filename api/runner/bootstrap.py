# -*- coding: utf-8 -*-


from getpass import getpass

from api.answer import Tiku
from api.base import Account, Chaoxing
from api.exceptions import LoginError
from api.logger import logger
from api.tiku_bank import (
    DEFAULT_BANK_PATH,
    DEFAULT_CACHE_PATH,
    LocalBank,
    split_paths,
)

from .courses import stdin_is_interactive
from .settings import describe_tiku_config, str_to_bool


def _credential_shape(value, name: str) -> str:
    """脱敏地描述一个凭据的"形状", 用于排查"明明是对的却登录失败"。"""
    text = "" if value is None else str(value)
    if not text:
        return f"{name}=空"
    flags = []
    if text != text.strip():
        flags.append("首尾有空白/换行(已自动去掉)")
    if any(ord(ch) > 0x2000 for ch in text):
        flags.append("含全角字符(可能被输入法/复制带进来)")
    if text != text.lower() and text != text.upper() and any(ch.isalpha() for ch in text):
        flags.append("含大小写字母")
    if any(ch.isdigit() for ch in text):
        flags.append("含数字")
    return f"{name}长度={len(text)}" + (";" + ";".join(flags) if flags else "")


def sanitize_credentials(common_config: dict) -> dict:
    """去掉用户名/密码的首尾空白与换行(secret 粘贴常见问题), 不输出凭据。"""
    for key in ("username", "password"):
        raw = common_config.get(key)
        if raw is None:
            continue
        cleaned = str(raw).strip().replace("\r", "").replace("\n", "")
        if cleaned != str(raw):
            logger.warning("{} 含首尾空白或换行，已清理", key)
        common_config[key] = cleaned
    return common_config


def init_chaoxing(common_config, tiku_config):
    """初始化超星实例"""
    common_config = sanitize_credentials(dict(common_config))
    username = common_config.get("username", "")
    password = common_config.get("password", "")
    use_cookies = common_config.get("use_cookies", False)

    # 如果没有提供用户名密码，从命令行获取(非交互环境直接报错, 避免 CI 里挂死)
    if (not username or not password) and not use_cookies:
        if not stdin_is_interactive():
            raise LoginError(
                "缺少账号或密码, 且当前是非交互环境: 请用 -u/-p 参数或 "
                "CHAOXING_USERNAME/CHAOXING_PASSWORD 环境变量提供"
            )
        username = input("请输入你的手机号, 按回车确认\n手机号:")
        password = getpass("请输入你的密码, 按回车确认\n密码:")

    account = Account(username, password)

    if common_config.get("list_courses"):
        return Chaoxing(account=account)

    # 设置题库
    tiku = Tiku()
    tiku.config_set(tiku_config)  # 载入配置
    tiku = tiku.get_tiku_from_config()  # 载入题库
    logger.info(f"题库配置: {describe_tiku_config(tiku_config)}")
    tiku.init_tiku()  # 初始化题库
    if tiku.DISABLE:
        logger.warning("题库未启用: 章节检测将只做视频/文档等任务点")
    else:
        logger.info(f"题库已启用: {tiku.name}")

    # 检查大模型连接（如果使用的是大模型题库）
    # 根据配置文件中的 provider 判断是否为大模型题库
    provider = tiku_config.get("provider", "")
    provider_list = [name.strip() for name in str(provider).split(",") if name.strip()]
    if any(name in ["AI", "SiliconFlow"] for name in provider_list):
        check_connection = str(tiku_config.get("check_llm_connection", "true")).lower() == "true"
        if check_connection:
            logger.info(f"正在验证大模型配置 (provider={provider})...")
            if not tiku.check_llm_connection():
                if stdin_is_interactive():
                    choice = input("大模型连接检查失败，无法准确答题，是否继续运行？(Y/n): ").strip().lower()
                    # 直接回车默认继续运行
                    if choice not in ("", "y", "yes"):
                        raise RuntimeError("用户取消运行")
                    logger.info("用户选择继续运行...")
                else:
                    # 非交互(GitHub Actions 等)环境: 不阻塞等待输入, 继续走题库回退链
                    logger.warning("大模型连接检查失败, 非交互环境将继续运行, 其余题库仍会生效")

    query_delay = tiku_config.get("delay", 0)
    try:
        query_delay = float(query_delay or 0)
    except (TypeError, ValueError):
        query_delay = 0.0

    # 实例化超星API
    chaoxing = Chaoxing(account=account, tiku=tiku, query_delay=query_delay)

    return chaoxing


def export_tiku_bank(tiku_config) -> None:
    """把本次运行积累的答案缓存合并回本地题库文件(提交回仓库后, 题库会越跑越全)。

    只补新题 + 更新之前由缓存自动写进去的条目, 不覆盖人工核对过/导入的答案;
    题库文件本身解析失败时拒绝写回, 避免把用户原文件覆盖掉。
    """
    if not str_to_bool(tiku_config.get("export_bank", "false")):
        return
    try:
        bank_paths = split_paths(tiku_config.get("local_bank")) or [DEFAULT_BANK_PATH]
        bank = LocalBank(paths=bank_paths[:1])
        before = bank.load()
        for issue in bank.issues:
            logger.warning(f"题库提示: {issue}")
        cache_file = tiku_config.get("cache_file") or DEFAULT_CACHE_PATH
        result = bank.import_cache(cache_file)
        if not result["added"] and not result["overwritten"]:
            logger.info("题库无新增或修订，跳过回写")
            return
        output = bank.save()
        if output is None:
            logger.error(f"题库文件解析失败, 为避免覆盖原文件已跳过写回: {', '.join(bank_paths)}")
            return
        logger.info(
            f"题库回写完成: 原 {before} 条, 新增 {result['added']} 条, "
            f"更新 {result['overwritten']} 条, 跳过 {result['skipped']} 条(保留题库里的答案), "
            f"现共 {len(bank)} 条 -> {output}"
        )
    except Exception as e:
        logger.error(f"题库回写失败: {e}")
