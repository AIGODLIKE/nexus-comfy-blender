"""Pure sampling and confirmation rules for lost pointer releases."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ....runtime.input.blender_window import context_window_pointer


@dataclass(frozen=True, slots=True)
class PointerButtonSample:
    window_pointer: int
    sampled_at: float
    buttons: int | None
    fresh: bool


@dataclass(frozen=True, slots=True)
class PointerReleaseConfirmation:
    window_pointer: int
    sampled_at: float
    missing_buttons: int


def sample_pointer_buttons(
    context: object,
    *,
    read_buttons: Callable[[], int | None],
    cached: PointerButtonSample | None,
    use_cache: bool,
    sampled_at: float,
    cache_seconds: float,
) -> tuple[PointerButtonSample, PointerButtonSample | None]:
    """Return a sample and the next cache without duplicating native reads."""

    window_pointer = context_window_pointer(context)
    if window_pointer <= 0:
        return (
            PointerButtonSample(
                window_pointer=0,
                sampled_at=sampled_at,
                buttons=None,
                fresh=False,
            ),
            cached,
        )
    if (
        use_cache
        and cached is not None
        and cached.window_pointer == window_pointer
        and sampled_at - cached.sampled_at <= cache_seconds
    ):
        return (
            PointerButtonSample(
                window_pointer=cached.window_pointer,
                sampled_at=cached.sampled_at,
                buttons=cached.buttons,
                fresh=False,
            ),
            cached,
        )
    sample = PointerButtonSample(
        window_pointer=window_pointer,
        sampled_at=sampled_at,
        buttons=read_buttons(),
        fresh=True,
    )
    return sample, sample


def confirmed_pointer_buttons(
    before: int,
    *,
    sample: PointerButtonSample,
    protected_buttons: int,
    confirmation_buttons: int,
    previous: PointerReleaseConfirmation | None,
) -> tuple[int | None, PointerReleaseConfirmation | None]:
    """Require two fresh negative observations before synthesizing a release."""

    observed = sample.buttons
    if observed is None:
        return None, None
    missing = int(before) & ~int(observed) & ~int(protected_buttons)
    guarded_missing = missing & int(confirmation_buttons)
    if not sample.fresh:
        return int(observed) | guarded_missing, previous
    confirmed = 0
    if (
        previous is not None
        and previous.window_pointer == sample.window_pointer
        and sample.sampled_at > previous.sampled_at
    ):
        confirmed = guarded_missing & previous.missing_buttons
    next_confirmation = (
        PointerReleaseConfirmation(
            window_pointer=sample.window_pointer,
            sampled_at=sample.sampled_at,
            missing_buttons=guarded_missing,
        )
        if guarded_missing
        else None
    )
    return int(observed) | (guarded_missing & ~confirmed), next_confirmation


__all__ = [
    "PointerButtonSample",
    "PointerReleaseConfirmation",
    "confirmed_pointer_buttons",
    "context_window_pointer",
    "sample_pointer_buttons",
]
