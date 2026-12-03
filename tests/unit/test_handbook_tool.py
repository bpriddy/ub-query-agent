"""
search_hr_handbook (tools/handbook.py): the HR handbook UB indexes, through
UB's /knowledge/search, as the person.

Pinned here: the call UB gets (path, body, bounded limit), the passage rows the
model and the evidence index see (a colon-free row id that maps back to the
document, the office named or "all offices"), malformed passages dropped,
long text bounded, and UB's error dict passed through unchanged so the turn
can report a failed source.
"""

from __future__ import annotations

import asyncio

from gub_agent.tools import handbook

DOC = "0190f5c2-0000-7000-8000-000000000001"


def _run(monkeypatch, response, query="bereavement leave"):
    calls = []

    async def fake_post(path, body, tool_context=None):
        calls.append((path, body))
        return response

    monkeypatch.setattr(handbook, "gub_post", fake_post)
    return asyncio.run(handbook.search_hr_handbook(query)), calls


def _passage(**over):
    return {
        "documentId": DOC,
        "ord": 3,
        "title": "Leave policy",
        "source": "hr_handbook",
        "office": {"id": "0190f5c2-0000-7000-8000-0000000000aa", "name": "New York"},
        "folderPath": "NYC",
        "locator": "p. 2",
        "link": "https://drive.google.com/file/d/f1/view",
        "modified": "2026-10-01T00:00:00.000Z",
        "text": "Employees get ten days of bereavement leave.",
        "score": 0.81,
        **over,
    }


def test_it_asks_ubs_search_and_returns_passage_rows(monkeypatch):
    out, calls = _run(monkeypatch, {"passages": [_passage()]})
    assert calls == [("/knowledge/search", {"query": "bereavement leave", "limit": 8})]
    assert out == {
        "passages": [
            {
                "id": f"{DOC}#3",
                "document_id": DOC,
                "title": "Leave policy",
                "office": "New York",
                "folder": "NYC",
                "where": "p. 2",
                "text": "Employees get ten days of bereavement leave.",
                "link": "https://drive.google.com/file/d/f1/view",
                "modified": "2026-10-01T00:00:00.000Z",
            }
        ]
    }


def test_a_passage_with_no_office_is_for_all_offices(monkeypatch):
    out, _ = _run(monkeypatch, {"passages": [_passage(office=None)]})
    assert out["passages"][0]["office"] == "all offices"


def test_a_row_id_maps_back_to_its_document():
    row = handbook.row_id(DOC, 0)
    assert ":" not in row
    assert handbook.document_of(row) == DOC
    assert handbook.document_of("not-a-uuid#1") is None


def test_malformed_passages_are_dropped_and_long_text_is_bounded(monkeypatch):
    out, _ = _run(
        monkeypatch,
        {
            "passages": [
                _passage(ord="3"),
                _passage(documentId="lib:1"),
                {"ord": 1, "text": "no document"},
                "not a passage",
                _passage(ord=0, text="x" * 5000),
            ]
        },
    )
    [p] = out["passages"]
    assert p["id"] == f"{DOC}#0"
    assert len(p["text"]) == handbook.MAX_TEXT


def test_ubs_error_comes_back_as_it_is(monkeypatch):
    error = {"error": True, "status": 403, "code": "KNOWLEDGE_NO_GRANT", "message": "No grant"}
    out, _ = _run(monkeypatch, error)
    assert out is error


def test_an_empty_query_is_refused_without_a_call(monkeypatch):
    out, calls = _run(monkeypatch, {"passages": []}, query="   ")
    assert out["error"] is True and calls == []
