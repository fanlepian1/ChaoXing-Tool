<p align="center">
  <img src="images/logo.png" alt="ChaoXing-Tool" width="156" height="156">
</p>

# ChaoXing-Tool

学习通（超星）的刷课脚本，可以在本地运行，也可以用 GitHub Actions。支持账号密码、Cookie 和扫码登录，可按课程或班级选择范围，处理视频、音频、文档、阅读、直播和章节检测。章节检测可以查本地题库，按需接入第三方题库或大模型。

## 从旧版更新

继续使用 Python 3.13、原来的命令行参数和 `config.ini`。保留 `tiku/` 下的文件即可，无需迁移或清空缓存。模块划分和测试入口见 [开发说明](api/README.md)。

- `jobs` 控制并行章节数，每章按顺序处理任务点。同一轮内重试章节时，跳过有标识且已成功的任务点。
- 缺失或无法匹配的选项留空。即使有空题，只要达到配置的提交门槛，仍可能交卷。需要全部匹配才交卷时，请将 `cover_rate` 设为 `1.0`。提交回执不明确时请先在平台检查结果。
- `--list-courses` 跳过题库初始化、模型连通性检查和题库导出。Actions 的 `dry_run=true` 也会跳过导入和回写。
- 登录二维码默认留在本地文件或运行日志中。只有明确开启上传时才会发送到外部图床。

## 在 GitHub Actions 中运行

1. Fork 本仓库。在你的仓库里打开 **Settings → Secrets and variables → Actions → New repository secret**，添加 `CHAOXING_USERNAME`（学习通手机号）和 `CHAOXING_PASSWORD`（学习通密码）。也可以用下文的 [扫码和 Cookie 登录](#扫码和-cookie-登录)。
2. 打开 **Actions → 刷课 → Run workflow**，选择 `main`。第一次可以把 `dry_run` 设为 `true`，先确认能登录、能看到课程列表。正式运行时，如果只想查询章节检测答案，把 `submit` 设为 `false`。
3. 打开这次运行的 **Summary**，可以看到题库条数和日志里的命中、覆盖率记录。完整日志可以从 **Artifacts** 下载。

运行摘要还会列出各门课程的章节处理结果，包括待处理、未开放和失败的章节。平台上的最终进度以学习通页面为准。完整记录在日志附件的 `run-report.json` 中，本地运行时也可以加 `--report run-report.json` 导出。

课程名称和课程 ID 可能出现在日志或附件里。如果需要限制访问，可以把项目放到自己的私有仓库中运行。

### 指定课程

先用 `dry_run=true` 跑一次，从日志里的课程表或附件 `courses.txt` 查 `courseId`。运行时填写 `course_list`，多个 ID 用英文逗号分隔，也可以存到 `CHAOXING_COURSE_LIST`。`courseId` 和 `classId` 都能用。两处都留空时会处理账号下的全部课程。

### 扫码和 Cookie 登录

如果想在 Actions 里直接扫码，把 `login` 设为 `qr`。打开「准备登录」步骤的日志，用学习通 App 扫码并确认登录。二维码刷新后请看「等待扫码」步骤。开启 `qr_upload=true` 会把二维码发给外部图床，并在摘要中显示图片。请限制日志的访问权限。等待时间默认是 300 秒。

也可以在本地用 Chrome 或 Edge 扫码，把 Cookie 留给后续运行使用。先克隆仓库，在仓库目录下执行：

```bash
python -m pip install -r requirements.txt
python -m pip install playwright
python scripts/qr_login.py --browser
python scripts/qr_login.py --export-cookie
python scripts/qr_login.py --check-cookie
```

把 `--export-cookie` 打印的那一行存为 `CHAOXING_COOKIE`。默认的 `auto` 模式优先使用 Cookie。Cookie 失效时，如果配置了账号密码，脚本会尝试用密码登录。

### 运行参数

| 参数 | 用法 | 留空时 |
| --- | --- | --- |
| `course_list` | 指定课程，多个 ID 用英文逗号分隔 | 读 `CHAOXING_COURSE_LIST`，再留空则处理全部课程 |
| `provider` | 指定题库，如 `TikuLocal` 或 `TikuLocal,TikuGo` | 读 `TIKU_PROVIDER`，默认 `auto` |
| `submit` | 设为 `true` 后，覆盖率达标才提交章节检测 | 读 `TIKU_SUBMIT`，默认 `false` |
| `skip_answered` | 勾选后保留已填答案，只查询空题 | `false` |
| `speed` | 视频倍速，范围 1–2 | 读 `CHAOXING_SPEED`，默认 1 |
| `jobs` | 同时处理的章节数 | 读 `CHAOXING_JOBS`，默认 4 |
| `login` | `auto`、`qr`、`cookie` 或 `password` | `auto` |
| `qr_timeout` | `login=qr` 时等待扫码的秒数 | 300 |
| `qr_upload` | 允许将二维码上传至外部图床 | `false` |
| `bank_url` | 运行前导入题库，填写文件直链 | 跳过导入 |
| `dry_run` | 设为 `true` 时只登录并列出课程 | `false` |
| `resume_left` | 最多自动续跑几轮，填 0 关闭，范围 0–99 | 8 |

**长课自动续跑**。每轮从工作流开始计时，约 5 小时 30 分钟后暂停，留出时间上传日志和回写题库。还有任务时，回写成功后会在同一分支启动下一轮，沿用选课、倍速和提交等设置。`bank_url` 只在首轮导入。下一轮沿用上一轮的登录会话，跳过已完成的章节，从学习通最后记录的视频进度继续，可能重播一小段。

默认最多跑 9 轮（首轮加 8 次续跑）。正常结束、手动取消、工作流失败或只列课程都不会自动开下一轮。手动启动时请把 `resume_from` 留空。

**多账号续跑**。首轮可以用 Cookie、密码或扫码登录。到点后，工作流把本轮的 Cookie、选课列表和提交设置加密保存为单独的附件，保留 1 天。续跑只读上一轮指定的附件，不会重新读取账号、密码或 Cookie 的 Secrets。即使中途换了账号，原任务也不会跟着换。会话失效或附件校验失败时会停止，请用原账号重新发起任务。

Fork 后如果要自动续跑，需要在仓库的 Actions Secrets 里单独设置 `CHAOXING_RESUME_KEY`。安装依赖后，在本地用 `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` 生成一次，妥善保管，运行中不要更换。没有这个密钥时只跑首轮。

工作流默认手动触发。如果想定时运行，取消 [工作流文件](.github/workflows/main.yml) 中 `schedule` 段的注释，并把 `schedule:` 与 `workflow_dispatch:` 对齐。示例 `0 0 * * *` 对应北京时间每天 08:00。也可以按需启用 `push` 段。不同课程可以同时运行，题库回写会排队合并。

## 题库

`provider=auto` 默认先查本地题库，再查 GO题。配置了其他来源时，依次尝试言溪、TikuAdapter、硅基流动和 OpenAI 兼容接口。

| 来源 | Actions Secret |
| --- | --- |
| [言溪](https://tk.enncy.cn/) | `TIKU_TOKENS` |
| [TikuAdapter](https://github.com/DokiDoki1103/tikuAdapter) | `TIKU_URL` |
| 硅基流动 | `TIKU_SILICONFLOW_KEY` |
| OpenAI 兼容接口 | `TIKU_ENDPOINT`、`TIKU_KEY`、`TIKU_MODEL` |

`submit=true` 时，脚本先提交，再按题目 ID 核对逐题批改结果。提交回执缺少明细时，会再读取一次批改页。只有明确判对或拿到满分的新答案才会写入 `tiku/cache.json`。错题、部分得分、待批改和无法匹配的题都不会新增缓存。只看到总分也不会推算单题对错。

`submit=false` 时只保存草稿，仍会缓存查到的答案，未经批改。Actions 会把新增缓存合并到 `tiku/bank.json`。如果提交后发现旧缓存与错答一致，脚本会清掉这条缓存，保留题库里原有的记录和别人刚修订的答案。

`skip_answered` 默认关闭。打开后，已填写的题目不再搜题或调用 AI，完整答案计入覆盖率。多空题只填了一部分时，保留整题原样，整份测验只存草稿。若全部填完且开启了 `submit`，脚本仍会按提交设置交卷。

本地可在 `config.ini` 的 `[tiku]` 下设置 `skip_answered=true`，也可以用环境变量 `CHAOXING_TIKU_SKIP_ANSWERED=true` 或命令行参数 `--tiku-skip-answered true`。

章节检测的默认提交门槛是 90%，可以用 `TIKU_COVER_RATE` 调整，例如填 `0.9`。如果章节检测没有提交，先在运行摘要里看 `submit` 的取值和实际覆盖率。

### 导入和维护

支持 UTF-8（含 BOM）编码的 JSON、JSONL、CSV、制表符分隔文本，以及 `题目----答案` 和 `题目$$答案`。在 Actions 中可以用 `bank_url` 导入，也可以在本地运行这些命令：

```bash
python scripts/tiku_tool.py stats
python scripts/tiku_tool.py lookup -q "某道题"
python scripts/tiku_tool.py import --input 题库.json
python scripts/tiku_tool.py export
python scripts/tiku_tool.py import --input 修订题库.json --sync-cache
python scripts/tiku_tool.py cache clear
```

`export` 将缓存合并到题库。用 `--sync-cache` 导入修订时会同步对应的缓存。`cache clear` 只清理缓存。批量导入时，缺失、无法解析或没有有效题目的输入会阻止本批次写入。配置多个本地题库时，后加载的同题答案优先，自动导出只向第一个文件合并缓存。

## 本地运行

安装依赖，把 [config_template.ini](config_template.ini) 复制为 `config.ini`，填好账号和需要的选项后运行：

```bash
python -m pip install -r requirements.txt
python main.py --config config.ini
```

如果本地已有 `cookies.txt`，可以加 `--use-cookies`。命令行扫码可运行 `python scripts/qr_login.py`。需要上传二维码时显式加 `--upload`。只想查看课程列表时加 `--list-courses`。`python main.py --help` 可以查看全部命令行参数。

同一项配置同时在多处设置时，按默认值、`config.ini`、环境变量、命令行参数的顺序覆盖。

## 排查问题

- **账号密码正确，但还是登录失败。** 先检查 Secrets 里有没有粘进引号或全角字符。短时间内多次登录失败时，可以稍后再试，或改用扫码登录。
- **提示找不到指定课程。** 用 `dry_run=true` 重新列出课程，对照 `courseId` 或 `classId`。手动运行时的 `course_list` 优先于 Secret。

## 测试

```bash
python -m unittest discover -s tests -t .
```

GitHub Actions 的「项目自检」工作流也会运行这组测试，结果可以在该工作流的日志里查看。

## 赞助

如果这个脚本对你有用，欢迎扫码赞赏。

![赞赏码](images/reward.png)
