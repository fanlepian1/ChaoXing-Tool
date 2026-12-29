"""保留旧版题库导入路径。实现见 api.providers 和 api.bank。"""

from api.bank.cache import CacheDAO
from api.providers import (
    AI,
    PROVIDER_REGISTRY,
    SiliconFlow,
    Tiku,
    TikuAdapter,
    TikuFallback,
    TikuGo,
    TikuLike,
    TikuLocal,
    TikuYanxi,
)
from api.providers.core import DEFAULT_FALSE_LIST as DEFAULT_FALSE_LIST
from api.providers.core import DEFAULT_TRUE_LIST as DEFAULT_TRUE_LIST
from api.providers.models import _completion_prompt as _completion_prompt

__all__ = [
    "PROVIDER_REGISTRY",
    "CacheDAO",
    "Tiku",
    "TikuFallback",
    "TikuYanxi",
    "TikuGo",
    "TikuLike",
    "TikuAdapter",
    "TikuLocal",
    "AI",
    "SiliconFlow",
]
