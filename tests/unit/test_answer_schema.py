"""
schemas.answer — the answer contract's validators (blend 03).

What used to be prompt requests policed by the critic LLM is now pydantic:
filler, budgets, table shape, and the facts↔citations equality that the bot's
Workspace conflict filter (blend 05) depends on. These tests are the contract's
pin — a payload the executor pipeline emits and the bot renders must be
constructible exactly under these rules.
"""

from __future__ import annotations

import typing

import pytest
from pydantic import ValidationError

from gub_agent.schemas import AnswerPayload
from gub_agent.schemas.answer import Block, count_words


def _answer(**over) -> dict:
    base = {
        "kind": "answer",
        "headline": "7 live campaigns",
        "blocks": [{"kind": "text", "text": "chevy runs 7 live campaigns."}],
        "citations": ["org_query:c1:total"],
        "facts": [{"evidence_id": "org_query:c1:total", "value": "7"}],
    }
    base.update(over)
    return base


async def test_a_valid_answer_parses_and_dumps_wire_shape():
    payload = AnswerPayload.model_validate(_answer())
    dumped = payload.model_dump(exclude_none=True)
    assert dumped["kind"] == "answer"
    assert dumped["blocks"][0] == {"kind": "text", "text": "chevy runs 7 live campaigns."}


@pytest.mark.parametrize(
    "headline",
    [
        "Sure, chevy has 7 campaigns",
        "Here is the campaign count",
        "Конечно, у chevy 7 кампаний",
        "Отличный вопрос про chevy",
    ],
)
async def test_filler_fails_the_headline(headline):
    with pytest.raises(ValidationError, match="filler"):
        AnswerPayload.model_validate(_answer(headline=headline))


async def test_filler_is_word_bounded_not_substring():
    """'ensure'/'measure' must not trip the 'sure' pattern."""
    AnswerPayload.model_validate(_answer(headline="Measures ensure 7 live campaigns"))


async def test_filler_fails_text_blocks_and_bullets():
    with pytest.raises(ValidationError, match="filler"):
        AnswerPayload.model_validate(
            _answer(blocks=[{"kind": "text", "text": "Here is what chevy runs."}])
        )
    with pytest.raises(ValidationError, match="filler"):
        AnswerPayload.model_validate(
            _answer(blocks=[{"kind": "bullets", "items": ["вот что нашлось"]}])
        )


async def test_table_rows_must_match_columns():
    with pytest.raises(ValidationError, match="cells"):
        AnswerPayload.model_validate(
            _answer(
                blocks=[
                    {
                        "kind": "table",
                        "columns": ["Campaign", "Budget", "Source"],
                        "rows": [["Q3 push", "1200000"]],
                    }
                ]
            )
        )


async def test_table_cells_do_not_spend_the_prose_budget():
    """The 250-word budget governs how much the answer SAYS. Counting table
    cells made it the real cap on table length: a twenty-row ranking blew the
    budget on data alone and the table shrank instead (live 2026-09-16)."""
    big = _answer(
        blocks=[
            {
                "kind": "table",
                "columns": ["Campaign", "Budget"],
                "rows": [[f"Chevrolet campaign number {i}", "5,130,085.67"] for i in range(60)],
            }
        ]
    )
    payload = AnswerPayload.model_validate(big)
    assert len(payload.blocks[0].rows) == 60


async def test_table_row_count_is_not_capped():
    """A "top 20" answer capped at ten rows contradicted its own headline on
    screen (live 2026-09-16). The contract no longer bounds row count at all:
    the only real limit is Chat's widget budget, and that is the renderer's to
    enforce visibly rather than the schema's to enforce silently."""
    for n in (20, 50, 200):
        payload = AnswerPayload.model_validate(
            _answer(blocks=[{"kind": "table", "columns": ["a", "b"], "rows": [["x", "y"]] * n}])
        )
        assert len(payload.blocks[0].rows) == n


async def test_table_column_and_row_bounds():
    with pytest.raises(ValidationError):
        AnswerPayload.model_validate(
            _answer(blocks=[{"kind": "table", "columns": ["one"], "rows": [["x"]]}])
        )
    # No row ceiling any more — see test_table_row_count_is_not_capped.


async def test_facts_must_echo_exactly_the_citations():
    # cited but not carried — would silently disable 05's conflict filter
    with pytest.raises(ValidationError, match="cited but not echoed"):
        AnswerPayload.model_validate(_answer(facts=[]))
    # carried but not cited
    with pytest.raises(ValidationError, match="not cited"):
        AnswerPayload.model_validate(
            _answer(
                facts=[
                    {"evidence_id": "org_query:c1:total", "value": "7"},
                    {"evidence_id": "org_query:c9:budget", "value": "5"},
                ]
            )
        )


async def test_an_answer_needs_blocks_and_citations():
    with pytest.raises(ValidationError, match="at least one block"):
        AnswerPayload.model_validate(_answer(blocks=[]))
    with pytest.raises(ValidationError, match="citation"):
        AnswerPayload.model_validate(_answer(citations=[], facts=[]))


async def test_abstain_is_valid_with_nothing_but_a_headline():
    payload = AnswerPayload.model_validate({"kind": "abstain", "headline": "NO_COMPANY_RECORDS"})
    assert payload.blocks == []
    assert payload.citations == []


async def test_candidates_only_on_clarify():
    candidate = {"name": "chevy (account)"}
    clarify = AnswerPayload.model_validate(
        {"kind": "clarify", "headline": "Which chevy?", "candidates": [candidate]}
    )
    assert clarify.candidates[0].name == "chevy (account)"
    with pytest.raises(ValidationError, match="clarify"):
        AnswerPayload.model_validate(_answer(candidates=[candidate]))


async def test_payload_converts_to_a_genai_response_schema():
    """The formatter runs with output_schema=AnswerPayload, so the genai SDK
    must be able to turn the model into a Vertex Schema. A discriminated union
    (oneOf + discriminator) fails this conversion with extra_forbidden — the
    formatter then dies CLIENT-side in ~200ms on every attempt and the gate
    only ever ships template renders (live-verified 2026-09-10). The Block
    union must stay a plain union (anyOf)."""
    from google.genai import _transformers

    schema = _transformers.t_schema(None, AnswerPayload)
    assert schema.properties["blocks"].items.any_of is not None
    assert len(schema.properties["blocks"].items.any_of) == 3


async def test_count_words_matches_the_eval_definition():
    """Tokens need a letter or digit to count — same rule as metrics.ts."""
    assert count_words("chevy has 7 live campaigns") == 5
    assert count_words("— · [] ") == 0
    assert count_words("бюджет 1,200,000 ₽") == 2


# ── follow-ups and assumptions are not the answer (BE-5) ─────────────────────


def _words(n: int) -> str:
    return " ".join(["word"] * n)


def _bullets(*sizes: int) -> dict:
    return {"kind": "bullets", "items": [_words(n) for n in sizes]}


def _prose(total: int, **over) -> dict:
    """An answer whose headline + text + bullets are exactly `total` words: a
    20-word headline, a 60-word text block, and bullets of at most 25 for the
    rest (so the standard per-bullet budget holds)."""
    rest = total - 20 - 60
    sizes = [25] * (rest // 25) + ([rest % 25] if rest % 25 else [])
    blocks = [{"kind": "text", "text": _words(60)}]
    for i in range(0, len(sizes), 7):  # a bullet block holds at most 7 items
        blocks.append(_bullets(*sizes[i : i + 7]))
    return _answer(headline=_words(20), blocks=blocks, **over)


# ── the rundown's budgets (BE-5) ─────────────────────────────────────────────


def _rundown_answer(bullets_per_block: list[list[int]], headline: int = 15, **over) -> dict:
    return _answer(
        headline=_words(headline),
        blocks=[_bullets(*sizes) for sizes in bullets_per_block],
        **over,
    )


async def test_the_wire_keeps_its_block_kinds_and_fields():
    """The bot's zod mirror (`render-answer.ts`) is hash-pinned and parses
    `blocks` as a discriminated union over exactly these kinds: a new kind
    would fail that parse and drop the payload to prose."""
    kinds = {block.model_fields["kind"].default for block in typing.get_args(Block)}
    assert kinds == {"table", "bullets", "text"}
    assert set(AnswerPayload.model_fields) == {
        "kind",
        "headline",
        "blocks",
        "citations",
        "facts",
        "assumptions",
        "follow_ups",
        "candidates",
    }
    schema = AnswerPayload.model_json_schema()
    # No caps at the base (#130): no count limit on blocks, bullets, columns,
    # follow-ups or assumptions.
    assert "maxItems" not in schema["properties"]["blocks"]
    assert "maxItems" not in schema["$defs"]["BulletBlock"]["properties"]["items"]
    assert "maxItems" not in schema["$defs"]["TableBlock"]["properties"]["columns"]
    assert "maxItems" not in schema["properties"]["follow_ups"]
    assert "maxItems" not in schema["properties"]["assumptions"]


async def test_there_are_no_caps_on_an_answer():
    """#130. 2026-12-09, "what about nyc?": 23 people were free and the answer
    showed 7, then said UB had not sent the rest. Length is the question's and
    the data's: any number of long bullets, blocks, columns, follow-ups and
    assumptions, and a long headline, all parse."""
    long = " ".join(["word"] * 80)
    payload = AnswerPayload.model_validate(
        _answer(
            headline="23 creatives in NYC have time tomorrow, " + long,
            blocks=[
                {"kind": "bullets", "items": [f"Person {i} is free, {long}" for i in range(23)]},
                {"kind": "bullets", "items": ["more"] * 10},
                {"kind": "text", "text": long},
                {"kind": "text", "text": long},
                {
                    "kind": "table",
                    "columns": [f"c{i}" for i in range(9)],
                    "rows": [[str(i)] * 9 for i in range(40)],
                },
            ],
            follow_ups=[f"What about office {i}?" for i in range(5)],
            assumptions=["Creatives: " + long, "Tomorrow is Thursday 10 December", "Third"],
        )
    )
    assert len(payload.blocks[0].items) == 23
    assert count_words(payload.headline) > 80
