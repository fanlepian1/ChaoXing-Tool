"""旧版页面解析函数的公共入口。"""

from api.platform.catalog import decode_course_folder, decode_course_list, decode_course_point
from api.platform.cards import decode_course_card
from api.platform.questions import decode_questions_info

__all__ = [
    "decode_course_folder",
    "decode_course_list",
    "decode_course_point",
    "decode_course_card",
    "decode_questions_info",
]
