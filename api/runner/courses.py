# -*- coding: utf-8 -*-
import pathlib
import re
import sys

from api.exceptions import InputFormatError
from api.logger import logger


def stdin_is_interactive() -> bool:
    """当前是否处于可交互终端。

    除了常见的 isatty()==False, 还要防 sys.stdin 被彻底关闭(None)的情况 ——
    Windows 上通过某些调度器/服务方式启动时 stdin 可能是 None, 直接调用会 AttributeError。
    """
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except Exception:  # 某些环境 isatty() 本身也会抛异常
        return False


def _split_course_ids(raw) -> list:
    """把用户填的课程ID串拆成若干候选值。

    三件事都要容忍(全是真实踩过的):
      1) 逗号/中文逗号/分号/换行/制表/空格 都算分隔符;
      2) 值里混进引号、全角空格、零宽字符等 —— 去掉;
      3) 只剩"数字"时也把连续数字段当候选(课程ID 都是纯数字, 例如 9 位的 268053034)。
         例如填成 `"268053034"`(带引号, 共 11 个字符)也能正确匹配到。
    """
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = []
        for item in raw:
            items.extend(_split_course_ids(item))
        return items

    text = str(raw)
    # 全角数字/字母 -> 半角(中文输入法很容易打出全角, 看着一样但匹配不上)
    text = text.translate(
        str.maketrans(
            "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
            "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
            "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
        )
    )
    for bad in ("\u200b", "\u200c", "\u200d", "\ufeff", "\u3000", "\u00a0"):
        text = text.replace(bad, " ")
    text = text.replace("，", ",").replace("；", ",").replace(";", ",")
    text = text.replace("\r", "\n").replace("\n", ",").replace("\t", ",")

    out = []
    for chunk in re.split(r"[,\s]+", text):
        cleaned = chunk.strip().strip("'\"`“”‘’()[]{}")
        if not cleaned:
            continue
        if cleaned not in out:
            out.append(cleaned)
        # 再补一个"纯数字"候选: 处理引号之外的杂字符
        for digits in re.findall(r"\d{6,}", cleaned):
            if digits not in out:
                out.append(digits)
    return out


def mask_proof(value) -> str:
    """把数字串变成"不会被 GitHub secret 打码"的形式: 每 3 位插一个空格。

    GitHub 会把日志里**连续等于某个 secret 值**的文本替换成 ***; 插了空格就不是连续子串了,
    所以即使这个课程ID恰好和你某个 secret 相同, 你依然能读到它(去掉空格就是原值)。
    """
    text = str(value)
    if not text.isdigit() or len(text) <= 6:
        return text
    return " ".join(text[i : i + 3] for i in range(0, len(text), 3))


def class_id(course):
    return str(course.get("clazzId") or course.get("classId") or "")


def describe_courses(all_course) -> str:
    """生成"你的课程表"文本: 课程名 + courseId + classId(+ 防打码形式)。"""
    lines = [
        "当前账号下的课程列表(把 courseId 填进 CHAOXING_COURSE_LIST 即可; "
        "带空格的写法是给你看的, 复制时去掉空格):"
    ]
    for index, course in enumerate(all_course, 1):
        cid = course.get("courseId")
        safe = mask_proof(cid)
        extra = f"(防打码写法: {safe} -> 实际填 {str(cid).replace(' ', '')})" if safe != str(cid) else ""
        lines.append(
            f"  {index}. {course.get('title', '(无标题)')}\n"
            f"      courseId = {cid} {extra}\n"
            f"      classId = {class_id(course)}"
        )
    if len(all_course) == 0:
        lines.append("  (没有取到任何课程: 账号没选课, 或登录态有问题)")
    return "\n".join(lines)


def write_course_table(all_course) -> str:
    """把课程表写进文件(工作流里当 artifact 上传; artifact 内容不会被打码)。"""
    path = pathlib.Path("courses.txt")
    try:
        path.write_text(describe_courses(all_course), encoding="utf-8")
        return str(path)
    except OSError as exc:
        logger.warning(f"写课程表文件失败: {exc}")
        return ""


def filter_courses(all_course, course_list):
    """过滤要学习的课程。

    匹配规则: 用户填的 ID 命中 courseId 或 classId 任一即可(很多人从网址里复制的是班级号)。
    """
    # 相同的课程可能在多个文件夹中出现，同一课程的不同班级需要保留。
    unique = {}
    for course in all_course:
        unique.setdefault((str(course.get("courseId")), class_id(course)), course)
    all_course = list(unique.values())
    if not course_list:
        if not stdin_is_interactive():
            # 非交互环境(GitHub Actions 等)不能等待输入, 默认学习全部课程
            logger.warning(
                "未指定课程ID且当前是非交互环境, 将学习全部课程(可在 secrets 里配置 CHAOXING_COURSE_LIST)"
            )
            return all_course
        # 手动输入要学习的课程ID列表
        print("*" * 10 + "课程列表" + "*" * 10)
        for course in all_course:
            print(f"ID: {course['courseId']} 课程名: {course['title']}")
        print("*" * 28)
        try:
            course_list = input("请输入想要学习的课程列表,以逗号分隔,例: 2151141,189191,198198\n").split(",")
        except Exception as e:
            raise InputFormatError("输入格式错误") from e

    requested = set(_split_course_ids(course_list))
    if not requested:
        raise InputFormatError("课程列表只有分隔符，请指定有效 ID 或直接留空")
    course_task = [
        course
        for course in all_course
        if requested.intersection(
            {str(course.get("courseId") or ""), class_id(course), str(course.get("classId") or "")}
        )
    ]
    course_list = sorted(requested)
    if not course_task:
        # 报错要说清楚: 你填了几个 ID、课程表长什么样 —— 否则用户只能猜(secret 还会被打码)
        shapes = ", ".join(f"{mask_proof(item)}({len(item)}字符)" for item in course_list)
        logger.error(
            f"没匹配到任何课程。解析出的候选 ID: {shapes}\n"
            f"  (上面带空格的是防打码写法, 实际值就是去掉空格的样子)"
        )
        logger.error(describe_courses(all_course))
        raise InputFormatError(
            f"未找到指定课程ID(共 {len(course_list)} 个)。"
            f"请按上面的课程列表, 把 courseId 填进 CHAOXING_COURSE_LIST; "
            f"想先跑全部课程就把这个 secret 留空"
        )
    return course_task
