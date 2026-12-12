"""Speech backends and services, imported only when requested."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .groq_speech_service import GroqSpeechService
    from .null_speech_service import NullSpeechService
    from .sherpa_engine import SherpaEngine
    from .sherpa_models import SherpaModelManager
    from .sherpa_streaming import SherpaStreamingSession
    from .speech_service_factory import SpeechServiceFactory

__all__ = [
    "SherpaEngine",
    "SherpaModelManager",
    "SherpaStreamingSession",
    "GroqSpeechService",
    "NullSpeechService",
    "SpeechServiceFactory",
]


def __getattr__(name: str) -> Any:
    """Keep public imports compatible without loading every backend."""
    value: Any
    if name == "GroqSpeechService":
        from .groq_speech_service import GroqSpeechService as value
    elif name == "NullSpeechService":
        from .null_speech_service import NullSpeechService as value
    elif name == "SherpaEngine":
        from .sherpa_engine import SherpaEngine as value
    elif name == "SherpaModelManager":
        from .sherpa_models import SherpaModelManager as value
    elif name == "SherpaStreamingSession":
        from .sherpa_streaming import SherpaStreamingSession as value
    elif name == "SpeechServiceFactory":
        from .speech_service_factory import SpeechServiceFactory as value
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value
