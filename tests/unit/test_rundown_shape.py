"""
The rundown shape (BE-5) and the executor's FORMAT (FE-6b) — the formatter's
RUNDOWN rule, the budgets it runs under, and which turns get them.

THE PROBLEM. A broad question ("how is Chevy doing?") is answered by an
executor that wrote a paragraph per campaign. The formatter then had to fit it
into 25-word bullets and 250 words in all (follow-ups and assumptions counted),
and a table-first shape rule that said "two or more entities across two or more
metrics -> one table": the narrative had no home and 3 of 4 live Chevy
exploratory payloads carried no text or bullets at all.

THE FIX, pinned here:
  * the formatter prompt gets a RUNDOWN rule AHEAD of the table rule: three or
    more entities with narrative -> one bullet per entity, 40 words, up to 12 in
    at most two blocks, 450 words in all, never tables alone over 1,500 chars of
    narrative;
  * the rundown's WORD budgets (bullet 40, total 450) are the contract's, not
    only the prompt's, and they apply to the turns the router calls exploratory
    or assessment (the question's own words when there is no intent). Every
    other turn keeps today's budgets and today's feedback. The bullet COUNT (12)
    and the block count (2) are the prompt's alone: the contract only widens;
  * they reach ADK's own validation of the formatter's reply, and the early
    abort's scan, and nothing else — no leak into the pipeline around the gate;
  * the executor writes in the shape the synthesizer will (bold opener, a bullet
    per entity, no tables), so the voice does not flip at the end — for an
    ANSWER: the bare `NO_COMPANY_RECORDS` marker and a request to rephrase keep
    their own shapes, and the Format rule says so.

The gate-flow tests run the real `FormatGate`; two of them run the REAL
formatter LlmAgent through ADK with only the model stubbed, because "the
budgets reach ADK's in-run validation" cannot be shown against a stand-in.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from google.adk.agents import BaseAgent
from google.adk.events import Event, EventActions

from gub_agent import config
from gub_agent.agents.evidence_index import (
    reset_evidence_index,
    set_answer_draft,
)
from gub_agent.agents.format_gate import FormatGate
from gub_agent.agents.router import ROUTER_STATE_KEY
from gub_agent.prompts import EXECUTOR_INSTRUCTION, FORMATTER_INSTRUCTION

from .test_brief_question import EXECUTOR, _ctx, _real
from .test_format_gate import (
    INV,
    _scripted,
    _seed_index,
    _valid_dict,
)


@pytest.fixture(autouse=True)
def _no_evidence_rows_event(monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_ROWS_EVENT", False)
    yield
    reset_evidence_index(SimpleNamespace(invocation_id=INV))  # the draft store is process-wide


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── the formatter's RUNDOWN rule ─────────────────────────────────────────────


def test_the_rundown_rule_comes_before_the_table_rule_in_a_first_match_wins_list():
    prompt = _flat(FORMATTER_INSTRUCTION)

    first_match = prompt.index("FIRST match wins")
    rundown = prompt.index("RUNDOWN")
    table = prompt.index("Three or more fields of one entity")

    assert first_match < rundown < table
    # …and it says so, so a model that matches both knows which wins
    assert "This rule comes BEFORE the table rule" in prompt


def test_the_rundown_rule_states_its_gate_and_no_caps():
    prompt = _flat(FORMATTER_INSTRUCTION)
    rule = prompt[prompt.index("RUNDOWN") : prompt.index("Three or more fields of one entity")]

    for needle in (
        "ONE BULLET PER ENTITY",
        "THREE OR MORE entities",
        "One bullet for EVERY entity the executor wrote about: never drop one for length",
        "more than 1,500 characters of narrative",
        "INTENT is exploratory or assessment",
        "with no INTENT line",
    ):
        assert needle in rule, needle
    # each bullet cites its own entity, as the list rule's bullets do
    assert "an evidence id of THAT entity" in rule


def test_the_prompt_says_what_the_question_and_intent_lines_are():
    prompt = _flat(FORMATTER_INSTRUCTION)

    assert "QUESTION: (what the reader asked) and INTENT:" in prompt
    assert "context, never evidence" in prompt
    assert "No INTENT line means the classification is unknown" in prompt


def test_the_prompt_sets_no_word_or_count_caps():
    """#130: Ava's answers have no caps at the base. The prompt asks for
    concision in words, never a number of words or items."""
    prompt = _flat(FORMATTER_INSTRUCTION)

    assert not re.search(r"\b\d+ words\b|or fewer|at most \d|At most \d", prompt)
    assert "An answer has no length limit" in prompt
    assert "At least 2 follow_ups are REQUIRED" in prompt


def test_a_fact_question_keeps_todays_shape_rules():
    """The lines a lookup is shaped by — the table rule, the list rule, the
    assessment rule, the single-fact rule — are still there, without caps."""
    prompt = _flat(FORMATTER_INSTRUCTION)

    assert (
        "Three or more fields of one entity, or two or more entities across two or more "
        "metrics → one table whose last column is the source id." in prompt
    )
    assert (
        "A LIST of records — three or more entities, even with a single attribute each → "
        "ONE BULLET PER RECORD, for EVERY record" in prompt
    )
    assert "ASSESSMENT question → a few bullets, one point each" in prompt
    assert "Otherwise — a single FACT → one short text block." in prompt
    assert "headline IS the answer: the value for a fact question" in prompt


# ── the executor's FORMAT (FE-6b) ────────────────────────────────────────────


def test_the_executor_writes_in_the_shape_the_synthesizer_will():
    """The synthesizer opens with the answer in one bold sentence, then a bullet
    per named thing — the name in bold, an em dash, the point — and never a
    table or a heading (a chat client renders neither). The executor's draft is
    what the reader watches before that, so it is told the same."""
    prompt = _flat(EXECUTOR_INSTRUCTION)

    assert "one sentence on its own line, in bold" in prompt
    assert "one bullet per entity: its name in bold, an em dash, then the point" in prompt
    assert '"- **<name>** — <status>, <dates and figures>; <what is at risk or next>."' in prompt
    assert "No markdown headings and no tables" in prompt
    # …and no longer told to write a table the chat bubble shows as raw pipes
    assert "brief tables" not in prompt
    assert "Use bullet points or brief" not in prompt


def test_the_executor_does_not_close_with_an_offer_the_synthesizer_forbids():
    """The synthesizer never closes with a question, an offer or a "next step"
    line: the reply carries the next questions as buttons. A draft that ended on
    "want me to go deeper?" would lose that line when the answer settles — the
    voice flip this prompt exists to prevent."""
    prompt = _flat(EXECUTOR_INSTRUCTION)

    assert "An offer to go deeper" not in prompt
    assert "offer to drill in rather than dump" not in prompt
    assert "No closing offer: the reply carries the next questions as tappable buttons" in prompt
    assert 'do not end on a question, an offer or a "next step" line' in prompt
    assert 'Do not close with a question, an offer or a "next step" line' in prompt
    # the figures are bold in the synthesizer's reply as the names are
    assert "Bold the names, the figures and the opening sentence" in prompt


def test_the_no_tables_rule_leaves_the_verbatim_status_writeup_alone():
    """ "No markdown headings and no tables" must not contradict the one case the
    prompt tells the executor to render a status document unchanged."""
    prompt = _flat(EXECUTOR_INSTRUCTION)

    assert "Rendering `statusMarkdown` verbatim is ONLY for explicit" in prompt
    format_rule = prompt[prompt.index("No markdown headings and no tables") :]
    assert "The one exception is `statusMarkdown` rendered verbatim" in format_rule[:400]


def _format_rules(prompt: str) -> str:
    """The executor's Format rule, from its heading to the next rule."""
    return prompt[prompt.index("**Format**:") : prompt.index("**Never expose internal identifiers")]


def test_the_executors_format_rules_are_for_answers_not_for_the_abstain_or_the_ask():
    """Scope tells the executor to reply `NO_COMPANY_RECORDS` alone, or to ask the
    reader to rephrase. The Format rule then told EVERY reply to open on a bold
    sentence and never to end on a question. The marker is recognised only as the
    bare word (the gate, the critic's pass and the bot all read it as a prefix), so
    a bolded one reads as an answer; and the ask IS a question. The Format rule now
    says whom it is for, before the rules it exempts them from."""
    prompt = _flat(EXECUTOR_INSTRUCTION)
    rules = _format_rules(prompt)
    lead = rules[: rules.index("- Open with the answer itself")]

    assert "The rules below shape an ANSWER" in lead
    assert (
        "`NO_COMPANY_RECORDS` is that one word and nothing else — never bold, never quoted, "
        "never inside a sentence" in lead
    )
    assert (
        "a request to rephrase is one short plain question with no bold opener: "
        "the only reply that may end on a question" in lead
    )
    assert rules.index("shape an ANSWER") < rules.index("in bold — the value for a fact")
    assert rules.index("the only reply that may end on a question") < rules.index(
        'Do not close with a question, an offer or a "next step" line'
    )
    # …and the two Scope bullets say the same where they are first read
    scope = prompt[: prompt.index("## How to work")]
    assert (
        "Respond with EXACTLY `NO_COMPANY_RECORDS` and nothing else — plain, never bold or quoted."
        in scope
    )
    assert (
        "That plain question is the whole reply: the Format rules below are for answers." in scope
    )


def test_the_bold_rule_leaves_room_for_the_bold_opener():
    """The opener is ONE WHOLE LINE in bold, so "never a whole line of prose" in the
    same rule contradicted it: the rule now names the opener as the one exception."""
    rules = _format_rules(_flat(EXECUTOR_INSTRUCTION))

    assert "one sentence on its own line, in bold" in rules
    assert "never a whole line of prose" not in rules
    assert (
        "the opening sentence is the one whole line that is bold, and no other line or "
        "sentence of prose is" in rules
    )


def test_the_executors_example_is_a_pattern_not_a_real_record():
    """The prompt's example must not be a name the model can echo back as a
    fact (and the repo is public): placeholders, nothing from a real account."""
    prompt = _flat(EXECUTOR_INSTRUCTION)
    start = prompt.index("The pattern, with the placeholders")

    assert "<name>" in prompt[start : start + 300]
    for real in ("Silverado", "Chevy", "Utah"):
        assert real not in prompt[start : start + 300]


# ── which turns are rundowns ─────────────────────────────────────────────────


# ── the gate: the budgets follow the question ────────────────────────────────

# 30 words: over the standard 25-word budget, inside the rundown's 40.


async def _run(ctx, script, draft: str | None = None):
    """Run the real gate over a scripted formatter: (events, the formatter)."""
    _seed_index()
    if draft is not None:
        set_answer_draft(INV, draft)
    formatter = _scripted(script)
    gate = FormatGate(name="format_gate", sub_agents=[formatter])
    return [e async for e in gate.run_async(ctx)], formatter


# ── the real formatter: ADK's own validation, and the early abort's scan ────


class _Router(BaseAgent):
    """The router, reduced to what the gate reads: its output_key's event
    carrying this turn's decision in a state_delta. State seeded BEFORE the run
    is an earlier turn's decision to the gate, and names no intent."""

    decision: dict

    async def _run_async_impl(self, ctx):
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            actions=EventActions(state_delta={ROUTER_STATE_KEY: self.decision}),
        )


# ── the brief is the one BE-4 wrote ──────────────────────────────────────────


async def test_the_rundown_adds_nothing_to_the_brief():
    """The brief keeps its two header lines and gains no third (A2-3's
    contract: byte for byte)."""
    _, formatter = await _run(
        await _ctx("how is chevy doing?", _real("exploratory")), [_valid_dict()]
    )

    [brief] = formatter.briefs
    assert brief.startswith(
        "QUESTION: how is chevy doing?\nINTENT: exploratory\n\nEXECUTOR ANSWER (render this"
    )
    assert f"EXECUTOR ANSWER (render this — do not add facts):\n{EXECUTOR}\n" in brief
    assert "RUNDOWN" not in brief and "450" not in brief


def test_a_cut_is_never_blamed_on_a_source():
    """2026-12-09, "what about nyc?" (creatives free tomorrow): 23 people in the
    evidence, 7 bullets in the answer, and "UB did not send me the names of
    the other 16". There is no cap any more (#130); if a surface ever shows
    fewer records, that is said as the answer's own choice."""
    prompt = _flat(FORMATTER_INSTRUCTION)
    assert "Never blame a source for what you left out." in prompt
    assert "Never write that a source, UB or a tool did not send, return or give names" in prompt
    assert "keep that line, verbatim, as one of the assumptions" in prompt


def test_staffing_answers_name_each_persons_own_planner():
    """The same answer said "Runn" for London creatives who all come from Float:
    the prompt's only example named Runn. The planner is each row's source."""
    from gub_agent.prompts.executor import RESOURCING_GUIDANCE

    prompt = _flat(RESOURCING_GUIDANCE)
    assert "by THEIR row's `source` (runn → Runn, float → Float" in prompt
    assert "Never name a planner the rows don't say." in prompt
