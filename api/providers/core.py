import configparser
import json
from functools import cache
from pathlib import Path
from typing import Optional

from api.answer_check import (
    BUILTIN_FALSE_SYNONYMS,
    BUILTIN_TRUE_SYNONYMS,
    check_answer,
    check_judgement,
    completion_count,
    completion_parts,
)
from api.bank.cache import CacheDAO
from api.logger import logger
from api.tiku_bank import (
    clean_title,
    compact_text,
)

# 判断题默认选项表(配置文件未提供时兜底), 与 answer_check 的内置同义词共用一份定义
DEFAULT_TRUE_LIST = list(BUILTIN_TRUE_SYNONYMS)
DEFAULT_FALSE_LIST = list(BUILTIN_FALSE_SYNONYMS)


@cache
def _rejected_completions() -> dict[str, set[str]]:
    """只排除同一题已判错的答案，不影响其他题使用相同词语。"""
    path = Path(__file__).resolve().parents[2] / "tiku" / "rejected_completions.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return {
            compact_text(title): {a.strip() for a in answers if isinstance(a, str)}
            for title, answers in data.items()
            if isinstance(answers, list)
        }
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning(f"读取填空错题记录失败：{exc}")
        return {}


def _usable_answer(answer, q_info, provider):
    kind = q_info.get("type")
    if kind == "completion" and isinstance(answer, str):
        rejected = _rejected_completions().get(compact_text(q_info.get("title")), ())
        count = completion_count(q_info.get("blank_fields"), q_info.get("title", ""))
        parts = completion_parts(answer, count)
        if answer.strip() in rejected or (
            parts and any(completion_parts(old, count) == parts for old in rejected)
        ):
            logger.info("已跳过批改记录中的错误填空答案")
            return False
    return not kind or check_answer(
        answer, kind, provider, q_info.get("blank_fields"), q_info.get("title", "")
    )


class Tiku:
    """统一管理题库优先级、答案校验和缓存，来源只需实现查询方法。"""

    CONFIG_PATH = "config.ini"

    def __init__(self, config_path: Optional[str] = None) -> None:
        self.name = self.api = self.token = None
        self._conf = None
        self._config_path = config_path or self.CONFIG_PATH
        self.DISABLE = self.SUBMIT = self.SKIP_ANSWERED = False
        self.COVER_RATE = 0.9
        self.true_list = list(DEFAULT_TRUE_LIST)
        self.false_list = list(DEFAULT_FALSE_LIST)

    def cache_dao(self) -> CacheDAO:
        path = str((self._conf or {}).get("cache_file") or "").strip()
        return CacheDAO(path or None)

    def init_tiku(self):
        # 仅用于题库初始化, 应该在题库载入后作初始化调用, 随后才可以使用题库
        # 尝试根据配置文件设置提交模式
        if self._conf is None:
            self.config_set(self._get_conf())
        if not self._conf:
            return
        if not self.DISABLE:
            # 设置提交模式(缺省值兜底: 配置里少写任何一项都不会再抛 KeyError)
            self.SUBMIT = str(self._conf.get("submit", "false")).strip().lower() == "true"
            self.SKIP_ANSWERED = str(self._conf.get("skip_answered", "false")).strip().lower() == "true"
            try:
                self.COVER_RATE = float(self._conf.get("cover_rate", 0.9))
                if not 0 <= self.COVER_RATE <= 1:
                    raise ValueError("cover_rate 必须在 0 到 1 之间")
            except (TypeError, ValueError):
                logger.warning("cover_rate 配置无效, 使用默认值 0.9")
                self.COVER_RATE = 0.9
            self.true_list = self._parse_option_list(self._conf.get("true_list"), DEFAULT_TRUE_LIST)
            self.false_list = self._parse_option_list(self._conf.get("false_list"), DEFAULT_FALSE_LIST)
            self._init_tiku()

    def _parse_option_list(self, raw, default: list) -> list:
        """把 "正确,对,√" 这样的配置串解析成列表, 为空时用默认值。"""
        if raw is None:
            return list(default)
        items = [item.strip() for item in str(raw).split(",")]
        items = [item for item in items if item]
        return items or list(default)

    def _init_tiku(self):
        # 仅用于题库初始化, 例如配置token, 交由自定义题库完成
        pass

    def config_set(self, config):
        self._conf = config
        if config is not None:
            self.DISABLE = False

    def _get_conf(self):
        """
        从默认配置文件查询配置, 如果未能查到, 停用题库
        """
        try:
            config = configparser.ConfigParser(interpolation=None)
            config.read(self._config_path, encoding="utf8")
            conf = config["tiku"]
        except (KeyError, FileNotFoundError):
            logger.info("未找到tiku配置, 已忽略题库功能")
            self.DISABLE = True
            return None
        self.DISABLE = False
        return conf

    def query_local(self, q_info: dict) -> Optional[str]:
        """只用本地/离线数据查一次答案(默认不支持)。

        子类(例如本地题库)实现后, Tiku.query 会先问它: 仓库内人工维护的题库是"真相",
        优先级高于自动积累的答案缓存, 也不消耗任何网络请求。
        """
        return None

    def query(self, q_info: dict, *, pending_cache: Optional[dict] = None) -> Optional[str]:
        """传入 pending_cache 时仅暂存外部答案，提交并批改后再写入缓存。"""
        if self.DISABLE:
            return None

        title = clean_title(q_info["title"]) or q_info["title"]
        q_info = {**q_info, "title": title}
        cache_dao = self.cache_dao()
        local_answer = self.query_local(q_info)
        if local_answer:
            local_answer = local_answer.strip()
            if _usable_answer(local_answer, q_info, self):
                logger.info(f"从{self.name}(本地)获取答案：{q_info['title']} -> {local_answer}")
                # 刻意不改写缓存: 缓存是"外部题库搜到的答案"的独立记录, 覆盖它会毁掉
                # 唯一一份别的来源的答案(题库条目被删掉后就再也找不回来了)
                return local_answer
            logger.info(f"本地题库答案未通过校验，已忽略：{local_answer}")
        answer = cache_dao.get_cache(q_info["title"])
        if answer:
            answer = answer.strip()
            # 缓存里的答案也要过类型校验: 旧版本可能写进了与题型不符的答案(例如判断题里存了选项字母),
            # 那种答案会直接导致提交失败或错答, 这里丢弃并重新搜题。
            # 没有 type 的调用方(脚本/自定义题库)按旧行为直接采信, 不做类型判断。
            if _usable_answer(answer, q_info, self):
                logger.info(f"从缓存中获取答案：{q_info['title']} -> {answer}")
                return answer
            logger.warning(f"缓存中的答案未通过校验, 已忽略并重新搜题：{q_info['title']} -> {answer}")
        try:
            answer = self._query(q_info)
        except Exception as e:
            # 题库偶发异常(网络抖动/接口 4xx5xx)只应算作「本题没搜到」, 不能中断整轮刷课
            logger.error(f"从{self.name}获取答案时异常，已按未命中处理：{type(e).__name__}")
            answer = None
        if answer:
            answer = answer.strip()
            logger.info(f"从{self.name}获取答案：{q_info['title']} -> {answer}")
            if _usable_answer(answer, q_info, self):
                if pending_cache is None:
                    cache_dao.add_cache(q_info["title"], answer)
                else:
                    pending_cache[q_info["id"]] = answer
                return answer
            else:
                logger.info(f"从{self.name}获取到的答案未通过校验，已舍弃")
                return None

        logger.error(f"从{self.name}获取答案失败：{q_info['title']}")
        return None

    def _query(self, q_info: dict) -> Optional[str]:
        """
        查询接口, 交由自定义题库实现
        """
        pass

    def get_tiku_from_config(self):
        from . import PROVIDER_REGISTRY

        if self._conf is None:
            self.config_set(self._get_conf())
        names = [n.strip() for n in str((self._conf or {}).get("provider") or "").split(",") if n.strip()]
        if not names or self.DISABLE:
            self.DISABLE = True
            return self
        providers = []
        for name in names:
            cls = PROVIDER_REGISTRY.get(name)
            if not isinstance(cls, type) or not issubclass(cls, Tiku):
                self.DISABLE = True
                logger.error("题库 provider 配置无效：{}", name)
                return self
            provider = cls()
            provider.config_set(self._conf)
            providers.append(provider)
        if len(providers) == 1:
            return providers[0]
        chain = TikuFallback(providers)
        chain.config_set(self._conf)
        return chain

    def judgement_select(self, answer: str) -> bool:
        return not self.DISABLE and check_judgement(answer, self.true_list, self.false_list) == 1

    def get_submit_params(self):
        """
        这是一个专用方法, 用于根据当前设置的提交模式, 响应对应的答题提交API中的pyFlag值
        """
        # 留空直接提交, 1保存但不提交
        if self.SUBMIT:
            return ""
        else:
            return "1"

    def check_llm_connection(self) -> bool:
        """
        检查大模型连接是否可用
        默认返回 True（非大模型题库不需要检查）
        """
        return True


class TikuFallback(Tiku):
    # 多题库回退实现，按 provider 中配置顺序依次查询。
    def __init__(self, providers=None):
        super().__init__()
        self.name = "多题库回退"
        self.providers = providers or []

    def _init_tiku(self):
        active = []
        for provider in self.providers:
            try:
                provider.init_tiku()
                if not provider.DISABLE:
                    active.append(provider)
            except Exception as e:
                logger.error(f"初始化题库 {provider.name} 失败: {e}")
        self.providers = active
        if not self.providers:
            logger.error("多题库回退初始化失败: 没有可用题库")
            self.DISABLE = True
        else:
            logger.info(
                f"多题库回退已启用，查询顺序: {', '.join([p.__class__.__name__ for p in self.providers])}"
            )

    def query_local(self, q_info: dict) -> Optional[str]:
        """逐个问"只用离线数据"的子题库, 命中即返回(不会碰网络题库)。"""
        for provider in self.providers:
            try:
                answer = provider.query_local(q_info)
            except Exception as e:
                logger.error(f"{self.name} 本地查询 {provider.name} 异常: {type(e).__name__}")
                continue
            if not answer:
                continue
            if _usable_answer(answer, q_info, provider):
                return answer
        return None

    def _query(self, q_info: dict) -> Optional[str]:
        for provider in self.providers:
            try:
                answer = provider._query(q_info)
            except Exception as e:
                provider_id = f"{provider.name}({provider.__class__.__name__})"
                logger.error(f"{self.name} 查询时 {provider_id} 异常: {type(e).__name__}")
                continue
            if not answer:
                logger.info(f"{provider.name} 未命中，回退到下一个题库")
                continue

            if _usable_answer(answer, q_info, provider):
                logger.info(f"{provider.name} 命中答案")
                return answer

            logger.info(f"{provider.name} 返回的答案未通过校验，回退到下一个题库")
        return None

    def check_llm_connection(self) -> bool:
        for provider in self.providers:
            if not provider.check_llm_connection():
                logger.error(f"{provider.name} 连接检查失败")
                return False
        return True
