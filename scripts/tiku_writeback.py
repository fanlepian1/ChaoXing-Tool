"""将一次 Actions 运行的题库变更合并到目标分支。"""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from api.storage import write_json
from api.tiku_bank import (
    DEFAULT_BANK_PATH, DEFAULT_CACHE_PATH, LocalBank, answer_to_text, collect_entries, compact_text,
)

BANK = Path(DEFAULT_BANK_PATH)
CACHE = Path(DEFAULT_CACHE_PATH)


def git(*args, capture=False, check=True):
    return subprocess.run(
        ["git", *args], check=check, capture_output=capture, encoding="utf-8",
    )


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def checkout_json(path):
    name = path.as_posix()
    if not git("ls-tree", "--name-only", "HEAD", "--", name, capture=True).stdout:
        return {}
    return json.loads(git("show", f"HEAD:{name}", capture=True).stdout.removeprefix("\ufeff"))


def bank_entries(payload):
    return {entry["key"]: entry for entry in collect_entries(payload, source=BANK.name)}


def cache_entries(payload):
    if not isinstance(payload, dict):
        raise ValueError("缓存文件必须为 JSON 对象")
    return payload


def changes_since(base, incoming):
    return {key: value for key, value in incoming.items() if base.get(key) != value}


def apply_run_changes(base_bank, bank_changes, base_cache, cache_changes, rejected=()):
    bank = LocalBank(BANK, fuzzy=False, reload_interval=0)
    bank.load()
    if bank.failed_paths:
        raise ValueError("；".join(bank.issues))
    current_bank = {entry["key"]: entry for entry in bank}
    current_cache = cache_entries(read_json(CACHE))

    # 同一题在分支上已有更新时保留分支版本，其他题照常合并。
    blocked = {(compact_text(title), answer) for title, answer in rejected}
    imports = [entry for key, entry in bank_changes.items()
               if current_bank.get(key) == base_bank.get(key) and (key, entry["answer"]) not in blocked]
    new_cache = {key: value for key, value in cache_changes.items()
                 if current_cache.get(key) == base_cache.get(key)
                 and (compact_text(key), answer_to_text(value)) not in blocked}
    removed = False
    for title, wrong in rejected:
        if current_cache.get(title) == base_cache.get(title) == wrong:
            del current_cache[title]
            removed = True
    if imports:
        bank.merge(imports)
    result = bank.merge(new_cache, source=f"cache:{CACHE.name}", overwrite="auto")
    if imports or result["added"] or result["overwritten"]:
        if bank.save() is None:
            raise OSError(bank.last_refusal)
    if new_cache or removed:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        current_cache.update(new_cache)
        write_json(CACHE, current_cache, indent=4, newline=False)


def write_back(artifact, ref):
    if not ref.startswith("refs/heads/"):
        raise ValueError("题库只能回写到分支")
    git("check-ref-format", ref)
    if git("status", "--porcelain", capture=True).stdout:
        raise ValueError("回写需要一个干净的 checkout")

    # 进入重试前固定本轮开始时的版本和本轮产生的变更。
    base_bank = bank_entries(checkout_json(BANK))
    base_cache = cache_entries(checkout_json(CACHE))
    bank_changes = changes_since(base_bank, bank_entries(read_json(artifact / BANK.name)))
    cache_changes = changes_since(base_cache, cache_entries(read_json(artifact / CACHE.name)))
    grade_log = artifact / "graded-wrong.jsonl"
    rejected = set()
    if grade_log.is_file():
        for line in grade_log.read_text(encoding="utf-8").splitlines():
            pair = json.loads(line)
            if isinstance(pair, list) and len(pair) == 2 and all(isinstance(s, str) and s for s in pair):
                rejected.add(tuple(pair))
    if not bank_changes and not cache_changes and not rejected:
        print("本轮题库无变化")
        return

    for attempt in range(5):
        if attempt:
            time.sleep(3)
        # 每次都从远端最新版本重做合并，避免把旧快照盖到别人刚提交的题库上。
        if git("fetch", "--no-tags", "--depth=1", "origin", ref, check=False).returncode:
            continue
        git("checkout", "--detach", "FETCH_HEAD")
        apply_run_changes(base_bank, bank_changes, base_cache, cache_changes, rejected)
        if not git("status", "--porcelain", "--", str(BANK), str(CACHE), capture=True).stdout:
            print("当前分支已包含本轮变更，或已有更新的答案")
            return
        git("add", "--", *(str(path) for path in (BANK, CACHE) if path.exists()))
        git("-c", "user.name=github-actions[bot]",
            "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", "chore(tiku): 自动回写题库与答案缓存 [skip ci]")
        if git("push", "origin", f"HEAD:{ref}", check=False).returncode == 0:
            return
    raise RuntimeError("题库回写失败，已重试 5 次，请检查运行附件")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="已下载的题库状态目录")
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    args = parser.parse_args()
    write_back(args.artifact.resolve(), args.ref)


if __name__ == "__main__":
    main()
