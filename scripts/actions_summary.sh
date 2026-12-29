#!/usr/bin/env bash
set -eu

{
  printf '## 本次运行摘要\n\n'
  printf '| 项 | 值 |\n| --- | --- |\n'
  printf '| 题库 provider | `%s` |\n' "${CHAOXING_TIKU_PROVIDER:-auto}"
  printf '| 是否提交章节检测 | `%s` |\n' "${CHAOXING_TIKU_SUBMIT:-false}"
  printf '| 跳过已填题目 | `%s` |\n' "${CHAOXING_TIKU_SKIP_ANSWERED:-false}"
  printf '| 干跑 | `%s` |\n' "${DRY_RUN:-false}"
  printf '\n### 题库现状\n\n```\n'
  python scripts/tiku_tool.py stats 2>&1 || true
  printf '```\n\n### 命中与覆盖率（日志摘录）\n\n```\n'
  if [[ -f chaoxing.log ]]; then
    grep -aE '题库已启用|本地题库已加载|章节检测题库覆盖率|章节检测批改|从缓存中获取答案|获取答案失败' chaoxing.log | tail -n 25
  fi
  printf '```\n\n'
  if [[ -f run-report.json ]]; then
    python -m api.run_report run-report.json ||
      echo '::warning::无法渲染课程进度报告，请查看原始报告文件' >&2
  fi
} >> "$GITHUB_STEP_SUMMARY"
