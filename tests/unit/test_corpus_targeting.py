"""
Targeting a corpus (tools/corpus.py): a turn that names one is searched in that
corpus alone.

Pinned here: `decision_from` settles `corpus` in code (a slash command wins
and counts before the router answers, the router's value only if known,
nothing at all where corpora are off); the dispatcher sends such a turn down
the deep path whatever its intent; and `corpus_gate` leaves the named corpus's
tool as the only one offered, touching nothing on any other turn.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from gub_agent import config
from gub_agent.agents.dispatcher import DEEP, SMALLTALK, choose
from gub_agent.agents.router import ROUTER_STATE_KEY, decision_from
from gub_agent.agents.tool_gate import corpus_gate
from gub_agent.schemas.router import RouterDecision


@pytest.fixture
def corpora_on(monkeypatch):
    monkeypatch.setattr(config, "ASK_CONTRACT", True)
    monkeypatch.setattr(config, "CORPUS_SOURCE", True)


def _ctx(text: str, decision: dict | None = None):
    state = {} if decision is None else {ROUTER_STATE_KEY: decision}
    return SimpleNamespace(
        invocation_id="inv",
        session=SimpleNamespace(state=state, events=[]),
        user_content=SimpleNamespace(parts=[SimpleNamespace(text=text)]),
    )


SMALLTALK_DECISION = {"intent": "smalltalk", "confidence": 0.9}


def test_a_slash_command_counts_before_the_router_answers(corpora_on):
    assert decision_from(_ctx("/hr what is the PTO policy"), log=False).corpus == "anoma"


def test_a_slash_command_beats_the_routers_value(corpora_on):
    decision = {"intent": "exploratory", "confidence": 0.9, "corpus": "dna"}
    assert decision_from(_ctx("/ci awards", decision), log=False).corpus == "central-intelligence"


def test_the_routers_value_counts_only_for_a_known_corpus(corpora_on):
    known = {"intent": "exploratory", "confidence": 0.9, "corpus": "dna"}
    unknown = {"intent": "exploratory", "confidence": 0.9, "corpus": "legal"}
    assert decision_from(_ctx("ask DNA about clients", known), log=False).corpus == "dna"
    assert decision_from(_ctx("ask legal about it", unknown), log=False).corpus is None


def test_nothing_is_targeted_where_corpora_are_off(monkeypatch):
    monkeypatch.setattr(config, "CORPUS_SOURCE", False)
    decision = {"intent": "exploratory", "confidence": 0.9, "corpus": "dna"}
    assert decision_from(_ctx("/hr PTO", decision), log=False).corpus is None


def test_a_targeted_turn_takes_the_deep_path_whatever_its_intent():
    assert choose(RouterDecision(intent="smalltalk", confidence=0.9)) == SMALLTALK
    assert choose(RouterDecision(intent="smalltalk", confidence=0.9, corpus="dna")) == DEEP
    lookup = RouterDecision(
        intent="account_facts", confidence=0.9, entity_surface="X", corpus="ci"
    )
    assert choose(lookup) == DEEP


# ── the gate ─────────────────────────────────────────────────────────────────


def _request(*names: str):
    declarations = [SimpleNamespace(name=n) for n in names]
    return SimpleNamespace(
        config=SimpleNamespace(tools=[SimpleNamespace(function_declarations=declarations)]),
        tools_dict={n: object() for n in names},
    )


TOOLS = ("find", "org_query", "search_anoma", "search_dna", "search_central_intelligence")


def _offered(request) -> list[str]:
    return [d.name for t in request.config.tools for d in t.function_declarations]


def test_a_targeted_turn_is_offered_that_corpus_alone(corpora_on):
    request = _request(*TOOLS)
    corpus_gate(_ctx("/dna what do I do with an angry client?", SMALLTALK_DECISION), request)
    assert _offered(request) == ["search_dna"]
    assert list(request.tools_dict) == ["search_dna"]


def test_any_other_turn_is_untouched(corpora_on):
    request = _request(*TOOLS)
    decision = {"intent": "exploratory", "confidence": 0.9}
    corpus_gate(_ctx("how is the Chevy campaign doing?", decision), request)
    assert _offered(request) == list(TOOLS)


def test_the_gate_does_nothing_where_corpora_are_off(monkeypatch):
    monkeypatch.setattr(config, "CORPUS_SOURCE", False)
    request = _request(*TOOLS)
    corpus_gate(_ctx("/dna angry clients"), request)
    assert _offered(request) == list(TOOLS)
