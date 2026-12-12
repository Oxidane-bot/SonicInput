"""Core services, with optional review dependencies loaded on first use."""

from typing import TYPE_CHECKING, Any

from .state_manager import StateManager

if TYPE_CHECKING:
    from .review_scheduler_service import ReviewSchedulerService

__all__ = ["ReviewSchedulerService", "StateManager"]


def __getattr__(name: str) -> Any:
    if name == "ReviewSchedulerService":
        from .review_scheduler_service import ReviewSchedulerService

        globals()[name] = ReviewSchedulerService
        return ReviewSchedulerService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
