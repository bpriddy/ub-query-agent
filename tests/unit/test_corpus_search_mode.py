"""
The corpora in search mode (config.CORPUS_MODE == "search", tools/corpus.py):
the app's ranked search instead of streamAssist.

Pinned here: the search call's url and how a response becomes hits (plain
snippets, no hit without a resource name); each wording is searched with the
office and without, the question first; the merge keeps each document once at
its best rank and puts title matches first; only the corpus's own documents
are kept, each drop logged; no `_summary`; a failure of every call is an error
dict, a failure of some is not; and the tool and the executor's guidance offer
`alternatives` in this mode only.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from types import SimpleNamespace

from gub_agent import config
from gub_agent.agents import workspace
from gub_agent.tools import corpus

ANOMA = corpus.BY_ID["anoma"]
DNA = corpus.BY_ID["dna"]


def _name(c: corpus.Corpus, doc: str) -> str:
    return f"{c.data_store}/branches/0/documents/{doc}"


def _hit(doc: str, title: str, c: corpus.Corpus = ANOMA, snippet: str = "") -> workspace.SearchHit:
    return workspace.SearchHit(
        document=_name(c, doc),
        title=title,
        link=f"https://drive.google.com/open?id={doc}",
        snippet=snippet or f"About {title}.",
    )


def _ctx(token: str | None = "g-token"):
    return SimpleNamespace(state={} if token is None else {workspace.TOKEN_STATE_KEY: token})


# ── the call and its response ────────────────────────────────────────────────


def test_search_goes_to_the_engines_default_search_on_its_host():
    assert workspace.search_url(ANOMA.engine) == (
        f"https://discoveryengine.googleapis.com/v1alpha/{ANOMA.engine}"
        "/servingConfigs/default_search:search"
    )
    eu = "projects/1/locations/eu/collections/c/engines/e"
    assert workspace.search_url(eu).startswith("https://eu-discoveryengine.googleapis.com/")


def test_a_response_becomes_hits_in_order_with_plain_snippets():
    data = {
        "results": [
            {
                "document": {
                    "name": _name(ANOMA, "1rex"),
                    "derivedStructData": {
                        "title": "sabbatical-policy-NYC-2026.pdf",
                        "link": "https://drive.google.com/open?id=1rex",
                        "snippets": [
                            {
                                "snippet": "<b>After</b> five years, you&#39;re eligible&nbsp;...",
                                "snippet_status": "SUCCESS",
                            }
                        ],
                    },
                }
            },
            {"document": {"derivedStructData": {"title": "no name"}}},
            {
                "document": {
                    "name": _name(ANOMA, "2"),
                    "derivedStructData": {
                        "title": "perks",
                        "snippets": [
                            {"snippet": "No snippet", "snippet_status": "NO_SNIPPET_AVAILABLE"}
                        ],
                    },
                }
            },
        ]
    }
    hits = workspace.parse_search(data)
    assert [h.title for h in hits] == ["sabbatical-policy-NYC-2026.pdf", "perks"]
    assert hits[0].snippet == "After five years, you're eligible ..."
    assert hits[1].snippet == "" and hits[1].link == ""
    assert workspace.parse_search({}) == [] and workspace.parse_search(None) == []


# ── wordings, titles, merge ──────────────────────────────────────────────────


def test_each_wording_is_searched_with_the_office_and_without_the_question_first():
    alternatives = ["annual leave", "PTO policy", " ", "vacation", "x", "holiday", "sick days"]
    assert corpus.queries_for("PTO policy", alternatives, "NYC") == [
        "PTO policy NYC",
        "PTO policy",
        "annual leave NYC",
        "annual leave",
        "vacation NYC",
        "vacation",
        "holiday NYC",
        "holiday",
    ]
    assert corpus.queries_for("PTO policy", None, None) == ["PTO policy"]


def test_a_title_scores_the_subject_words_it_holds_and_the_office():
    office = corpus.office_words("Toronto")
    assert office == ("toronto", "tor")
    words = corpus.keywords("What are our paid holidays?")
    assert words == ["paid", "holidays"]
    assert corpus.title_score("holiday-calendar-TOR-2026", words, office) == 2
    assert corpus.title_score("offer-template-NYC", words, office) == 0


def test_the_merge_keeps_each_document_once_and_puts_title_matches_first():
    words = ["holidays"]
    first = [_hit("tmpl", "offer-template-LA"), _hit("cal", "holiday-calendar-LA-2026")]
    second = [_hit("cal", "holiday-calendar-LA-2026"), _hit("perks", "perks-LA")]
    merged = corpus.merge([first, second], words, corpus.office_words("LA"))
    assert [h.title for h in merged] == [
        "holiday-calendar-LA-2026",
        "offer-template-LA",
        "perks-LA",
    ]


# ── the tool in search mode ──────────────────────────────────────────────────


def _run(monkeypatch, c, question, *, office=None, alternatives=None, answers=None, ctx=None):
    calls: list[dict] = []
    answers = answers if answers is not None else {}

    async def fake_search(**kw):
        calls.append(kw)
        out = answers.get(kw["query"], [])
        if isinstance(out, BaseException):
            raise out
        return out

    monkeypatch.setattr(config, "CORPUS_MODE", "search")
    monkeypatch.setattr(workspace, "search", fake_search)

    async def stream_assist(**kw):  # pragma: no cover - must not be called
        raise AssertionError("search mode must not call streamAssist")

    monkeypatch.setattr(workspace, "stream_assist", stream_assist)
    out = asyncio.run(corpus.search(c, question, office, ctx or _ctx(), alternatives))
    return out, calls


def test_search_mode_searches_every_wording_and_keeps_only_its_own_documents(monkeypatch, caplog):
    answers = {
        "holidays LA": [_hit("tmpl", "offer-template-LA"), _hit("cal", "holiday-calendar-LA-2026")],
        "holidays": [_hit("x", "holiday-calendar-LA-2026", c=DNA)],
        "paid days off LA": [_hit("perks", "perks-LA")],
    }
    with caplog.at_level(logging.WARNING):
        out, calls = _run(
            monkeypatch,
            ANOMA,
            "holidays",
            office="LA",
            alternatives=["paid days off"],
            answers=answers,
        )
    assert [c["query"] for c in calls] == [
        "holidays LA",
        "holidays",
        "paid days off LA",
        "paid days off",
    ]
    assert {c["engine"] for c in calls} == {ANOMA.engine}
    assert {c["token"] for c in calls} == {"g-token"}
    assert "_summary" not in out
    assert [p["title"] for p in out["passages"]] == [
        "Anoma (HR handbook): holiday-calendar-LA-2026",
        "Anoma (HR handbook): offer-template-LA",
        "Anoma (HR handbook): perks-LA",
    ]
    first = out["passages"][0]
    assert first["id"] == "cal#0" and first["document_id"] == "cal"
    assert first["link"] == "https://drive.google.com/open?id=cal"
    assert first["text"] == "About holiday-calendar-LA-2026."
    assert "dropped 1 passage" in caplog.text and _name(DNA, "x") in caplog.text


def test_a_corpus_without_an_office_never_gets_one(monkeypatch):
    _, calls = _run(monkeypatch, DNA, "failure", office="NYC")
    assert [c["query"] for c in calls] == ["failure"]


def test_nothing_found_is_said_plainly(monkeypatch):
    out, _ = _run(monkeypatch, ANOMA, "holidays")
    assert out["found"] == 0 and out["passages"] == []


def test_a_failure_of_every_call_is_an_error_and_of_some_is_not(monkeypatch):
    refused = workspace.StreamAssistError(403, "PERMISSION_DENIED", "no")
    out, _ = _run(monkeypatch, ANOMA, "holidays", answers={"holidays": refused})
    assert out["error"] is True and out["status"] == 403
    out, _ = _run(
        monkeypatch,
        ANOMA,
        "holidays",
        alternatives=["leave"],
        answers={"holidays": refused, "leave": [_hit("cal", "holiday-calendar")]},
    )
    assert [p["document_id"] for p in out["passages"]] == ["cal"]


def test_no_token_no_call_in_search_mode_too(monkeypatch):
    out, calls = _run(monkeypatch, ANOMA, "holidays", ctx=_ctx(None))
    assert calls == [] and out["code"] == "WORKSPACE_NOT_CONNECTED"


def test_the_tool_takes_alternatives_in_search_mode_only():
    search_tool = corpus._make_tool(ANOMA, "search")
    assert list(inspect.signature(search_tool).parameters) == [
        "question",
        "office",
        "alternatives",
        "tool_context",
    ]
    assert list(inspect.signature(corpus._make_tool(DNA, "search")).parameters) == [
        "question",
        "alternatives",
        "tool_context",
    ]
    assert "matches words, not meaning" in search_tool.__doc__
    assert list(inspect.signature(corpus._make_tool(ANOMA)).parameters) == [
        "question",
        "office",
        "tool_context",
    ]


def test_the_guidance_follows_the_mode(monkeypatch):
    monkeypatch.setattr(config, "CORPUS_MODE", "search")
    guidance = corpus.executor_guidance()
    assert "`alternatives`" in guidance and "_summary" not in guidance
    monkeypatch.setattr(config, "CORPUS_MODE", "assist")
    guidance = corpus.executor_guidance()
    assert "`_summary`" in guidance and "`alternatives`" not in guidance
