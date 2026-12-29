import re
from typing import Any, Dict, Optional

from bs4 import BeautifulSoup, NavigableString

from api.font_decoder import FontDecoder
from api.logger import logger


def decode_questions_info(html_content: str, *, read_answers=False) -> Dict[str, Any]:
    """
    解析题目信息，提取表单数据和问题列表

    Args:
        html_content: 题目页面HTML内容

    Returns:
        包含表单数据和问题列表的字典
    """
    soup = BeautifulSoup(html_content, "lxml")
    form = soup.find("form")
    if form is None:
        raise ValueError("页面缺少章节检测表单")
    form_data = _extract_form_data(soup)

    # 检查是否存在字体加密
    has_font_encryption = bool(soup.find("style", id="cxSecretStyle"))
    font_decoder = None

    if has_font_encryption:
        font_decoder = FontDecoder(html_content)

    # 处理所有问题
    questions = []
    seen = set()
    for div_tag in form.find_all("div", class_="singleQuesId"):
        qid = div_tag.get("data")
        if not qid or qid in seen or not div_tag.select_one("div.TiMu"):
            raise ValueError("测验题目编号缺失、重复或题型字段损坏")
        seen.add(qid)
        question = _process_question(div_tag, font_decoder)
        if question:
            if read_answers:
                existing = _existing_answers(div_tag, question)
                if existing:
                    question["existing_answers"] = existing
            questions.append(question)

    # 更新表单数据
    form_data["questions"] = questions
    form_data["answerwqbid"] = ",".join([q["id"] for q in questions]) + ","

    return form_data


def _extract_form_data(soup: BeautifulSoup) -> Dict[str, Any]:
    """从BeautifulSoup对象中提取表单数据"""
    form_data = {}
    form_tag = soup.find("form")

    if not form_tag:
        return form_data

    # 提取所有非答案字段的input
    for input_tag in form_tag.find_all("input"):
        if "name" not in input_tag.attrs or "answer" in input_tag.attrs["name"]:
            continue
        form_data[input_tag.attrs["name"]] = input_tag.attrs.get("value", "")

    return form_data


def _completion_fields(div_tag, question_id: str) -> Optional[list[str]]:
    """按空位序号读取编辑器字段。旧式单字段表单返回 None。"""
    size = div_tag.find("input", attrs={"name": f"tiankongsize{question_id}"})
    prefix = f"answerEditor{question_id}"
    # UEditor 初始化前可能只有 script 的 id，初始化后才生成 textarea。
    names = set()
    editor_call = re.compile(rf"""(?:getEditor|initEditor)\(\s*['"]({re.escape(prefix)}\d+)['"]""")
    for element in div_tag.find_all(["textarea", "input", "script"]):
        name = element.get("name") or element.get("id", "")
        if name.startswith(prefix) and name[len(prefix) :].isdigit():
            names.add(name)
        if element.name == "script" and element.get("type") != "text/plain":
            names.update(editor_call.findall(element.string or ""))
    if not size and not names:
        return None
    raw_count = size.get("value", "").strip() if size else str(len(names))
    if not raw_count.isdecimal() or not 1 <= int(raw_count) <= 1000 or len(names) > 1000:
        return []
    # 部分页面隐藏域仍是初值 1，以完整、连续的实际编辑器序列为准。
    count = max(int(raw_count), len(names))
    fields = [f"{prefix}{index}" for index in range(1, count + 1)]
    if names and names != set(fields):
        return []
    return fields


def _has_answer(value: str) -> bool:
    """UEditor 的空段落、换行和零宽字符不算作答。"""
    if re.search(r"<[a-zA-Z][^>]*>", value):
        fragment = BeautifulSoup(value, "lxml")
        if fragment.select_one("img, math, video, audio"):
            return True
        value = fragment.get_text()
    return bool(re.sub(r"[\s\u200b\ufeff]|&nbsp;", "", value))


def _existing_answers(block, question: dict) -> dict[str, str]:
    qid = question["id"]
    field = f"answer{qid}"
    fields = set(question.get("blank_fields", [field]))
    if question["type"] == "shortanswer":
        fields.add(f"answerEditor{qid}")
    existing = {}
    checked = []
    for node in block.find_all(["input", "textarea", "script"]):
        name = node.get("name") or node.get("id")
        if name not in fields:
            continue
        value = node.get("value", "") if node.name == "input" else node.string or node.decode_contents()
        if not _has_answer(value):
            continue
        if node.get("type") in ("checkbox", "radio"):
            if node.has_attr("checked"):
                checked.append(value)
        else:
            existing.setdefault(name, str(value))
    if checked:
        existing[field] = "".join(checked)
    if question["type"] == "shortanswer" and f"answerEditor{qid}" in existing:
        existing.setdefault(field, existing[f"answerEditor{qid}"])

    # 已加载的富文本编辑器有时把草稿放在镜像节点中，textarea 仍为空。
    for name in question.get("blank_fields", []):
        if name not in existing:
            mirror = block.find(id=name.replace("answerEditor", "inpDiv", 1))
            if mirror and _has_answer(mirror.decode_contents()):
                existing[name] = mirror.decode_contents()

    # 部分页面在选项上标记选中状态，隐藏域在 JS 初始化后才会赋值。
    if not existing and question["type"] in ("single", "multiple", "judgement"):
        selected = []
        for li in block.select("li"):
            marker = li.select_one(".check_answer, .check_answer_dx, input:checked, [aria-checked=true]")
            if marker is None and li.get("aria-checked") != "true":
                continue
            option = li.select_one(".num_option[data]") or marker or li
            value = option.get("data") or option.get("value") or li.get("data")
            if value:
                selected.append(value)
        if selected:
            existing[field] = "".join(selected)
    return existing


def _process_question(div_tag, font_decoder=None) -> Dict[str, Any]:
    """处理单个问题"""
    # 提取问题ID和题目类型
    question_id = div_tag.attrs.get("data", "")
    q_type_code = div_tag.find("div", class_="TiMu").attrs.get("data", "")
    q_type = _get_question_type(q_type_code)

    # 提取题目内容和选项
    title_div = div_tag.find("div", class_="Zy_TItle")
    options_list = div_tag.find("ul").find_all("li") if div_tag.find("ul") else []

    # 解析题目和选项
    q_title = _extract_title(title_div, font_decoder)
    q_options = []
    for li in options_list:
        q_options.append(_extract_choices(li, font_decoder))
    # 排序选项
    q_options.sort()
    q_options = "\n".join(q_options)

    question = {
        "id": question_id,
        "title": q_title,
        "options": q_options,
        "type": q_type,
        "answerField": {
            f"answer{question_id}": "",
            f"answertype{question_id}": q_type_code,
        },
    }
    if q_type == "completion":
        fields = _completion_fields(div_tag, question_id)
        if fields is not None:
            question["blank_fields"] = fields
            question["answerField"].pop(f"answer{question_id}")
            if fields:
                question["answerField"][f"tiankongsize{question_id}"] = str(len(fields))
    return question


def _get_question_type(type_code: str) -> str:
    """根据题型代码返回题型名称"""
    type_map = {
        "0": "single",  # 单选题
        "1": "multiple",  # 多选题
        "2": "completion",  # 填空题
        "3": "judgement",  # 判断题
        "4": "shortanswer",  # 简答题
    }

    if type_code in type_map:
        return type_map[type_code]

    logger.info(f"未知题型代码 -> {type_code}")
    return "unknown"


def _extract_title(element, font_decoder=None) -> str:
    """提取标题内容，支持解码加密字体"""
    if not element:
        return ""

    # 收集元素中的所有文本和图片
    content = []
    for item in element.descendants:
        if isinstance(item, NavigableString):
            content.append(item.string or "")
        elif item.name == "img":
            img_url = item.get("src", "")
            content.append(f'<img src="{img_url}">')

    raw_content = "".join(content)
    cleaned_content = raw_content.replace("\r", "").replace("\t", "").replace("\n", "")

    # 如果有字体解码器，进行解码
    if font_decoder:
        return font_decoder.decode(cleaned_content)

    return cleaned_content


def _extract_choices(element, font_decoder=None) -> str:
    """提取选项内容，支持解码加密字体"""
    if not element:
        return ""

    # 提取aria-label属性值作为选项，解决#474
    choice = element.get("aria-label") or element.get_text()
    if not choice:
        return ""

    cleaned_content = re.sub(r"[\r\t\n]", "", choice)

    if font_decoder:
        cleaned_content = font_decoder.decode(cleaned_content)

    cleaned_content = cleaned_content.strip()
    if cleaned_content.endswith("选择"):
        cleaned_content = cleaned_content[:-2].rstrip()

    return cleaned_content
