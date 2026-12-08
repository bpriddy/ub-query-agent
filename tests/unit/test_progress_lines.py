"""
Progress lines that say what is being read and why (#126).

Code writes the verb and the record's name; the model writes only the
`purpose` clause. The loop adds the wide look a high-altitude question takes
and what a further pass goes back for.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

from google.adk.agents import BaseAgent, SequentialAgent
from google.adk.events import Event, EventActions
from google.adk.runners import InMemoryRunner
from google.genai import types as genai_types

from gub_agent.agents import ask
from gub_agent.agents.ask import (
    ASK_AUTHOR,
    PROGRESS_KEY,
    PURPOSE_MAX_CHARS,
    AskTurn,
    collect_names,
    lookup_line,
    plan_line,
    purpose_of,
    retry_line,
)
from gub_agent.agents.circuit_breaker import circuit_breaker, reset_tool_budget
from gub_agent.agents.format_gate import FormatGate
from gub_agent.config import AGENT_NAME
from gub_agent.schemas.ask import PROGRESS_MAX_CHARS
from gub_agent.tools import ALL_TOOLS
from gub_agent.tools.handbook import search_hr_handbook
from gub_agent.tools.resourcing import resourcing_allocations, resourcing_capacity

from .test_format_gate import _scripted, _valid_dict

# ── the purpose argument ─────────────────────────────────────────────────────


def test_every_executor_tool_takes_an_optional_purpose():
    tools = [*ALL_TOOLS, resourcing_allocations, resourcing_capacity, search_hr_handbook]
    for tool in tools:
        param = inspect.signature(tool).parameters.get("purpose")
        assert param is not None, tool.__name__
        assert param.default == "", tool.__name__
        assert "purpose:" in (tool.__doc__ or ""), tool.__name__


def test_a_reworded_purpose_is_still_a_repeat_call():
    ctx = SimpleNamespace(invocation_id="purpose-dedup")
    reset_tool_budget(ctx)
    tool = SimpleNamespace(name="get_campaign")
    assert circuit_breaker(tool, {"campaign_id": "c1", "purpose": "for launches"}, ctx) is None
    again = circuit_breaker(tool, {"campaign_id": "c1", "purpose": "to check status"}, ctx)
    assert again is not None and again["error"] is True


def test_purpose_is_trimmed_lower_led_and_capped():
    assert purpose_of({"purpose": "  For recent   launches. "}) == "for recent launches"
    assert purpose_of({"purpose": "To see who leads it"}) == "to see who leads it"
    assert purpose_of({}) == ""
    assert purpose_of({"purpose": 3}) == ""
    long = purpose_of({"purpose": "for " + "very " * 40 + "much"})
    assert len(long) <= PURPOSE_MAX_CHARS and long.endswith("…")


# ── lookup lines ─────────────────────────────────────────────────────────────


def test_names_come_from_this_turns_tool_results():
    names: dict[str, str] = {}
    collect_names(
        {"id": "a1", "name": "Chevy", "campaigns": [{"id": "c1", "name": "Truck Launch"}]},
        names,
    )
    assert names == {"a1": "Chevy", "c1": "Truck Launch"}


def test_a_named_record_gets_its_name_and_the_purpose():
    names = {"c1": "Truck Launch", "s1": "Ana Ruiz"}
    args = {"campaign_id": "c1", "purpose": "for recent launches"}
    assert lookup_line("get_campaign", args, names) == "Reading Truck Launch for recent launches"
    assert lookup_line("get_staff_profile", {"staff_id": "s1"}, names) == (
        "Reading Ana Ruiz's profile"
    )


def test_an_unnamed_record_gets_the_fixed_phrase_never_its_id():
    line = lookup_line("get_campaign", {"campaign_id": "c9", "purpose": "for its budget"}, {})
    assert line == "Reading a campaign for its budget"
    assert "c9" not in line


def test_a_line_never_outgrows_the_progress_limit():
    names = {"c1": "X" * 200}
    line = lookup_line("get_campaign", {"campaign_id": "c1", "purpose": "for " * 30}, names)
    assert len(line) <= PROGRESS_MAX_CHARS


# ── the loop's lines ─────────────────────────────────────────────────────────


def test_the_wide_look_is_announced_only_at_high_altitude(monkeypatch):
    decision = SimpleNamespace(entity_surface="Chevy")
    monkeypatch.setattr(ask, "decision_from", lambda ctx, log: decision)
    monkeypatch.setattr(ask, "altitude_of", lambda ctx: 9)
    assert plan_line(None) == "Looking at Chevy as a whole"
    decision.entity_surface = None
    assert plan_line(None) == "Taking a wide look across UB"
    monkeypatch.setattr(ask, "altitude_of", lambda ctx: 6)
    assert plan_line(None) is None


def test_a_further_pass_says_what_it_goes_back_for(monkeypatch):
    gap = [("c1", "Truck Launch"), ("c2", "Equinox")]
    monkeypatch.setattr(ask, "unfetched_current_campaigns", lambda ctx: gap)
    assert retry_line(None) == "Reading 2 more current campaigns"
    gap.pop()
    assert retry_line(None) == "Reading Truck Launch, a current campaign not yet read"
    gap.pop()
    assert retry_line(None) == "Going back for what's still missing"


# ── a turn, on a real Runner ─────────────────────────────────────────────────


def _call(name: str, **args) -> genai_types.Part:
    return genai_types.Part(function_call=genai_types.FunctionCall(name=name, args=args))


def _response(name: str, body: dict) -> genai_types.Part:
    return genai_types.Part(
        function_response=genai_types.FunctionResponse(name=name, response=body)
    )


class _TwoPasses(BaseAgent):
    """An account read, an insufficient verdict, then a pass that reads the
    campaigns the account listed."""

    async def _run_async_impl(self, ctx):
        def event(*parts, author=AGENT_NAME, delta=None):
            return Event(
                invocation_id=ctx.invocation_id,
                author=author,
                content=genai_types.Content(role="model", parts=list(parts)) if parts else None,
                actions=EventActions(state_delta=delta or {}),
            )

        overview = {
            "id": "a1",
            "name": "Chevy",
            "campaigns": [
                {"id": "c1", "name": "Truck Launch", "status": "live"},
                {"id": "c2", "name": "Equinox", "status": "paused"},
            ],
        }
        yield event(_call("get_account_overview", account_id="a1", purpose="for the big picture"))
        yield event(_response("get_account_overview", overview))
        yield event(author="critic", delta={"critic_verdict": {"sufficient": False}})
        yield event(
            _call("get_campaign", campaign_id="c1", purpose="for recent launches"),
            _call("get_campaign", campaign_id="c2", purpose="for recent launches"),
        )


async def test_a_turn_streams_named_lines_and_the_retry():
    root = SequentialAgent(
        name="gub_root",
        sub_agents=[
            _TwoPasses(name="two_passes"),
            FormatGate(name="format_gate", sub_agents=[_scripted([_valid_dict()])]),
        ],
    )
    runner = InMemoryRunner(agent=AskTurn(name="ask", sub_agents=[root]), app_name="gub")
    session = await runner.session_service.create_session(app_name="gub", user_id="u")
    message = genai_types.Content(role="user", parts=[genai_types.Part(text="how is chevy?")])
    streamed = [
        e async for e in runner.run_async(user_id="u", session_id=session.id, new_message=message)
    ]
    lines = [
        e.custom_metadata[PROGRESS_KEY]["text"]
        for e in streamed
        if e.author == ASK_AUTHOR and PROGRESS_KEY in (e.custom_metadata or {})
    ]
    assert lines[:5] == [
        "Reading the question",
        "Reading an account for the big picture",
        "Reading 2 more current campaigns",
        "Reading Truck Launch for recent launches",
        "Reading Equinox for recent launches",
    ]
