"""AI clients, imported only when their provider is requested."""

from typing import TYPE_CHECKING, Any

from .factory import AIClientFactory

if TYPE_CHECKING:
    from .base_client import BaseAIClient
    from .groq import GroqClient
    from .nvidia import NvidiaClient
    from .openai_compatible import OpenAICompatibleClient
    from .openrouter import OpenRouterClient

__all__ = [
    "BaseAIClient",
    "OpenRouterClient",
    "GroqClient",
    "NvidiaClient",
    "OpenAICompatibleClient",
    "AIClientFactory",
]


def __getattr__(name: str) -> Any:
    """Keep public imports compatible without loading every backend."""
    value: Any
    if name == "BaseAIClient":
        from .base_client import BaseAIClient as value
    elif name == "GroqClient":
        from .groq import GroqClient as value
    elif name == "NvidiaClient":
        from .nvidia import NvidiaClient as value
    elif name == "OpenAICompatibleClient":
        from .openai_compatible import OpenAICompatibleClient as value
    elif name == "OpenRouterClient":
        from .openrouter import OpenRouterClient as value
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value
