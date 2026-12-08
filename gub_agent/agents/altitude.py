"""
altitude.py — how high-level a question is, and what that buys it (#126).

The router scores every question from 1 to 10 (`RouterDecision.altitude`):
how much of the business it asks the agent to hold in view at once. One field
of one record is a 1; a whole client ("How is Chevy doing?") is around 9; the
agency as a whole is a 10. One continuous dial, not categories, so a new kind
of question needs no new bucket.

The score sets the deep path's CEILING — passes, gathering rounds per pass,
tool calls per pass — through `limits(score)`, the one table to tune. Up to 5
the limits are exactly the ones every question had before; above 5 they rise
linearly to the maximum at 10. The ceiling is a maximum, not a target: the
critic still ends the loop the moment it is satisfied.

The score is read when each limit is COUNTED, not when a pass starts. With
speculative dispatch the deep path starts beside the router, so its first
round runs before the decision exists; that round counts at the default, and
the turn's own limits apply from the first count after the decision lands.
A missing or unreadable score is `DEFAULT_ALTITUDE` — today's limits, so a
router failure changes nothing.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from .router import decision_from

MIN_ALTITUDE = 1
MAX_ALTITUDE = 10
#: The score of a turn with no readable decision. Its limits are the limits
#: every deep question had before #126.
DEFAULT_ALTITUDE = 5
#: Where the critic's bar turns high (prompts/critic.py: 7-10 reads every
#: office's record and every current campaign), and where /ask announces the
#: wide look it is taking (agents/ask.py).
HIGH_ALTITUDE = 7

#: The limits at or below DEFAULT_ALTITUDE (the pre-#126 constants).
BASE_PASSES = 2
BASE_ROUNDS = 3
BASE_CALLS = 8
#: The limits at MAX_ALTITUDE.
TOP_PASSES = 3
TOP_ROUNDS = 5
TOP_CALLS = 16
#: The score from which the third pass opens.
THIRD_PASS_FROM = 8


class Limits(NamedTuple):
    passes: int
    rounds: int
    calls: int


def clamp(score: Any) -> int:
    """`score` as an int in [MIN_ALTITUDE, MAX_ALTITUDE]; DEFAULT_ALTITUDE for
    anything that is not a number."""
    if isinstance(score, bool) or not isinstance(score, int | float):
        return DEFAULT_ALTITUDE
    return max(MIN_ALTITUDE, min(MAX_ALTITUDE, round(score)))


def limits(score: Any) -> Limits:
    """The deep path's ceiling for a question at `score`."""
    s = clamp(score)
    if s <= DEFAULT_ALTITUDE:
        return Limits(BASE_PASSES, BASE_ROUNDS, BASE_CALLS)
    rise = (s - DEFAULT_ALTITUDE) / (MAX_ALTITUDE - DEFAULT_ALTITUDE)
    return Limits(
        passes=TOP_PASSES if s >= THIRD_PASS_FROM else BASE_PASSES,
        rounds=BASE_ROUNDS + round(rise * (TOP_ROUNDS - BASE_ROUNDS)),
        calls=BASE_CALLS + round(rise * (TOP_CALLS - BASE_CALLS)),
    )


def altitude_of(ctx: Any) -> int:
    """This turn's score, off the same reader the dispatcher branches on
    (`agents/router.py:decision_from`). Duck-typed over `.session` and
    `.invocation_id`, so an InvocationContext, a CallbackContext and a
    ToolContext all work. Never raises: an unreadable decision is the default.
    """
    try:
        return clamp(decision_from(ctx, log=False).altitude)
    except Exception:  # noqa: BLE001 — a limit must never fail the turn
        return DEFAULT_ALTITUDE


def limits_of(ctx: Any) -> Limits:
    """This turn's ceiling (`limits(altitude_of(ctx))`)."""
    return limits(altitude_of(ctx))
