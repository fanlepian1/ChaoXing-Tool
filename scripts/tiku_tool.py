#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地题库工具箱: 导入 / 合并 / 回写 / 查询自检。

把任何来源的题库(买的、别人给的、自己攒的)统一变成 ``tiku/bank.json``, 让脚本离线命中答案,
不再每题都去第三方题库付费查询。

常用命令::

    # 看一眼题库现状
    python scripts/tiku_tool.py stats --bank tiku/bank.json

    # 导入题库(支持 json / csv / txt, 格式自动识别)
    python scripts/tiku_tool.py import --bank tiku/bank.json --input 题库.json 题库.txt

    # 合并多个题库文件成一个
    python scripts/tiku_tool.py merge --bank tiku/bank.json --input a.json b.txt

    # 把这次运行攒下来的答案缓存合并进题库(越跑越准)
    python scripts/tiku_tool.py export --cache tiku/cache.json --bank tiku/bank.json

    # 自检: 某道题能不能命中
    python scripts/tiku_tool.py lookup --bank tiku/bank.json --question "以下哪个是网络协议？"

支持的文本题库行格式(分隔符任选其一, 自动识别)::

    题目内容----答案
    题目内容$$答案
    题目内容<TAB>答案
    题目内容,答案            (csv, 取第一列题目+最后一列答案)
    题目内容|答案|单选        (第三列可选: 题型)
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api.bank.formats import parse_csv
from api.storage import write_json
from api.tiku_bank import (  # noqa: E402
    DEFAULT_BANK_PATH,
    DEFAULT_CACHE_PATH,
    JSON_SUFFIXES,
    LocalBank,
    clean_title,
    collect_entries,
    looks_like_json,
    merge_bank_files,
    parse_bank_text,
)
from api.tiku_bank import parse_text_entries as parse_text_entries


def load_input(path: Path, fmt: str = "auto") -> tuple[list[dict] | dict | list, int]:
    """读取一个输入题库文件, 返回 (payload, 跳过行数)。

    `.json`/`.jsonl` 后缀或内容像 JSON 的文件: JSON 解析失败就报错返回空(绝不退化成文本解析,
    否则会把截断 JSON 片段当题目/答案导入); 其余按纯文本解析。
    """
    if not path.is_file():
        raise InputParseError(f"{path} 不存在")
    try:
        raw = path.read_text(encoding="utf-8-sig")
        if fmt == "auto" and path.suffix.lower()==".csv" and not looks_like_json(raw):
            return parse_csv(raw)
    except (UnicodeError, OSError, csv.Error) as exc:
        raise InputParseError(f"{path} 读取失败: {exc}") from exc
    is_json_name = path.suffix.lower() in JSON_SUFFIXES
    if path.suffix.lower() == ".jsonl" and fmt == "auto":
        entries_jsonl: list[dict] = []
        bad = 0
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries_jsonl.extend(collect_entries(json.loads(line), source=path.name))
            except json.JSONDecodeError:
                bad += 1
        if bad:
            print(f"[tiku_tool] {path}: 跳过 {bad} 行无法解析的 JSON", file=sys.stderr)
        if bad and not entries_jsonl:
            raise InputParseError(f"{path} 的每一行都不是合法 JSON, 不是行分隔 JSON 题库")
        return entries_jsonl, bad
    use_json = fmt == "json" or (fmt == "auto" and (is_json_name or looks_like_json(raw)))
    if fmt == "text":
        use_json = False
    if use_json:
        try:
            return json.loads(raw), 0
        except json.JSONDecodeError as e:
            if is_json_name or fmt == "json":
                raise InputParseError(f"{path} 是 JSON 但解析失败({e})")
            # 后缀不是 .json: 纯文本题库的第一行经常是 "[单选题]…", 不能整份丢掉
            credible, skipped = parse_bank_text(raw)
            if credible:
                return credible, skipped
            raise InputParseError(f"{path} 既不是合法 JSON 也解析不出题目(可能文件被截断)")
    return parse_bank_text(raw)



def _report_bank_issues(args) -> None:
    """把题库/缓存文件的加载问题打出来(而不是静默忽略)。"""
    bank = LocalBank(paths=args.bank, fuzzy=False, reload_interval=0)
    bank.load()
    for issue in bank.issues:
        print(f"[tiku_tool] 提示: {issue}", file=sys.stderr)


def cmd_stats(args) -> int:
    bank = LocalBank(paths=args.bank, fuzzy=False, reload_interval=0)
    count = bank.load()
    for issue in bank.issues:
        print(f"[tiku_tool] 提示: {issue}", file=sys.stderr)
    if bank.failed_paths:
        return 1
    if count == 0 and Path(args.bank).is_file():
        raw = re.sub(r"\s+", "", Path(args.bank).read_text(encoding="utf-8-sig"))
        if raw in ("", "{}", "[]", "null"):
            # 空题库是正常状态(新仓库、或还没跑过一轮), 不是错误
            print(f"[tiku_tool] 题库为空({args.bank}), 跑一轮后会自动积累题目")
            return 0
        print(f"[tiku_tool] 警告: {args.bank} 存在但解析出 0 条题目, 请检查文件内容", file=sys.stderr)
        return 1
    info = bank.stats()
    print(f"题库文件: {', '.join(info['paths'])}")
    print(f"  实际加载文件: {', '.join(info['files']) or '(空)'}")
    print(f"  题目总数: {count}")
    cache = Path(args.cache)
    if cache.is_file():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8-sig") or "{}")
            print(f"答案缓存: {cache} ({len(cached) if isinstance(cached, dict) else 0} 条)")
        except (ValueError, OSError):
            print(f"答案缓存: {cache} (无法解析)")
    else:
        print(f"答案缓存: {cache} (不存在)")
    return 0


def cmd_lookup(args) -> int:
    bank = LocalBank(paths=args.bank, fuzzy=not args.no_fuzzy, threshold=args.threshold,
                     contain_rate=args.contain_rate, similarity=args.similarity, reload_interval=0)
    count = bank.load()
    for issue in bank.issues:
        print(f"[tiku_tool] 提示: {issue}", file=sys.stderr)
    print(f"[tiku_tool] 已加载 {count} 条题目")
    if not count:
        return 1
    answer = bank.lookup(args.question)
    if answer:
        print(f"命中: {answer}")
        return 0
    shown = clean_title(args.question) or args.question
    print(f"未命中: {shown[:60]}{'...' if len(shown) > 60 else ''}")
    if args.add:
        if not sys.stdin or not sys.stdin.isatty():
            print("[tiku_tool] 非交互环境无法交互补录, 请用 import 维护题库", file=sys.stderr)
            return 1
        try:
            answer_input = input("请手动输入该题答案(留空放弃): ").strip()
        except EOFError:
            print("[tiku_tool] 输入已结束, 放弃补录", file=sys.stderr)
            return 1
        if answer_input:
            bank.add(args.question, answer_input, source="manual")
            if bank.save() is None:
                print(bank.last_refusal, file=sys.stderr)
                return 1
            print("已写入题库")
            return 0
    return 1


def _check_output_target(args) -> str | None:
    """--output 指向已存在的题库时默认拒绝, 免得静默覆盖用户的另一份题库(--force 显式确认)。"""
    output = getattr(args, "output", None)
    if not output or getattr(args, "force", False):
        return None
    out_path = Path(output)
    if out_path.is_file() and out_path.resolve() != Path(args.bank).resolve():
        return (f"{out_path} 已存在, 为避免覆盖它已停止(--force 确认覆盖, "
                f"或先用 merge 合并两份题库)")
    return None


class InputParseError(Exception):
    """输入题库文件无法解析(而不是"里面没有题目")。"""


def cmd_import(args) -> int:
    refusal = _check_output_target(args)
    if refusal:
        print(f"[tiku_tool] {refusal}", file=sys.stderr)
        return 1
    bank = LocalBank(paths=args.bank, fuzzy=False, reload_interval=0)
    before = bank.load()
    total_added = total_skipped = total_skipped_lines = 0
    failed_inputs: list[str] = []
    empty_inputs: list[str] = []
    for item in args.input:
        try:
            payload, skipped_lines = load_input(Path(item), args.format)
        except InputParseError as e:
            print(f"[tiku_tool] 跳过无法解析的输入: {e}", file=sys.stderr)
            failed_inputs.append(str(item))
            continue
        recognized = len(collect_entries(payload))
        if recognized == 0:
            empty_inputs.append(str(item))
            print(f"[tiku_tool] 警告: {item} 解析成功但没有识别出任何题目(结构可能不被支持)",
                  file=sys.stderr)
        total_skipped_lines += skipped_lines
        result = bank.merge(payload, source=Path(item).name)
        total_added += result["added"]
        total_skipped += result["skipped"]
        print(f"[tiku_tool] {item}: 新增 {result['added']} 条, 更新 {result['overwritten']} 条")
    if failed_inputs:
        print("[tiku_tool] 有 %d 个输入文件没能解析, 请检查后重试: %s"
              % (len(failed_inputs), ", ".join(failed_inputs)), file=sys.stderr)
        return 1
    if empty_inputs:
        print("[tiku_tool] 有 %d 个输入文件没导入任何题目: %s"
              % (len(empty_inputs), ", ".join(empty_inputs)), file=sys.stderr)
        return 1
    if args.dry_run:
        print(f"[tiku_tool] dry-run: 题库 {before} -> {before + total_added} 条(未写盘)")
        return 0
    output = bank.save(args.output or args.bank)
    if output is None:
        print(f"[tiku_tool] 已跳过写回: {bank.last_refusal or args.bank}\n          (想写到别的文件请用 --output x.json)", file=sys.stderr)
        return 1
    print(f"[tiku_tool] 题库已保存: {output} ({before} -> {len(bank)} 条, "
          f"跳过 {total_skipped_lines} 行)")
    cache_failed = False
    if args.sync_cache:
        synced = bank.export_to_cache(args.cache)
        if bank.last_refusal:
            print(f"[tiku_tool] 缓存同步失败: {bank.last_refusal}", file=sys.stderr)
            cache_failed = True
        else:
            print(f"[tiku_tool] 已把题库答案写入缓存: {args.cache}(更新 {synced} 条), "
                  f"避免旧缓存继续优先返回旧答案")
    return 1 if cache_failed else 0


def cmd_merge(args) -> int:
    # merge_bank_files 会把已存在的输出文件也当成输入, 所以不会丢掉 --bank 里原有的题目
    result = merge_bank_files(args.input, args.bank, threshold=0.9)
    for issue in result.get("issues", []):
        print(f"[tiku_tool] 提示: {issue}", file=sys.stderr)
    if result.get("failed"):
        print("[tiku_tool] 有输入文件解析失败, 合并结果不完整, 已返回非零", file=sys.stderr)
        return 1
    if result["output"] is None:
        print(f"[tiku_tool] 已跳过写回: {result.get('refusal') or args.bank}\n          (想写到别的文件请用 --bank x.json)", file=sys.stderr)
        return 1
    print(f"[tiku_tool] 合并完成: {result['entries']} 条 -> {result['output']}")
    return 0


def cmd_export(args) -> int:
    refusal = _check_output_target(args)
    if refusal:
        print(f"[tiku_tool] {refusal}", file=sys.stderr)
        return 1
    bank = LocalBank(paths=args.bank, fuzzy=False, reload_interval=0)
    bank.load()
    for issue in bank.issues:
        print(f"[tiku_tool] 提示: {issue}", file=sys.stderr)
    # --overwrite 才强制覆盖; 默认交给 "auto": 只补新题 + 更新之前由缓存写进去的条目
    result = bank.import_cache(args.cache, overwrite=True if args.overwrite else "auto")
    print(f"[tiku_tool] 缓存 {args.cache} 已合并: 新增 {result['added']} 条, "
          f"更新 {result['overwritten']} 条, 跳过 {result['skipped']} 条(题库已有答案, "
          f"用 --overwrite 可强制覆盖)")
    if args.dry_run:
        print(f"[tiku_tool] dry-run: 未写盘, 合并后应为 {len(bank)} 条")
        return 0
    output = bank.save(args.output or args.bank)
    if output is None:
        print(f"[tiku_tool] 已跳过写回: {bank.last_refusal or args.bank}\n          (想写到别的文件请用 --output x.json)", file=sys.stderr)
        return 1
    print(f"[tiku_tool] 题库已保存: {output} (共 {len(bank)} 条)")
    return 0


def cmd_dedupe(args) -> int:
    refusal = _check_output_target(args)
    if refusal:
        print(f"[tiku_tool] {refusal}", file=sys.stderr)
        return 1
    bank = LocalBank(paths=args.bank, fuzzy=False, reload_interval=0)
    before = bank.load()
    for issue in bank.issues:
        print(f"[tiku_tool] 提示: {issue}", file=sys.stderr)
    output = bank.save(args.output or args.bank)
    if output is None:
        print(f"[tiku_tool] 已跳过写回: {bank.last_refusal or args.bank}", file=sys.stderr)
        return 1
    print(f"[tiku_tool] 去重/规整完成: {before} -> {len(bank)} 条 -> {output}")
    return 0



def cmd_migrate(args) -> int:
    """旧格式题库规整: 1) 先把题库答案同步进缓存(避免人工修正被随后的自动回写覆盖)
    2) 再给"来源是缓存"的条目补 auto_answer, 让它们重新可以被自动纠正。

    顺序很关键: 先同步缓存, 缓存内容就与题库一致了; 之后即使自动回写也不会把答案改回旧的。
    """
    refusal = _check_output_target(args)
    if refusal:
        print(f"[tiku_tool] {refusal}", file=sys.stderr)
        return 1
    if not getattr(args, "sync_cache_to", None):
        print("[tiku_tool] migrate 必须显式指定 --sync-cache-to <缓存文件>, "
              "否则可能同步到你没在用的缓存却声称已对齐", file=sys.stderr)
        return 1
    args.cache = args.sync_cache_to
    bank = LocalBank(paths=args.bank, fuzzy=False, reload_interval=0)
    before = bank.load()
    for issue in bank.issues:
        print(f"[tiku_tool] 提示: {issue}", file=sys.stderr)
    if args.dry_run:
        # dry-run 绝不能写盘: 缓存会被跑课进程优先读取, 改了就等于改了运行结果
        would_sync = bank.export_to_cache(args.cache, write=False)
        stamped = bank.stamp_auto_answers()
        print(f"[tiku_tool] dry-run: 会同步 {would_sync} 条到缓存, 会给 {stamped} 条缓存来源的条目补 "
              f"auto_answer(未写盘)")
        return 0
    synced = bank.export_to_cache(args.cache)
    if bank.last_refusal:
        print(f"[tiku_tool] 缓存同步失败, 已停止: {bank.last_refusal}", file=sys.stderr)
        return 1
    stamped = bank.stamp_auto_answers()
    output = bank.save(args.output or args.bank)
    if output is None:
        print(f"[tiku_tool] 已跳过写回: {bank.last_refusal or args.bank}", file=sys.stderr)
        return 1
    print(f"[tiku_tool] 已规整 {before} 条题库: 同步 {synced} 条答案到缓存, "
          f"补 auto_answer {stamped} 条 -> {output}")
    print("[tiku_tool] 缓存在此之前已与题库对齐, 所以这些条目以后可以被自动纠正而不会退回旧答案")
    return 0


def cmd_cache(args) -> int:
    """答案缓存维护: 缓存是派生产物, 怀疑被污染时直接清掉重新积累即可。"""
    path = Path(args.cache)
    _report_bank_issues(args)
    if args.action == "stats":
        if not path.is_file():
            print(f"[tiku_tool] 缓存不存在: {path}")
            return 0
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
        except (ValueError, OSError):
            print(f"[tiku_tool] 缓存文件无法解析(可能已损坏): {path}", file=sys.stderr)
            return 1
        print(f"[tiku_tool] 缓存 {path}: {len(data) if isinstance(data, dict) else 0} 条答案")
        return 0

    # clear
    if not path.is_file():
        print(f"[tiku_tool] 缓存不存在, 无需清理: {path}")
        return 0
    if args.dry_run:
        print(f"[tiku_tool] dry-run: 会清空 {path}(文件保留, 内容写成 {{}})")
        return 0
    write_json(path, {})
    print(f"[tiku_tool] 缓存已清空: {path}(题库文件不受影响, 下一轮重新积累)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    # --bank/--cache 用 parents 共享, 在子命令前后都能写; 未提供时解析后再补默认值
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--bank", default=argparse.SUPPRESS, help=f"题库文件(默认 {DEFAULT_BANK_PATH})")
    common.add_argument("--cache", default=argparse.SUPPRESS, help=f"答案缓存文件(默认 {DEFAULT_CACHE_PATH})")

    parser = argparse.ArgumentParser(description="本地题库工具", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("stats", parents=[common], help="查看题库/缓存条数")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("lookup", parents=[common], help="查询一道题能否命中")
    p.add_argument("--question", "-q", required=True, help="题目内容")
    p.add_argument("--threshold", type=float, default=0.9, help="相似度兜底的阈值(--similarity 生效时)")
    p.add_argument("--contain-rate", type=float, default=0.75, help="包含式模糊匹配要求的最小长度比例")
    p.add_argument("--similarity", action="store_true",
                   help="启用相似度兜底(能命中截断题面, 但可能误配仅差一两字的不同题目)")
    p.add_argument("--no-fuzzy", action="store_true", help="只用精确匹配")
    p.add_argument("--add", action="store_true", help="未命中时交互式补录答案")
    p.set_defaults(func=cmd_lookup)

    p = sub.add_parser("import", parents=[common], help="导入题库(json/csv/txt)")
    p.add_argument("--input", "-i", nargs="+", required=True, help="输入文件列表")
    p.add_argument("--format", "-f", choices=["auto", "json", "text"], default="auto",
                   help="auto: .json 或内容像 JSON 时按 JSON 解析, 其余按纯文本; text 可强制按文本")
    p.add_argument("--output", "-o", default=None, help="输出题库文件(默认覆盖 --bank)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true", help="允许 --output 覆盖已存在的题库文件")
    p.add_argument("--sync-cache", action="store_true",
                   help="导入后把题库答案写进答案缓存(题库优先): 手动改过答案时用它让改动立刻生效")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("merge", parents=[common], help="合并多个题库文件")
    p.add_argument("--input", "-i", nargs="+", required=True, help="输入文件列表")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("export", parents=[common], help="把答案缓存合并回题库")
    p.add_argument("--output", "-o", default=None, help="输出题库文件(默认覆盖 --bank)")
    p.add_argument("--force", action="store_true", help="允许 --output 覆盖已存在的题库文件")
    p.add_argument("--overwrite", action="store_true",
                   help="用缓存强制覆盖题库里所有同名题目的答案(默认只补新题, 并更新之前由缓存写进去的条目)")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("dedupe", parents=[common], help="合并重复题目并规整格式")
    p.add_argument("--output", "-o", default=None)
    p.add_argument("--force", action="store_true", help="允许 --output 覆盖已存在的题库文件")
    p.set_defaults(func=cmd_dedupe)

    p = sub.add_parser("migrate", parents=[common],
                       help="旧格式题库规整: 先同步缓存, 再给缓存来源的条目补 auto_answer 让它重新可自愈")
    # 用专属参数(而不是公共 --cache): 公共参数的默认值会覆盖 set_defaults, 无法判断是否显式指定
    p.add_argument("--sync-cache-to", dest="sync_cache_to", default=None,
                   help="必填: 把题库答案同步进哪个缓存文件(不默认, 免得同步到你没在用的缓存)")
    p.add_argument("--output", "-o", default=None, help="输出文件(默认覆盖 --bank)")
    p.add_argument("--force", action="store_true", help="允许 --output 覆盖已存在的题库文件")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("cache", parents=[common], help="答案缓存维护(它是派生产物, 可直接清掉重新积累)")
    p.add_argument("action", choices=["stats", "clear"], help="stats=看条数, clear=清空")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_cache)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "bank", None):
        args.bank = DEFAULT_BANK_PATH
    if not getattr(args, "cache", None):
        args.cache = DEFAULT_CACHE_PATH
    cache = getattr(args, "sync_cache_to", None) or args.cache
    if Path(cache).resolve() in {Path(args.bank).resolve(), Path(getattr(args, "output",None) or args.bank).resolve()}:
        print("[tiku_tool] 题库和缓存不能使用同一文件", file=sys.stderr)
        return 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
