import json
import re
import time
from typing import Optional

import httpx
import requests
from openai import OpenAI

from api.answer_check import (
    completion_count,
)
from api.logger import logger
from api.tiku_bank import (
    compact_text,
)

from . import core
from .core import Tiku


def _completion_prompt(q_info: dict) -> str:
    title = q_info.get("title", "")
    count = completion_count(q_info.get("blank_fields"), title)
    instruction = (
        f"共 {count} 空，请按题干顺序只给出各空缺失的内容，不要重复空格前后的文字。"
        f"Answer 数组必须包含 {count} 个字符串，每空一项。"
    )
    rejected = core._rejected_completions().get(compact_text(title))
    if rejected:
        instruction += f"以下答案已被判错，请避免重复：{json.dumps(sorted(rejected), ensure_ascii=False)}。"
    example = {"Answer": [f"答案{i + 1}" for i in range(count)]}
    return f"本题为填空题，{instruction}只输出 JSON，格式为 {json.dumps(example, ensure_ascii=False)}。"


def _model_answer_text(response: dict) -> Optional[str]:
    answers = response["Answer"]
    if isinstance(answers, str):
        return answers.strip()
    if not isinstance(answers, list) or not all(isinstance(a, str) and a.strip() for a in answers):
        return None
    return "\n".join(answers).strip()


class AI(Tiku):
    # AI大模型答题实现
    def __init__(self) -> None:
        super().__init__()
        self.name = "AI大模型答题"
        self.last_request_time = None

    def _is_deepseek_v4(self) -> bool:
        return "api.deepseek.com" in (self.endpoint or "").lower() and (self.model or "").lower().startswith(
            "deepseek-v4"
        )

    def _completion_kwargs(self, **kwargs):
        if self._is_deepseek_v4():
            # DeepSeek V4 defaults to thinking mode, which can leave message.content empty.
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        return kwargs

    def _wait_for_interval(self):
        if self.last_request_time:
            interval_time = time.time() - self.last_request_time
            if interval_time < self.min_interval_seconds:
                sleep_time = self.min_interval_seconds - interval_time
                logger.debug(f"API请求间隔过短, 等待 {sleep_time} 秒")
                time.sleep(sleep_time)

    def _query(self, q_info: dict):
        """带兜底的入口: 大模型调用失败(404/401/超时/额度)只算本题没搜到, 不能把整轮刷课带崩。"""
        try:
            return self._query_impl(q_info)
        except Exception as e:
            logger.error(
                f"{self.name}查询异常(已跳过本题): {type(e).__name__}\n"
                f"  常见原因: endpoint 不是 base_url(应填 .../v1)、key 无效、模型名不对、"
                f"额度不足、网络/代理不通"
            )
            return None

    def _query_impl(self, q_info: dict):
        def remove_md_json_wrapper(md_str):
            # 使用正则表达式匹配Markdown代码块并提取内容
            pattern = r"^\s*```(?:json)?\s*(.*?)\s*```\s*$"
            match = re.search(pattern, md_str, re.DOTALL)
            return match.group(1).strip() if match else md_str.strip()

        client = self._client
        # 去除选项字母，防止大模型直接输出字母而非内容
        options_list = q_info["options"].split("\n")
        cleaned_options = [re.sub(r"^[A-Z]\s*", "", option) for option in options_list]
        options = "\n".join(cleaned_options)
        # 判断题目类型
        self._wait_for_interval()
        self.last_request_time = time.time()
        if q_info["type"] == "single":
            completion = client.chat.completions.create(
                **self._completion_kwargs(
                    model=self.model,
                    messages=[
                        {
                            "role": "system",
                            "content": '本题为单选题，你只能选择一个选项，请根据题目和选项回答问题，以json格式输出正确的选项内容，示例回答：{"Answer": ["答案"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。如果你使用了互联网搜索，也请不要返回搜索的结果和参考资料',
                        },
                        {"role": "user", "content": f"题目：{q_info['title']}\n选项：{options}"},
                    ],
                )
            )
        elif q_info["type"] == "multiple":
            completion = client.chat.completions.create(
                **self._completion_kwargs(
                    model=self.model,
                    messages=[
                        {
                            "role": "system",
                            "content": '本题为多选题，你必须选择两个或以上选项，请根据题目和选项回答问题，以json格式输出正确的选项内容，示例回答：{"Answer": ["答案1",\n"答案2",\n"答案3"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。如果你使用了互联网搜索，也请不要返回搜索的结果和参考资料',
                        },
                        {"role": "user", "content": f"题目：{q_info['title']}\n选项：{options}"},
                    ],
                )
            )
        elif q_info["type"] == "completion":
            completion = client.chat.completions.create(
                **self._completion_kwargs(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": _completion_prompt(q_info)},
                        {"role": "user", "content": f"题目：{q_info['title']}"},
                    ],
                )
            )
        elif q_info["type"] == "judgement":
            completion = client.chat.completions.create(
                **self._completion_kwargs(
                    model=self.model,
                    messages=[
                        {
                            "role": "system",
                            "content": '本题为判断题，你只能回答正确或者错误，请根据题目回答问题，以json格式输出正确的答案，示例回答：{"Answer": ["正确"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。如果你使用了互联网搜索，也请不要返回搜索的结果和参考资料',
                        },
                        {"role": "user", "content": f"题目：{q_info['title']}"},
                    ],
                )
            )
        else:
            completion = client.chat.completions.create(
                **self._completion_kwargs(
                    model=self.model,
                    messages=[
                        {
                            "role": "system",
                            "content": '本题为简答题，你必须根据语境和相关知识填入合适的内容，请根据题目回答问题，以json格式输出正确的答案，示例回答：{"Answer": ["这是我的答案"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。如果你使用了互联网搜索，也请不要返回搜索的结果和参考资料',
                        },
                        {"role": "user", "content": f"题目：{q_info['title']}"},
                    ],
                )
            )

        try:
            response = json.loads(remove_md_json_wrapper(completion.choices[0].message.content))
            return _model_answer_text(response)
        except Exception:
            logger.error("无法解析大模型输出内容")
            return None

    def _init_tiku(self):
        # 容错读取: 缺任何一个键都不再抛 KeyError 把整个 provider 从回退链里踢掉
        self.endpoint = str(self._conf.get("endpoint") or "").strip()
        self.key = str(self._conf.get("key") or "").strip()
        self.model = str(self._conf.get("model") or "").strip()
        self.http_proxy = str(self._conf.get("http_proxy") or "").strip() or None
        try:
            self.min_interval_seconds = int(self._conf.get("min_interval_seconds") or 3)
        except (TypeError, ValueError):
            self.min_interval_seconds = 3
        # 兼容两种写法: base_url(推荐, 如 https://xxx/v1) 与完整地址(.../v1/chat/completions)
        # OpenAI SDK 会在 base_url 后面自己拼 /chat/completions, 填完整地址会变成双重路径 -> 404
        if self.endpoint.endswith("/chat/completions"):
            self.endpoint = self.endpoint[: -len("/chat/completions")]
            logger.warning(f"{self.name} 的 endpoint 填成了完整地址, 已自动去掉 /chat/completions")
        missing = [
            name
            for name, value in (("endpoint", self.endpoint), ("key", self.key), ("model", self.model))
            if not value
        ]
        if missing:
            logger.error(
                f"{self.name}配置缺少 {', '.join(missing)}, 已停用该题库"
                f"(endpoint 要填 OpenAI 兼容的 base_url, 例如 https://xxx/v1)"
            )
            self.DISABLE = True
            return

        options = {"http_client": httpx.Client(proxy=self.http_proxy)} if self.http_proxy else {}
        self._client = OpenAI(base_url=self.endpoint, api_key=self.key, timeout=45, max_retries=1, **options)

    def check_llm_connection(self) -> bool:
        """
        检查大模型连接是否可用
        发送一个简单的测试请求来验证 API 配置
        """
        logger.info(f"正在检查 {self.name} 连接...")
        try:
            client = self._client
            # 发送一个简单的测试请求
            self._wait_for_interval()
            self.last_request_time = time.time()
            completion = client.chat.completions.create(
                **self._completion_kwargs(
                    model=self.model,
                    messages=[{"role": "user", "content": "你好，请回答：1+1 等于几？只回答数字。"}],
                    max_tokens=64,
                )
            )

            if completion.choices and completion.choices[0].message.content:
                logger.info(f"{self.name} 连接检查成功")
                return True
            else:
                logger.error(f"{self.name} 连接检查失败：未收到响应")
                return False

        except Exception as e:
            logger.error(f"{self.name} 连接检查失败：{type(e).__name__}")
            return False


class SiliconFlow(Tiku):
    """硅基流动大模型答题实现"""

    def __init__(self):
        super().__init__()
        self.name = "硅基流动大模型"
        self.last_request_time = None

    def _query(self, q_info: dict):
        def remove_md_json_wrapper(md_str):
            # 解析可能存在的JSON包装
            pattern = r"^\s*```(?:json)?\s*(.*?)\s*```\s*$"
            match = re.search(pattern, md_str, re.DOTALL)
            return match.group(1).strip() if match else md_str.strip()

        # 构造请求头
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        # 构造系统提示词
        system_prompt = ""
        if q_info["type"] == "single":
            system_prompt = '本题为单选题，请根据题目和选项选择唯一正确答案，输出的是选项的具体内容，而不是内容前的ABCD，并以JSON格式输出：示例回答：{"Answer": ["正确选项内容"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。如果你使用了互联网搜索，也请不要返回搜索的结果和参考资料'
        elif q_info["type"] == "multiple":
            system_prompt = '本题为多选题，请选择所有正确选项，输出的是选项的具体内容，而不是内容前的ABCD，以JSON格式输出：示例回答：{"Answer": ["选项1","选项2"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。如果你使用了互联网搜索，也请不要返回搜索的结果和参考资料'
        elif q_info["type"] == "completion":
            system_prompt = _completion_prompt(q_info)
        elif q_info["type"] == "judgement":
            system_prompt = "本题为判断题，请回答'正确'或'错误'，以JSON格式输出：示例回答：{\"Answer\": [\"正确\"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。如果你使用了互联网搜索，也请不要返回搜索的结果和参考资料"

        # 构造请求体
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"题目：{q_info['title']}\n选项：{q_info['options']}"},
            ],
            "stream": False,
            "max_tokens": 4096,
            "temperature": 0.7,
            "top_p": 0.7,
            "response_format": {"type": "text"},
        }

        # 处理请求间隔
        if self.last_request_time:
            interval = time.time() - self.last_request_time
            if interval < self.min_interval:
                time.sleep(self.min_interval - interval)

        try:
            response = requests.post(self.api_endpoint, headers=headers, json=payload, timeout=30)
            self.last_request_time = time.time()

            if response.status_code == 200:
                result = response.json()
                content = result["choices"][0]["message"]["content"]
                parsed = json.loads(remove_md_json_wrapper(content))
                return _model_answer_text(parsed)
            else:
                logger.error(f"API请求失败：{response.status_code} {response.text}")
                return None

        except Exception as e:
            logger.error(f"硅基流动API异常：{e}")
            return None

    def _init_tiku(self):
        # 从配置文件读取参数
        self.api_endpoint = self._conf.get(
            "siliconflow_endpoint", "https://api.siliconflow.cn/v1/chat/completions"
        )
        self.api_key = str(self._conf.get("siliconflow_key") or "").strip()
        if not self.api_key:
            logger.error(f"{self.name}未配置 siliconflow_key, 已停用该题库")
            self.DISABLE = True
            return

        self.model_name = self._conf.get("siliconflow_model", "deepseek-ai/DeepSeek-V3")

        self.min_interval = int(self._conf.get("min_interval_seconds", 3))

    def check_llm_connection(self) -> bool:
        """
        检查硅基流动大模型连接是否可用
        发送一个简单的测试请求来验证 API 配置
        """
        logger.info(f"正在检查 {self.name} 连接...")
        try:
            headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

            payload = {
                "model": self.model_name,
                "messages": [{"role": "user", "content": "你好，请回答：1+1 等于几？只回答数字。"}],
                "stream": False,
                "max_tokens": 10,
                "temperature": 0.7,
                "top_p": 0.7,
                "response_format": {"type": "text"},
            }

            response = requests.post(self.api_endpoint, headers=headers, json=payload, timeout=30)

            if response.status_code == 200:
                result = response.json()
                if result.get("choices") and result["choices"][0]["message"]["content"]:
                    logger.info(f"{self.name} 连接检查成功")
                    return True
                else:
                    logger.error(f"{self.name} 连接检查失败：未收到有效响应")
                    return False
            else:
                logger.error(f"{self.name} 连接检查失败：{response.status_code} {response.text}")
                return False

        except Exception as e:
            logger.error(f"{self.name} 连接检查失败：{type(e).__name__}")
            return False
