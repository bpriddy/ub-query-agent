"""
The HR handbook is offered only on an /ask engine that turns it on
(config.KNOWLEDGE_SOURCE).

Both flags are read at import, so each mode is imported in its own
interpreter. Without KNOWLEDGE_SOURCE an /ask engine is offered exactly what it
was and its prompt never names the handbook. With it, `search_hr_handbook` follows
the resourcing tools and the handbook section is appended. KNOWLEDGE_SOURCE alone, on an
engine without the /ask contract, changes nothing. With the relay off and the
corpora on (prod from gemini-drives docs/PLAN.md §6), an /ask answer still
reports `knowledge`, as `skipped`: the wire does not change.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

PROBE = """
import asyncio, json
from gub_agent import agent
from gub_agent.tools import ALL_TOOLS
ex = agent.executor_agent
async def text():
    from tests.helpers import invocation_ctx
    from google.adk.agents.readonly_context import ReadonlyContext
    ctx = await invocation_ctx()
    instr, _ = await ex.canonical_instruction(ReadonlyContext(ctx))
    return instr
print(json.dumps({
    "tools": [t.__name__ for t in ex.tools],
    "all": [t.__name__ for t in ALL_TOOLS],
    "handbook_in_prompt": "search_hr_handbook" in asyncio.run(text()),
}))
"""

FLAGS = ("ASK_CONTRACT", "KNOWLEDGE_SOURCE")


def _probe(ask: str | None, knowledge: str | None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in FLAGS}
    if ask is not None:
        env["ASK_CONTRACT"] = ask
    if knowledge is not None:
        env["KNOWLEDGE_SOURCE"] = knowledge
    out = subprocess.run(
        [sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_an_ask_engine_without_the_handbook_is_unchanged():
    probe = _probe("1", None)
    assert probe["tools"] == [
        *probe["all"],
        "resourcing_catalog",
        "resourcing_allocations",
        "resourcing_capacity",
    ]
    assert probe["handbook_in_prompt"] is False


def test_an_ask_engine_with_the_handbook_is_offered_and_told_about_it():
    probe = _probe("1", "1")
    assert probe["tools"] == [
        *probe["all"],
        "resourcing_catalog",
        "resourcing_allocations",
        "resourcing_capacity",
        "search_hr_handbook",
    ]
    assert probe["handbook_in_prompt"] is True


def test_the_handbook_alone_does_not_touch_the_chat_engine():
    probe = _probe(None, "1")
    assert probe["tools"] == probe["all"]
    assert probe["handbook_in_prompt"] is False


# ── the wire with the relay off (gemini-drives docs/PLAN.md §6.2) ───────────
#
# Prod turns KNOWLEDGE_SOURCE off and lets corpus `anoma` answer HR questions.
# UB and its clients must see no change of shape: `knowledge` is still a
# source on every answer, reported `skipped` (agents/ask.py SourceLog.reports,
# schemas/ask.py's every-source rule, query_service/app.py's error answer).

WIRE_PROBE = """
import asyncio, json
from tests.unit.test_knowledge_source_gate import _hr_turn_on_prod_flags
print(json.dumps(asyncio.run(_hr_turn_on_prod_flags())))
"""


async def _hr_turn_on_prod_flags() -> dict:
    """Run in the probe's interpreter, with its flags: the executor's tools,
    the sources an /ask turn reports when `search_anoma` answered an HR
    question, and the sources of the query service's own error answer."""
    from types import SimpleNamespace

    from google.adk.agents import BaseAgent
    from google.adk.events import Event, EventActions
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    from gub_agent import agent
    from gub_agent.agents.ask import ASK_ANSWER_KEY, AskTurn
    from gub_agent.agents.evidence_index import record_evidence, reset_evidence_index
    from gub_agent.agents.formatter import ANSWER_STATE_KEY
    from query_service.app import error_answer
    from tests.unit.test_format_gate import _valid_dict

    row = {
        "id": "doc1#0",
        "document_id": "doc1",
        "title": "Anoma (HR handbook): LA holidays",
        "text": "The LA office observes 11 paid holidays.",
    }
    payload = _valid_dict()
    [fact] = payload["facts"]
    fact.update(evidence_id="search_anoma:doc1#0:text", entity_id=None, value=row["text"])
    payload["citations"] = [fact["evidence_id"]]

    class HrTurn(BaseAgent):
        async def _run_async_impl(self, ctx):
            reset_evidence_index(ctx)
            call = types.FunctionCall(name="search_anoma", args={"question": "LA holidays?"})
            yield Event(
                invocation_id=ctx.invocation_id,
                author=self.name,
                content=types.Content(role="model", parts=[types.Part(function_call=call)]),
            )
            out = {"_summary": "11 days.", "passages": [row]}
            record_evidence(SimpleNamespace(name="search_anoma"), {}, ctx, out)
            done = types.FunctionResponse(name="search_anoma", response=out)
            yield Event(
                invocation_id=ctx.invocation_id,
                author=self.name,
                content=types.Content(role="user", parts=[types.Part(function_response=done)]),
            )
            yield Event(
                invocation_id=ctx.invocation_id,
                author=self.name,
                actions=EventActions(state_delta={ANSWER_STATE_KEY: payload}),
            )

    runner = InMemoryRunner(agent=AskTurn(name="ask", sub_agents=[HrTurn(name="gub_root")]))
    session = await runner.session_service.create_session(app_name=runner.app_name, user_id="u")
    message = types.Content(role="user", parts=[types.Part(text="What are the LA holidays?")])
    events = [
        e async for e in runner.run_async(user_id="u", session_id=session.id, new_message=message)
    ]
    return {
        "tools": [t.__name__ for t in agent.executor_agent.tools],
        "sources": events[-1].custom_metadata[ASK_ANSWER_KEY]["sources"],
        "service_error_sources": error_answer("X", "x", None)["sources"],
    }


def _wire_probe(knowledge: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in (*FLAGS, "CORPUS_SOURCE")}
    env |= {"ASK_CONTRACT": "1", "CORPUS_SOURCE": "1", "KNOWLEDGE_SOURCE": knowledge}
    out = subprocess.run(
        [sys.executable, "-c", WIRE_PROBE], env=env, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_with_the_relay_off_knowledge_is_still_reported_skipped():
    off = _wire_probe("0")
    assert "search_hr_handbook" not in off["tools"]
    assert "search_anoma" in off["tools"]
    # Exactly what the engine streams for a source nothing called.
    assert off["sources"]["knowledge"] == {"status": "skipped", "dropped": []}
    assert off["sources"]["workspace"]["status"] == "ok"  # anoma answered
    assert set(off["sources"]) == {"ub", "resourcing", "workspace", "knowledge"}
    assert off["service_error_sources"]["knowledge"] == {"status": "skipped"}

    # Turning the relay off changes nothing UB sees on such a turn.
    on = _wire_probe("1")
    assert "search_hr_handbook" in on["tools"]
    assert on["sources"] == off["sources"]
    assert on["service_error_sources"] == off["service_error_sources"]
