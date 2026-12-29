"""Save course processing outcomes and render the Actions summary."""

import argparse
import json
import string
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass
class ChapterReport:
    title: str
    status: str


@dataclass
class CourseReport:
    title: str
    status: str = "pending"
    chapters: list[ChapterReport] = field(default_factory=list)


@dataclass
class RunReport:
    status: str = "failed"
    courses: list[CourseReport] = field(default_factory=list)

    def write(self, path: Path) -> None:
        # Write beside the destination so readers only see complete reports.
        temporary_path = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                json.dump(asdict(self), temporary, ensure_ascii=False, indent=2)
                temporary.write("\n")
            temporary_path.replace(path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


RUN_LABELS = {"finished": "处理结束", "failed": "运行失败", "interrupted": "运行中断"}
COURSE_LABELS = {"finished": "已记录章节结果", "pending": "未开始", "started": "章节结果未完整记录"}
CHAPTER_LABELS = {"success": "处理成功", "pending": "待处理", "not_open": "未开放", "error": "失败"}
CHAPTER_REASONS = {
    "pending": "尚无处理结果",
    "not_open": "平台未开放该章节",
    "error": "章节中有任务点处理失败，详情见日志",
}
MARKDOWN_ESCAPE = str.maketrans({char: f"&#{ord(char)};" for char in string.punctuation})


def markdown_cell(value: str) -> str:
    return " ".join(value.split()).translate(MARKDOWN_ESCAPE)


def render_markdown(report: dict) -> str:
    lines = ["### 课程进度", "", f"运行状态：{RUN_LABELS[report['status']]}", ""]
    if not report["courses"]:
        lines.append("本次没有可显示的课程结果。")
        return "\n".join(lines)

    status_columns = list(CHAPTER_LABELS)
    lines.extend([
        "| 课程 | 结果记录 | " + " | ".join(CHAPTER_LABELS.values()) + " |",
        "| --- | --- | " + " | ".join("---:" for _ in status_columns) + " |",
    ])
    outstanding = []
    for course in report["courses"]:
        title = markdown_cell(course["title"])
        status = course["status"]
        counts = Counter(chapter["status"] for chapter in course["chapters"])
        cells = [str(counts[column]) if status == "finished" else "—" for column in status_columns]
        lines.append("| " + " | ".join([title, COURSE_LABELS[status], *cells]) + " |")
        for chapter in course["chapters"]:
            chapter_status = chapter["status"]
            if chapter_status in CHAPTER_REASONS:
                outstanding.append("| " + " | ".join([
                    title, markdown_cell(chapter["title"]),
                    CHAPTER_LABELS[chapter_status], CHAPTER_REASONS[chapter_status],
                ]) + " |")

    if outstanding:
        lines.extend(["", "| 课程 | 章节 | 状态 | 原因 |", "| --- | --- | --- | --- |", *outstanding])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="将课程进度报告渲染为 Markdown")
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    print(render_markdown(json.loads(args.report.read_text(encoding="utf-8"))))
