# -*- coding: utf-8 -*-
import argparse
import pathlib

from api.tiku_bank import (
    DEFAULT_BANK_PATH,
    DEFAULT_CACHE_PATH,
)


def str_to_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def parse_args():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(
        description="ChaoXing-Tool - 学习通/超星 自动刷课(内置可积累题库)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument("--use-cookies", action="store_true", help="使用cookies登录")
    parser.add_argument(
        "--list-courses", action="store_true", help="只登录并打印课程表(courseId/classId), 不刷课"
    )
    parser.add_argument(
        "--report", type=pathlib.Path, metavar="PATH", help="把正常运行的课程和章节结果写入 JSON 报告"
    )

    parser.add_argument("-c", "--config", type=str, default=None, help="使用配置文件运行程序")
    parser.add_argument("-u", "--username", type=str, default=None, help="手机号账号")
    parser.add_argument("-p", "--password", type=str, default=None, help="登录密码")
    parser.add_argument("-l", "--list", type=str, default=None, help="要学习的课程ID列表, 以 , 分隔")
    parser.add_argument("-s", "--speed", type=float, default=None, help="视频播放倍速 (默认1, 最大2)")
    parser.add_argument("-j", "--jobs", type=int, default=None, help="并行章节数，默认 4，章内依次处理任务点")

    parser.add_argument(
        "-v",
        "--verbose",
        "--debug",
        action="store_true",
        help="启用调试模式, 输出DEBUG级别日志",
    )
    parser.add_argument(
        "-a",
        "--notopen-action",
        type=str,
        default=None,
        choices=["retry", "ask", "continue"],
        help="遇到关闭任务点时的行为: retry-重试, ask-询问, continue-继续",
    )

    parser.add_argument("--auto-sign", action="store_true", help=argparse.SUPPRESS)

    # ---------------- 题库配置(命令行优先级最高, 方便 GitHub Actions 直接传参) ----------------
    tiku_group = parser.add_argument_group("题库")
    tiku_group.add_argument(
        "--tiku-provider",
        type=str,
        default=None,
        help="题库提供方, 英文逗号分隔可组回退链, 例: TikuLocal,TikuGo,TikuYanxi; "
        "auto=按已配置的凭据自动组链",
    )
    tiku_group.add_argument("--no-tiku", action="store_true", help="强制关闭题库")
    tiku_group.add_argument(
        "--tiku-submit",
        type=str_to_bool,
        default=None,
        nargs="?",
        const=True,
        help="是否提交章节检测答案(true/false)",
    )
    tiku_group.add_argument(
        "--tiku-skip-answered",
        type=str_to_bool,
        default=None,
        nargs="?",
        const=True,
        help="跳过已填写的题目并保留原答案，默认 false",
    )
    tiku_group.add_argument("--tiku-cover-rate", type=float, default=None, help="最低题库覆盖率")
    tiku_group.add_argument("--tiku-delay", type=float, default=None, help="每题查询间隔(秒)")
    tiku_group.add_argument("--tiku-tokens", type=str, default=None, help="言溪/LIKE知识库的 token, 逗号分隔")
    tiku_group.add_argument("--tiku-url", type=str, default=None, help="TikuAdapter(自建)接口地址")
    tiku_group.add_argument("--tiku-endpoint", type=str, default=None, help="AI 题库的 OpenAI 兼容 Endpoint")
    tiku_group.add_argument("--tiku-key", type=str, default=None, help="AI 题库的 API Key")
    tiku_group.add_argument("--tiku-model", type=str, default=None, help="AI 题库的模型名")
    tiku_group.add_argument(
        "--tiku-go-authorization", type=str, default=None, help="GO题解除限流的 Authorization"
    )
    tiku_group.add_argument("--tiku-siliconflow-key", type=str, default=None, help="硅基流动 API Key")
    tiku_group.add_argument(
        "--tiku-local-bank", type=str, default=None, help=f"本地题库文件, 逗号分隔(默认 {DEFAULT_BANK_PATH})"
    )
    tiku_group.add_argument("--tiku-local-api", type=str, default=None, help="自建题库接口地址(TikuLocal 用)")
    tiku_group.add_argument(
        "--tiku-cache-file", type=str, default=None, help=f"答案缓存文件(默认 {DEFAULT_CACHE_PATH})"
    )
    tiku_group.add_argument(
        "--tiku-export-bank", action="store_true", help="运行结束后把本次积累的答案缓存合并回本地题库文件"
    )
    tiku_group.add_argument(
        "--tiku-opt",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="任意 [tiku] 配置项, 可重复, 例: --tiku-opt local_threshold=0.9",
    )

    return parser.parse_args()
