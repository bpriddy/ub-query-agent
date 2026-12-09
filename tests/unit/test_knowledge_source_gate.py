"""
The HR handbook is offered only on an /ask engine that turns it on
(config.KNOWLEDGE_SOURCE).

Both flags are read at import, so each mode is imported in its own
interpreter. Without KNOWLEDGE_SOURCE an /ask engine is offered exactly what it
was and its prompt never names the handbook. With it, `search_hr_handbook` follows
the resourcing tools and the handbook section is appended. KNOWLEDGE_SOURCE alone, on an
engine without the /ask contract, changes nothing.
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
