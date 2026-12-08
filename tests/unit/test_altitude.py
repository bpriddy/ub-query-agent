"""
altitude — the question's altitude score sets the deep path's ceiling and the
critic's bar (#126).

Pinned here:

  * `limits(score)`: today's limits up to 5, rising linearly to the top at 10,
    the third pass from 8; anything unreadable is the default;
  * the score is read off the router's decision, and a turn with none keeps
    today's limits (round cap, tool-call cap, passes);
  * a higher score really buys more rounds and more calls;
  * the escalator ends a turn at its OWN pass count, whatever the verdict, and
    lets a high-altitude turn go round again;
  * the critic's facts carry the score and the current campaigns that were
    listed but never read with get_campaign.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.genai import types as genai_types

from gub_agent.agents import altitude
from gub_agent.agents.altitude import Limits, altitude_of, clamp, limits
from gub_agent.agents.circuit_breaker import circuit_breaker, reset_tool_budget
from gub_agent.agents.critic import (
    EscalateIfSufficient,
    _coverage_facts,
    _unfetched_current_campaigns,
)
from gub_agent.agents.round_limiter import reset_rounds, round_limit
from gub_agent.config import AGENT_NAME


def _decision(score: int | None) -> dict:
    return {"intent": "assessment", "confidence": 0.9, "altitude": score}


def _ctx(inv: str, score: int | None = None, events: list | None = None) -> SimpleNamespace:
    state = {} if score is None else {"router_decision": _decision(score)}
    return SimpleNamespace(
        invocation_id=inv, session=SimpleNamespace(state=state, events=events or [])
    )


def _req() -> SimpleNamespace:
    return SimpleNamespace(
        config=SimpleNamespace(tools=["tool"]), tools_dict={"tool": 1}, contents=[]
    )


# ── the table ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("score", [1, 2, 3, 4, 5])
def test_up_to_five_the_limits_are_todays(score):
    assert limits(score) == Limits(passes=2, rounds=3, calls=8)


@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (6, Limits(2, 3, 10)),
        (7, Limits(2, 4, 11)),
        (8, Limits(3, 4, 13)),
        (9, Limits(3, 5, 14)),
        (10, Limits(3, 5, 16)),
    ],
)
def test_above_five_the_limits_rise_to_the_top(score, expected):
    assert limits(score) == expected


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, 5), ("9", 5), (True, 5), (0, 1), (14, 10), (8.6, 9)]
)
def test_anything_unreadable_is_the_default_and_the_rest_is_clamped(raw, expected):
    assert clamp(raw) == expected


def test_the_score_is_read_off_the_routers_decision():
    assert altitude_of(_ctx("alt-1", 9)) == 9
    assert altitude_of(_ctx("alt-2")) == altitude.DEFAULT_ALTITUDE
    assert altitude_of(SimpleNamespace(invocation_id="alt-3")) == altitude.DEFAULT_ALTITUDE


# ── the ceiling, where it is counted ─────────────────────────────────────────


def _rounds_before_strip(ctx) -> int:
    reset_rounds(ctx)
    for n in range(1, 20):
        req = _req()
        round_limit(ctx, req)
        if req.config.tools == []:
            return n - 1
    raise AssertionError("tools never stripped")


def test_rounds_follow_the_score():
    assert _rounds_before_strip(_ctx("r-none")) == 3
    assert _rounds_before_strip(_ctx("r-4", 4)) == 3
    assert _rounds_before_strip(_ctx("r-10", 10)) == 5


def _calls_allowed(ctx) -> int:
    reset_tool_budget(ctx)
    tool = SimpleNamespace(name="get_campaign")
    for n in range(1, 40):
        if circuit_breaker(tool, {"campaign_id": f"c{n}"}, ctx) is not None:
            return n - 1
    raise AssertionError("budget never hit")


def test_tool_calls_follow_the_score():
    assert _calls_allowed(_ctx("c-none")) == 8
    assert _calls_allowed(_ctx("c-9", 9)) == 14
    assert _calls_allowed(_ctx("c-10", 10)) == 16


# ── passes: the escalator ────────────────────────────────────────────────────


def _verdict_event(inv: str, sufficient: bool) -> SimpleNamespace:
    return SimpleNamespace(
        invocation_id=inv,
        author="critic_gate",
        content=None,
        actions=SimpleNamespace(state_delta={"critic_verdict": {"sufficient": sufficient}}),
    )


async def _escalates(score: int | None, judged: int, sufficient: bool) -> bool:
    inv = f"esc-{score}-{judged}-{sufficient}"
    ctx = _ctx(inv, score, [_verdict_event(inv, sufficient) for _ in range(judged)])
    ctx.session.state["critic_verdict"] = {"sufficient": sufficient}
    escalator = EscalateIfSufficient(name="loop_escalator")
    events = [e async for e in escalator._run_async_impl(ctx)]
    return any(e.actions.escalate for e in events)


async def test_a_sufficient_verdict_ends_the_loop_at_any_altitude():
    assert await _escalates(9, judged=1, sufficient=True)
    assert await _escalates(None, judged=1, sufficient=True)


async def test_a_turn_ends_at_its_own_pass_count_whatever_the_verdict():
    # Default altitude: two passes, as before #126 — the loop's bound is 3 now.
    assert not await _escalates(None, judged=1, sufficient=False)
    assert await _escalates(None, judged=2, sufficient=False)


async def test_a_high_altitude_turn_may_go_round_a_third_time():
    assert not await _escalates(9, judged=2, sufficient=False)
    assert await _escalates(9, judged=3, sufficient=False)


# ── the critic's facts ───────────────────────────────────────────────────────


def _executor_event(inv: str, *parts: genai_types.Part) -> SimpleNamespace:
    return SimpleNamespace(
        invocation_id=inv,
        author=AGENT_NAME,
        content=genai_types.Content(role="model", parts=list(parts)),
        actions=None,
    )


def _overview(inv: str) -> SimpleNamespace:
    campaigns = [
        {"id": "c-live", "name": "Holiday 2026", "status": "live"},
        {"id": "c-aw", "name": "Truck Launch", "status": "awarded"},
        {"id": "c-old", "name": "Spring 2024", "status": "ended"},
        {"id": "c-pitch", "name": "SUV pitch", "status": "pitch"},
        {"id": "c-paused", "name": "Equinox", "status": "paused"},
    ]
    return _executor_event(
        inv,
        genai_types.Part(
            function_response=genai_types.FunctionResponse(
                name="get_account_overview", response={"id": "a1", "campaigns": campaigns}
            )
        ),
    )


def _read(inv: str, campaign_id: str) -> SimpleNamespace:
    return _executor_event(
        inv,
        genai_types.Part(
            function_call=genai_types.FunctionCall(
                name="get_campaign", args={"campaign_id": campaign_id}
            )
        ),
    )


def test_the_gap_is_the_current_campaigns_listed_but_never_read():
    inv = "gap-1"
    ctx = _ctx(inv, 9, [_overview(inv), _read(inv, "c-live")])
    assert _unfetched_current_campaigns(ctx) == [("c-aw", "Truck Launch"), ("c-paused", "Equinox")]


def test_another_turns_events_are_not_this_turns_gap():
    ctx = _ctx("gap-2", 9, [_overview("earlier-turn")])
    assert _unfetched_current_campaigns(ctx) == []


def test_the_facts_carry_the_score_and_name_the_gap():
    inv = "gap-3"
    facts = _coverage_facts(_ctx(inv, 9, [_overview(inv)]))
    assert "ALTITUDE: 9/10" in facts
    assert "CURRENT CAMPAIGNS NOT READ IN DETAIL: 3" in facts
    assert "Truck Launch (c-aw)" in facts
    assert "Spring 2024" not in facts and "SUV pitch" not in facts


def test_with_every_current_campaign_read_the_gap_is_none():
    inv = "gap-4"
    events = [_overview(inv), *(_read(inv, c) for c in ("c-live", "c-aw", "c-paused"))]
    facts = _coverage_facts(_ctx(inv, 9, events))
    assert "CURRENT CAMPAIGNS NOT READ IN DETAIL: none" in facts
