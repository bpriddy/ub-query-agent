"""
The corpora are offered only on an /ask engine that turns them on
(config.CORPUS_SOURCE). Both flags are read at import, so each mode is
imported in its own interpreter (as in test_knowledge_source_gate.py).

Without CORPUS_SOURCE an /ask engine is offered exactly what it was, and
neither its executor nor its router prompt names a corpus. With it, the
`search_<id>` tools follow the resourcing tools and both prompts carry the
corpus sections. CORPUS_SOURCE alone, on the chat engine, changes nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

PROBE = """
import asyncio, json
from gub_agent import agent
from gub_agent.agents.router import router_agent
from gub_agent.tools import ALL_TOOLS
ex = agent.executor_agent
async def text(a):
    from tests.helpers import invocation_ctx
    from google.adk.agents.readonly_context import ReadonlyContext
    ctx = await invocation_ctx()
    instr, _ = await a.canonical_instruction(ReadonlyContext(ctx))
    return instr
print(json.dumps({
    "tools": [t.__name__ for t in ex.tools],
    "all": [t.__name__ for t in ALL_TOOLS],
    "executor_prompt": "search_dna" in asyncio.run(text(ex)),
    "router_prompt": "- corpus:" in asyncio.run(text(router_agent)),
}))
"""

FLAGS = ("ASK_CONTRACT", "KNOWLEDGE_SOURCE", "CORPUS_SOURCE")
RESOURCING = ["resourcing_catalog", "resourcing_allocations", "resourcing_capacity"]
CORPORA = ["search_anoma", "search_central_intelligence", "search_dna"]  # registry order


def _probe(ask: str | None, corpora: str | None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in FLAGS}
    if ask is not None:
        env["ASK_CONTRACT"] = ask
    if corpora is not None:
        env["CORPUS_SOURCE"] = corpora
    out = subprocess.run(
        [sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_an_ask_engine_without_corpora_is_unchanged():
    probe = _probe("1", None)
    assert probe["tools"] == [*probe["all"], *RESOURCING]
    assert probe["executor_prompt"] is False
    assert probe["router_prompt"] is False


def test_an_ask_engine_with_corpora_is_offered_them_and_told_about_them():
    probe = _probe("1", "1")
    assert probe["tools"] == [*probe["all"], *RESOURCING, *CORPORA]
    assert probe["executor_prompt"] is True
    assert probe["router_prompt"] is True


def test_corpora_alone_do_not_touch_the_chat_engine():
    probe = _probe(None, "1")
    assert probe["tools"] == probe["all"]
    assert probe["executor_prompt"] is False
    assert probe["router_prompt"] is False
