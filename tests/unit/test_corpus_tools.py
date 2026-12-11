"""
The corpora (tools/corpus.py): one Gemini Enterprise app per corpus, searched
as the person.

Pinned here: the registry the engine ships with loads and names one tool per
corpus; slash commands are matched strictly (start of message, known alias,
case aside) and nothing else is; the router's value counts only for a known
corpus and a slash command beats it; a tool calls streamAssist on its own
engine and store with the turn's token, adds the office only where the corpus
takes it, and turns grounded passages into colon-free evidence rows; no call
without a token; failures come back as error dicts; and a cited passage
becomes a `workspace` fact naming its document, while the summary is never citable.
A connector the person has not authorised, and a question Gemini Enterprise
skipped, are said as such, never as "nothing found". Only passages from the
corpus's own data store are kept, and every drop is logged. A passage's title
names its corpus, and a corpus turn's progress line counts what it found.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace

import pytest
from google.adk.agents import BaseAgent
from google.adk.events import Event, EventActions
from google.adk.runners import InMemoryRunner
from google.genai import types as genai_types

from gub_agent.agents import workspace
from gub_agent.agents.ask import (
    ASK_ANSWER_KEY,
    PROGRESS_KEY,
    AskTurn,
    SourceLog,
    build_response,
    source_of,
)
from gub_agent.agents.evidence_index import evidence_index, record_evidence, reset_evidence_index
from gub_agent.agents.formatter import ANSWER_STATE_KEY
from gub_agent.schemas.answer import AnswerPayload
from gub_agent.schemas.ask import AskResponse, Ref
from gub_agent.tools import corpus

from .test_format_gate import _valid_dict

# ── the registry ─────────────────────────────────────────────────────────────


def test_the_shipped_registry_names_one_tool_per_corpus():
    assert {c.id for c in corpus.CORPORA} == {"anoma", "dna", "central-intelligence"}
    assert corpus.TOOL_NAMES == {"search_anoma", "search_dna", "search_central_intelligence"}
    assert [t.__name__ for t in corpus.CORPUS_TOOLS] == [c.tool_name for c in corpus.CORPORA]


def test_each_tool_takes_the_question_and_office_only_where_the_corpus_does():
    params = {t.__name__: list(inspect.signature(t).parameters) for t in corpus.CORPUS_TOOLS}
    assert params["search_anoma"] == ["question", "office", "tool_context"]
    assert params["search_dna"] == ["question", "tool_context"]


def test_a_store_outside_its_engines_collection_is_refused():
    base = "projects/1/locations/global/collections"
    entry = {
        "id": "x",
        "name": "X",
        "description": "d",
        "instructions": "i",
        "aliases": ["x"],
        "context": [],
        "engine": f"{base}/default_collection/engines/corpus-x",
        "data_store": f"{base}/other/dataStores/corpus-x_google_drive",
    }
    with pytest.raises(ValueError, match="collection"):
        corpus.parse_registry(json.dumps({"version": 1, "corpora": [entry]}))


# ── slash commands: strict ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "target", "rest"),
    [
        ("/hr what is the PTO policy", "anoma", "what is the PTO policy"),
        ("  /HR what is the PTO policy", "anoma", "what is the PTO policy"),
        ("/handbook", "anoma", ""),
        ("/dna what do I do with an angry client?", "dna", "what do I do with an angry client?"),
        ("/ci case studies for cars", "central-intelligence", "case studies for cars"),
        ("/central-intelligence awards", "central-intelligence", "awards"),
    ],
)
def test_a_slash_command_names_its_corpus(text, target, rest):
    match = corpus.slash_command(text)
    assert match is not None
    assert (match[0].id, match[1]) == (target, rest)


@pytest.mark.parametrize(
    "text",
    [
        "hey Ava, ask HR what the PTO policy is",  # plain words: the router's job
        "what does /hr say about PTO",  # not at the start
        "/hrx what is PTO",  # unknown alias
        "/legal can I sign this",  # unknown alias
        "/ hr spaced out",  # not a command
        "",
    ],
)
def test_anything_else_is_not_a_command(text):
    assert corpus.slash_command(text) is None


def test_a_slash_command_beats_the_router_and_an_unknown_router_value_is_dropped():
    assert corpus.target_of("dna", "/hr PTO?") == "anoma"
    assert corpus.target_of("dna", "ask DNA about clients") == "dna"
    assert corpus.target_of("legal", "ask legal about it") is None
    assert corpus.target_of(None, "what is the PTO policy") is None


# ── the tool call ────────────────────────────────────────────────────────────


def _ctx(token: str | None = "g-token"):
    return SimpleNamespace(state={} if token is None else {workspace.TOKEN_STATE_KEY: token})


def _tool(name: str):
    return next(t for t in corpus.CORPUS_TOOLS if t.__name__ == name)


def _doc(corpus_id: str, doc: str) -> str:
    """A document's raw resource name in a corpus's own store."""
    return f"{corpus.BY_ID[corpus_id].data_store}/branches/0/documents/{doc}"


RESULT = workspace.WorkspaceResult(
    text="The LA office gets 15 days.",
    passages=[
        workspace.Passage(
            text="Employees in LA accrue 15 days of PTO.",
            refs=[
                Ref(type="doc", id="doc:A1/b", title="LA PTO policy", uri="https://drive/a"),
                Ref(type="doc", id="other", title="Other"),
            ],
            documents=(_doc("anoma", "doc-A1-b"), _doc("anoma", "other")),
        ),
        workspace.Passage(text="   ", refs=[Ref(type="doc", id="d2")]),
        workspace.Passage(text="No ref here.", refs=[]),
    ],
)


def _run(monkeypatch, tool_name, *args, result=RESULT, raises=None, ctx=None, **kwargs):
    calls = []

    async def fake_stream_assist(**kw):
        calls.append(kw)
        if raises is not None:
            raise raises
        return result, False

    monkeypatch.setattr(workspace, "stream_assist", fake_stream_assist)
    out = asyncio.run(_tool(tool_name)(*args, tool_context=ctx or _ctx(), **kwargs))
    return out, calls


def test_a_search_calls_its_own_engine_and_store_as_the_person(monkeypatch):
    out, [call] = _run(monkeypatch, "search_anoma", "How much PTO do I get?", office="LA")
    anoma = corpus.BY_ID["anoma"]
    assert call["engine"] == anoma.engine
    assert call["data_store_ids"] == [anoma.data_store_id]
    assert call["token"] == "g-token"
    assert call["session"] is None
    assert call["query"] == "How much PTO do I get?\n\n(I work in the LA office.)"
    assert out == {
        "_summary": "The LA office gets 15 days.",
        "passages": [
            {
                "id": "doc_A1_b#0",
                "document_id": "doc_A1_b",
                "title": "Anoma (HR handbook): LA PTO policy",
                "text": "Employees in LA accrue 15 days of PTO.",
                "link": "https://drive/a",
            }
        ],
    }


def test_no_token_no_call(monkeypatch):
    out, calls = _run(monkeypatch, "search_dna", "angry clients", ctx=_ctx(None))
    assert calls == []
    assert out["code"] == "WORKSPACE_NOT_CONNECTED"


# A full seat pool, as streamAssist answers it: a one-element array holding a
# 400 FAILED_PRECONDITION. "reached license config quota" is the phrase prod
# logged (gemini-drives docs/PLAN.md P3); the rest of the wording is a sample.
QUOTA_BODY = json.dumps(
    [
        {
            "error": {
                "code": 400,
                "message": (
                    "Unable to assign a license to the user: reached license config quota "
                    "for projects/843516467880/locations/global/licenseConfigs/default."
                ),
                "status": "FAILED_PRECONDITION",
            }
        }
    ]
)


def test_a_failed_call_is_an_error_dict(monkeypatch):
    # Built as workspace._attempt builds it from the response.
    err = workspace.StreamAssistError(400, workspace.error_reason(QUOTA_BODY), QUOTA_BODY[:500])
    assert err.reason == "FAILED_PRECONDITION"
    out, _ = _run(monkeypatch, "search_dna", "angry clients", raises=err)
    assert out["error"] is True and out["status"] == 400
    # No seat for the person: a licence gap, not "Gemini Enterprise is down".
    assert out["code"] == "WORKSPACE_NO_LICENSE"
    assert out["message"] == "You don't have a Gemini Enterprise licence."


def test_any_other_failure_is_an_error_dict_not_a_crash(monkeypatch):
    out, _ = _run(monkeypatch, "search_dna", "angry clients", raises=RuntimeError("boom"))
    assert out["code"] == "CORPUS_UNAVAILABLE"


# ── facts ────────────────────────────────────────────────────────────────────

ROW = {
    "id": "doc_A1_b#0",
    "document_id": "doc_A1_b",
    "title": "LA PTO policy",
    "text": "Employees in LA accrue 15 days of PTO.",
    "link": "https://drive/a",
}


def _payload(evidence_id: str) -> AnswerPayload:
    base = _valid_dict()
    [fact] = base["facts"]
    fact.update(evidence_id=evidence_id, entity_id=None, field="text", value=ROW["text"])
    base["citations"] = [evidence_id]
    return AnswerPayload.model_validate(base)


def _index(invocation_id: str) -> dict:
    ctx = SimpleNamespace(invocation_id=invocation_id)
    reset_evidence_index(ctx)
    record_evidence(
        SimpleNamespace(name="search_anoma"), {}, ctx, {"_summary": "summary", "passages": [ROW]}
    )
    return evidence_index(invocation_id)


def test_a_cited_passage_is_a_workspace_fact_naming_its_document():
    assert source_of("search_anoma") == "workspace"
    log = SourceLog()
    log.called("search_anoma")
    log.answered("search_anoma", {"passages": [ROW]})
    response = build_response(
        _payload("search_anoma:doc_A1_b#0:text"), _index("inv-corpus"), log, None
    )
    [fact] = response.facts
    assert fact.source == "workspace"
    assert fact.ref is not None
    assert fact.ref.model_dump() == {
        "type": "document",
        "id": "doc_A1_b",
        "title": "LA PTO policy",
        "uri": "https://drive/a",
    }
    assert response.sources["workspace"].status == "ok"


def test_the_summary_is_never_citable_evidence():
    # Gemini Enterprise's own answer is `_summary`: the model reads it, but the
    # index skips `_` keys, so no fact can cite it (and an answer citing it
    # could never validate).
    index = _index("inv-corpus-2")
    assert not [key for key in index if "summary" in key]
    assert "search_anoma:doc_A1_b#0" in index


# ── prompts ──────────────────────────────────────────────────────────────────


def test_the_prompts_are_generated_from_the_registry():
    guidance = corpus.executor_guidance()
    note = corpus.router_note()
    for c in corpus.CORPORA:
        assert f"`{c.tool_name}`" in guidance
        assert c.id in note
    assert "also hr, handbook" in note
    assert "{" not in guidance + note  # ADK state injection must find nothing


# ── nothing found, and one search per corpus ─────────────────────────────────


def test_nothing_found_is_said_plainly_without_the_summary(monkeypatch):
    # With nothing grounded, Gemini Enterprise's summary is general knowledge
    # (#133 review: made-up case studies on /ci), so it is dropped.
    empty = workspace.WorkspaceResult(text="Here are three case studies…", passages=[])
    out, _ = _run(monkeypatch, "search_dna", "angry clients", result=empty)
    assert out["passages"] == [] and out["found"] == 0
    assert "_summary" not in out
    assert "Do not search it again" in out["message"]


def test_a_corpus_is_searched_once_per_pass():
    from gub_agent.agents.circuit_breaker import circuit_breaker, reset_tool_budget

    ctx = SimpleNamespace(invocation_id="inv-once", state={})
    reset_tool_budget(ctx)
    dna = SimpleNamespace(name="search_dna")
    ci = SimpleNamespace(name="search_central_intelligence")
    assert circuit_breaker(dna, {"question": "angry clients"}, ctx) is None
    again = circuit_breaker(dna, {"question": "difficult clients"}, ctx)
    assert again is not None and again["code"] == "CORPUS_ALREADY_SEARCHED"
    assert circuit_breaker(ci, {"question": "angry clients"}, ctx) is None
    reset_tool_budget(ctx)  # a critic retry is a new pass
    assert circuit_breaker(dna, {"question": "angry clients"}, ctx) is None


# ── auth and skip are not "nothing found" (gemini-drives docs/PLAN.md P4) ────

CONNECTOR = "projects/843516467880/locations/global/collections/corpus-dna/dataConnector"


def test_an_unauthorised_connector_is_auth_required_not_nothing_found(monkeypatch, caplog):
    unauthorised = workspace.WorkspaceResult(
        text="I can't reach Drive.", unauthorized_connectors=[CONNECTOR]
    )
    with caplog.at_level("WARNING", logger="gub_agent.tools.corpus"):
        out, _ = _run(monkeypatch, "search_dna", "angry clients", result=unauthorised)
    assert out == {
        "error": True,
        "status": 403,
        "code": "CORPUS_AUTH_REQUIRED",
        "message": (
            "To search DNA, open Gemini Enterprise once and allow Drive access, then ask again."
        ),
    }
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert CONNECTOR in caplog.text and "passages=0" in caplog.text
    assert "CORPUS_AUTH_REQUIRED" in caplog.text  # the daily count's key

    # A failed source, with the code UB gets; no link for a client to drop.
    log = SourceLog()
    log.called("search_dna")
    log.answered("search_dna", out)
    report = log.reports()["workspace"]
    assert report.status == "error"
    assert report.error is not None
    assert (report.error.code, report.error.link) == ("CORPUS_AUTH_REQUIRED", None)


def test_the_auth_message_is_words_only(monkeypatch):
    # Ava and Holocron drop every link but UB's /connect.
    unauthorised = workspace.WorkspaceResult(unauthorized_connectors=[CONNECTOR])
    for c in corpus.CORPORA:
        out, _ = _run(monkeypatch, c.tool_name, "a question", result=unauthorised)
        assert out["code"] == "CORPUS_AUTH_REQUIRED"
        assert c.name in out["message"]
        for link in ("http", "://", "www.", ".com"):
            assert link not in out["message"].lower()


def test_passages_found_despite_an_unauthorised_connector_are_kept(monkeypatch, caplog):
    partly = workspace.WorkspaceResult(
        text=RESULT.text, passages=RESULT.passages, unauthorized_connectors=[CONNECTOR]
    )
    with caplog.at_level("WARNING", logger="gub_agent.tools.corpus"):
        out, _ = _run(monkeypatch, "search_anoma", "How much PTO do I get?", result=partly)
    assert "error" not in out
    assert [p["document_id"] for p in out["passages"]] == ["doc_A1_b"]
    assert out["_summary"] == RESULT.text
    assert CONNECTOR in caplog.text and "passages=1" in caplog.text
    assert "CORPUS_AUTH_REQUIRED" not in caplog.text


def test_a_skipped_question_is_not_nothing_found(monkeypatch):
    skipped = workspace.WorkspaceResult(text="I can only help with work questions.", skipped=True)
    out, _ = _run(monkeypatch, "search_dna", "tell me a joke", result=skipped)
    assert out["passages"] == [] and out["found"] == 0 and out["skipped"] is True
    assert "error" not in out and "_summary" not in out
    assert "Gemini Enterprise skipped this question" in out["message"]
    assert "DNA did not answer this question" in out["message"]
    assert "Do not search it again" in out["message"]

    # The source answered: `ok`, not a failed source.
    log = SourceLog()
    log.called("search_dna")
    log.answered("search_dna", out)
    assert log.reports()["workspace"].status == "ok"


def test_the_executor_is_told_what_skipped_means():
    assert "`skipped: true`" in corpus.executor_guidance()


# ── scope: only the corpus's own store (gemini-drives docs/PLAN.md P1.3) ─────

ANOMA = corpus.BY_ID["anoma"]


@pytest.mark.parametrize(
    ("name", "inside"),
    [
        (_doc("anoma", "1AbC"), True),
        # Only the store segment is compared: a reply may spell the project or
        # the collection differently.
        (
            "projects/os-test-491819/locations/global/collections/corpus-anoma"
            "/dataStores/corpus-anoma_google_drive/branches/0/documents/1AbC",
            True,
        ),
        (_doc("dna", "1AbC"), False),  # another corpus's store
        (_doc("anoma", "1AbC").replace("_google_drive/", "_google_drive2/"), False),
        (
            "projects/p/locations/global/collections/default_collection"
            "/dataStores/gdrive_1_google_drive/branches/0/documents/corpus-anoma_google_drive",
            False,  # the store id as a document id is not the store
        ),
        ("projects/p/locations/global/collections/c/dataStores/corpus-anoma_google_drive", False),
        ("https://docs.google.com/document/d/1AbC", False),
        ("", False),
        (None, False),  # no name, no proof
    ],
)
def test_a_document_is_in_a_corpus_only_under_its_own_store(name, inside):
    assert corpus.in_corpus(ANOMA, name) is inside


def _passage(text: str, doc_id: str, documents: tuple) -> workspace.Passage:
    return workspace.Passage(
        text=text,
        refs=[Ref(type="doc", id=doc_id, title=f"Title {doc_id}")],
        documents=documents,
    )


def test_passages_from_outside_the_corpus_are_dropped_and_logged(monkeypatch, caplog):
    other = _doc("dna", "canary")
    mixed = workspace.WorkspaceResult(
        text="Fifteen days, or twenty.",
        passages=[
            _passage("In scope.", "inside", (_doc("anoma", "inside"),)),
            _passage("Secret canary text.", "canary", (other,)),
            _passage("A uri-only reference.", "nameless", (None,)),
            _passage("Built without names.", "unknown", ()),
            # Named after an in-scope document, but read partly from outside.
            workspace.Passage(
                text="Half in, half out.",
                refs=[Ref(type="doc", id="half"), Ref(type="doc", id="canary")],
                documents=(_doc("anoma", "half"), other),
            ),
        ],
    )
    with caplog.at_level("WARNING", logger="gub_agent.tools.corpus"):
        out, _ = _run(monkeypatch, "search_anoma", "How much PTO?", result=mixed)
    assert [p["document_id"] for p in out["passages"]] == ["inside"]
    # Gemini Enterprise's answer may quote what was dropped: not passed on.
    assert "_summary" not in out
    [line] = [r.getMessage() for r in caplog.records]
    assert line.startswith("corpus anoma: dropped 4 passage(s) not in its store")
    assert ANOMA.data_store_id in line and "kept=1" in line
    assert other in line and "<no document name>" in line
    assert line.count(other) == 1  # each name once
    for text in ("canary text", "uri-only", "Half in"):
        assert text not in caplog.text  # names only, never passage text


def test_a_corpus_with_every_passage_dropped_reads_found_zero(monkeypatch, caplog):
    outside = workspace.WorkspaceResult(
        text="From some other drive.",
        passages=[_passage("Elsewhere.", "x", (_doc("dna", "x"),))],
    )
    with caplog.at_level("WARNING", logger="gub_agent.tools.corpus"):
        out, _ = _run(monkeypatch, "search_anoma", "How much PTO?", result=outside)
    assert out["passages"] == [] and out["found"] == 0 and "_summary" not in out
    assert "dropped 1 passage(s)" in caplog.text and "kept=0" in caplog.text


def test_the_raw_document_name_is_threaded_from_the_reply_to_the_filter(monkeypatch):
    # End to end through the accumulator: the reply's documentMetadata.document
    # reaches the filter, though the wire's Ref keeps only its last segment.
    def ref(document: str | None, title: str) -> dict:
        meta = {"title": title, "uri": f"https://docs.google.com/d/{title}"}
        if document:
            meta["document"] = document
        return {"documentMetadata": meta}

    acc = workspace._Accumulator()
    acc.fold(
        {
            "answer": {
                "replies": [
                    {
                        "groundedContent": {
                            "content": {"text": "abc"},
                            "textGroundingMetadata": {
                                "segments": [
                                    {"text": "from the corpus", "referenceIndices": [0]},
                                    {"text": "from elsewhere", "referenceIndices": [1]},
                                    {"text": "from a uri only", "referenceIndices": [2]},
                                ],
                                "references": [
                                    ref(_doc("anoma", "in1"), "in1"),
                                    ref(_doc("dna", "out1"), "out1"),
                                    ref(None, "nameless"),
                                ],
                            },
                        }
                    }
                ]
            }
        }
    )
    result = acc.result()
    assert [p.documents for p in result.passages] == [
        (_doc("anoma", "in1"),),
        (_doc("dna", "out1"),),
        (None,),
    ]
    assert [p.refs[0].id for p in result.passages] == ["in1", "out1", "nameless"]
    out, _ = _run(monkeypatch, "search_anoma", "How much PTO?", result=result)
    assert [p["document_id"] for p in out["passages"]] == ["in1"]


# ── answers name the corpus (gemini-drives docs/PLAN.md P11) ─────────────────


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("LA PTO policy", "Anoma (HR handbook): LA PTO policy"),
        ("  LA PTO policy ", "Anoma (HR handbook): LA PTO policy"),
        ("", "Anoma (HR handbook)"),  # no title: the corpus alone, never nothing
        ("   ", "Anoma (HR handbook)"),
        (None, "Anoma (HR handbook)"),
    ],
)
def test_a_passage_title_names_its_corpus(title, expected):
    assert corpus.passage_title(ANOMA, title) == expected


def test_a_long_corpus_name_is_capped_in_the_title():
    from dataclasses import replace

    long = replace(ANOMA, name="The Agency's Complete Library of Every Pitch Ever Written")
    title = corpus.passage_title(long, "Cars, 2019")
    prefix, rest = title.split(": ", 1)
    assert len(prefix) <= corpus.MAX_TITLE_PREFIX
    assert prefix == "The Agency's Complete Library of Every…"
    assert rest == "Cars, 2019"
    assert corpus.passage_title(long, "") == prefix


def test_the_prefixed_title_reaches_the_wire_ref(monkeypatch):
    # search() → the evidence index → build_response → AskFact.ref.title.
    out, _ = _run(monkeypatch, "search_anoma", "How much PTO do I get?", office="LA")
    ctx = SimpleNamespace(invocation_id="inv-corpus-title")
    reset_evidence_index(ctx)
    record_evidence(SimpleNamespace(name="search_anoma"), {}, ctx, out)
    log = SourceLog()
    log.called("search_anoma")
    log.answered("search_anoma", out)
    response = build_response(
        _payload("search_anoma:doc_A1_b#0:text"), evidence_index(ctx.invocation_id), log, None
    )
    [fact] = response.facts
    assert fact.ref is not None
    assert (fact.ref.type, fact.ref.id, fact.ref.title, fact.ref.uri) == (
        "document",
        "doc_A1_b",
        "Anoma (HR handbook): LA PTO policy",
        "https://drive/a",
    )


def test_a_found_count_counts_cited_corpus_documents_not_result_scalars():
    from gub_agent.agents.ask import found_counts

    ctx = SimpleNamespace(invocation_id="inv-corpus-count")
    reset_evidence_index(ctx)
    second = {**ROW, "id": "doc_A1_b#1", "text": "Carry-over is capped at 5 days."}
    record_evidence(SimpleNamespace(name="search_anoma"), {}, ctx, {"passages": [ROW, second]})
    record_evidence(
        SimpleNamespace(name="search_dna"),
        {},
        ctx,
        {"passages": [], "found": 0, "message": "DNA has nothing on this."},
    )
    index = evidence_index(ctx.invocation_id)
    base = _valid_dict()
    [template] = base["facts"]
    cited = ["search_anoma:doc_A1_b#0:text", "search_anoma:doc_A1_b#1:text", "search_dna:message"]
    base["facts"] = [{**template, "evidence_id": e, "entity_id": None} for e in cited]
    base["citations"] = cited
    log = SourceLog()
    log.called("search_anoma")
    log.answered("search_anoma", {"passages": [ROW, second]})
    response = build_response(AnswerPayload.model_validate(base), index, log, None)
    # Two passages of one document, and a citation of DNA's "nothing found",
    # which names the corpus, not a document called "message".
    assert [f.ref.model_dump() if f.ref else None for f in response.facts][2] == {
        "type": "corpus",
        "id": "dna",
        "title": "DNA",
        "uri": None,
    }
    assert [f.ref.type for f in response.facts] == ["document", "document", "corpus"]
    assert found_counts(response, index, 0)["workspace"] == 1
    assert found_counts(response, index, 2)["workspace"] == 3


class _CorpusRoot(BaseAgent):
    """A corpus-only turn: the executor searches a corpus, then the format
    gate's payload cites the passage."""

    async def _run_async_impl(self, ctx):
        reset_evidence_index(ctx)
        call = genai_types.FunctionCall(name="search_anoma", args={"question": "PTO?"})
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            content=genai_types.Content(role="model", parts=[genai_types.Part(function_call=call)]),
        )
        out = {"_summary": "15 days.", "passages": [ROW]}
        record_evidence(SimpleNamespace(name="search_anoma"), {}, ctx, out)
        answer = genai_types.FunctionResponse(name="search_anoma", response=out)
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            content=genai_types.Content(
                role="user", parts=[genai_types.Part(function_response=answer)]
            ),
        )
        yield Event(
            invocation_id=ctx.invocation_id,
            author=self.name,
            actions=EventActions(
                state_delta={
                    ANSWER_STATE_KEY: _payload("search_anoma:doc_A1_b#0:text").model_dump(
                        exclude_none=True
                    )
                }
            ),
        )


async def test_a_corpus_turn_says_what_it_found_in_workspace(monkeypatch):
    from gub_agent import config

    monkeypatch.setattr(config, "WORKSPACE_ENGINE", "")  # no Workspace call: ws.items == 0
    runner = InMemoryRunner(agent=AskTurn(name="ask", sub_agents=[_CorpusRoot(name="r")]))
    session = await runner.session_service.create_session(app_name=runner.app_name, user_id="u")
    message = genai_types.Content(role="user", parts=[genai_types.Part(text="/hr PTO?")])
    streamed = [
        e async for e in runner.run_async(user_id="u", session_id=session.id, new_message=message)
    ]
    progress = [
        e.custom_metadata[PROGRESS_KEY]
        for e in streamed
        if PROGRESS_KEY in (e.custom_metadata or {})
    ]
    answer = AskResponse.model_validate(streamed[-1].custom_metadata[ASK_ANSWER_KEY])
    assert answer.sources["workspace"].status == "ok"
    assert [(f.source, f.ref.id) for f in answer.facts if f.ref] == [("workspace", "doc_A1_b")]
    assert progress[-1] == {
        "step": "source",
        "text": "Found 1 item in Workspace",
        "source": "workspace",
        "status": "ok",
    }


@pytest.mark.parametrize(
    "row, document",
    [("doc_A1_b#0", "doc_A1_b"), ("message", None), ("found", None), ("#3", None), ("", None)],
)
def test_only_a_passage_row_names_a_document(row, document):
    assert corpus.document_of(row) == document
