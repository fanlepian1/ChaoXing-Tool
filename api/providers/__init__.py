"""题库注册表。配置中的 provider 名称保持兼容。"""

from .adapter import TikuAdapter
from .core import Tiku as Tiku
from .core import TikuFallback as TikuFallback
from .like import TikuLike
from .local import TikuLocal
from .models import AI, SiliconFlow
from .remote import TikuGo, TikuYanxi

PROVIDER_REGISTRY = {
    "TikuYanxi": TikuYanxi,
    "TikuGo": TikuGo,
    "TikuLike": TikuLike,
    "TikuAdapter": TikuAdapter,
    "TikuLocal": TikuLocal,
    "AI": AI,
    "SiliconFlow": SiliconFlow,
}
