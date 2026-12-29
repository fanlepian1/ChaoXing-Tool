# 开发说明

## 从哪里开始读

`main.py` 管理一次运行的生命周期。它装配配置和通知，登录后按课程启动调度，最后写入报告并按配置回写题库。外部脚本仍可从 `api.base`、`api.answer`、`api.decode` 和 `api.tiku_bank` 导入原有的主要类和函数。

| 需要修改的行为 | 代码入口 | 对应测试 |
| --- | --- | --- |
| 参数、优先级、选课 | runner/cli.py、runner/settings.py、runner/courses.py | test_main_config、test_runner_regressions |
| 章节调度、重试和暂停 | runner/jobs.py、run_window.py、run_report.py | test_auto_resume、test_run_report |
| 登录和页面解析 | base.py、platform/session.py、platform/catalog.py、platform/cards.py | test_qr_login、test_resume_session |
| 视频与直播 | platform/media.py、live.py、live_process.py | test_video_completion |
| 测验解析、匹配、表单与批改 | platform/questions.py、platform/options.py、platform/work.py、work_grades.py | test_completion_form、test_work_grades |
| 题库来源、校验、回退 | providers/core.py、providers/__init__.py、answer_check.py | test_tiku_provider、test_ai_provider、test_wiring |
| 导入、检索、缓存与落盘 | bank/formats.py、bank/text.py、bank/store.py、bank/cache.py、storage.py | test_tiku_bank、test_storage、test_tiku_tool |
| Actions 续跑与合并 | scripts/resume_session.py、scripts/tiku_writeback.py | test_tiku_writeback、test_workflow_config |

## 数据与状态

- `bank.json` 的键是原始题目。值可以是简写答案或带 `answer`、`type`、`source`、`auto_answer` 的对象。题目归一化结果只用于内存索引。未修改的映射条目沿用原值。
- `cache.json` 保存清理后的题目到文本答案的映射。查询顺序为本地文件、缓存、外部来源。提交模式只缓存已判对的外部答案。草稿模式缓存未经批改的答案。
- 自动回写只新增题目，或修订当前答案仍与 `auto_answer` 一致的记录。写入使用同目录临时文件替换，线程锁只覆盖当前进程。不要让多个本地进程同时回写同一文件。
- 章节状态包含 `success`、`pending`、`not_open` 和 `error`。成功表示本轮处理流程完成，可能只保存了草稿。未确认的提交和视频片尾超时不会在本轮重试。
- 运行中断时已经处理的章节仍会出现在 JSON 报告中。只有到达运行时间限制的暂停才请求 Actions 续跑，续跑从平台重新读取进度。

## 验证

从仓库根目录运行以下命令。测试使用本地模拟服务和临时目录，无需提供真实账号。Windows 上的工作流调度测试可使用安装在默认位置的 Git Bash。

```bash
python -m unittest discover -s tests -t .
python scripts/tiku_tool.py stats
python main.py --help
```

新增题库来源时，继承 `Tiku`，按需实现 `_init_tiku`、`query_local` 或 `_query`，最后加入 `PROVIDER_REGISTRY`。通过公共的 `query` 入口测试校验、回退和缓存行为。
