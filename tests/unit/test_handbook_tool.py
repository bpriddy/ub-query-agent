"""
search_hr_handbook (tools/handbook.py): the HR handbook UB relays from Drive,
through UB's /relay/handbook/search, as the person.

Pinned here: the call UB gets (path, body, the person's Google token as
X-Workspace-Token), no call without that token, the passage rows the model and
the evidence index see (a colon-free row id that maps back to the Drive file,
the office named), unreadable files listed, malformed results dropped, long
text bounded, Google-connection errors turned into WORKSPACE_NOT_CONNECTED and
every other UB error passed through unchanged.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from gub_agent.tools import handbook

FILE = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"


def _ctx(token: str | None = "g-token"):
    state = {} if token is None else {"temp:workspace_token": token}
    return SimpleNamespace(state=state)


def _run(monkeypatch, response, query="bereavement leave", ctx=None, **kwargs):
    calls = []

    async def fake_post(path, body, tool_context=None, extra_headers=None):
        calls.append((path, body, extra_headers))
        return response

    monkeypatch.setattr(handbook, "gub_post", fake_post)
    out = asyncio.run(
        handbook.search_hr_handbook(query, tool_context=ctx if ctx else _ctx(), **kwargs)
    )
    return out, calls


def _result(**over):
    return {
        "fileId": FILE,
        "title": "Leave policy",
        "office": "New York",
        "link": "https://drive.google.com/file/d/x/view",
        "modifiedTime": "2026-10-01T00:00:00.000Z",
        "mimeType": "application/pdf",
        "passages": ["Employees get ten days of bereavement leave.", "Tell your manager."],
        **over,
    }


def test_it_asks_ubs_relay_as_the_person_and_returns_passage_rows(monkeypatch):
    out, calls = _run(monkeypatch, {"results": [_result()], "skipped": [], "searched": 4})
    assert calls == [
        (
            "/relay/handbook/search",
            {"query": "bereavement leave", "queries": [], "limit": 3},
            {"X-Workspace-Token": "g-token"},
        )
    ]
    common = {
        "document_id": FILE,
        "title": "Leave policy",
        "office": "New York",
        "link": "https://drive.google.com/file/d/x/view",
        "modified": "2026-10-01T00:00:00.000Z",
    }
    assert out == {
        "passages": [
            {"id": f"{FILE}#0", **common, "text": "Employees get ten days of bereavement leave."},
            {"id": f"{FILE}#1", **common, "text": "Tell your manager."},
        ],
        "unreadable": [],
    }


def test_office_and_alternatives_go_to_ub(monkeypatch):
    _, calls = _run(
        monkeypatch,
        {"results": []},
        query="holiday allowance",
        office="London",
        alternatives=["annual leave", " PTO ", "annual leave", "x", "vacation", "time off"],
    )
    assert calls[0][1] == {
        "query": "holiday allowance",
        "queries": ["annual leave", "PTO", "vacation"],
        "limit": 3,
        "offices": ["London", "Global"],
    }


def test_without_a_google_token_it_asks_to_connect_and_calls_nothing(monkeypatch):
    out, calls = _run(monkeypatch, {"results": []}, ctx=_ctx(None))
    assert calls == []
    assert out["error"] is True and out["code"] == "WORKSPACE_NOT_CONNECTED"


def test_google_connection_errors_become_not_connected(monkeypatch):
    for code in ("WORKSPACE_TOKEN_REQUIRED", "WORKSPACE_TOKEN_INVALID", "WORKSPACE_SCOPE_MISSING"):
        out, _ = _run(monkeypatch, {"error": True, "status": 403, "code": code, "message": "m"})
        assert out["code"] == "WORKSPACE_NOT_CONNECTED"


def test_other_ub_errors_come_back_as_they_are(monkeypatch):
    error = {"error": True, "status": 503, "code": "HANDBOOK_NOT_CONFIGURED", "message": "off"}
    out, _ = _run(monkeypatch, error)
    assert out is error


def test_unreadable_files_are_listed_by_title_office_and_reason(monkeypatch):
    skipped = [
        {
            "fileId": FILE,
            "title": "NY holidays",
            "office": "New York",
            "reason": "download_restricted",
        },
        {"fileId": FILE, "reason": "empty"},
    ]
    out, _ = _run(monkeypatch, {"results": [], "skipped": skipped})
    assert out["unreadable"] == [
        {"title": "NY holidays", "office": "New York", "reason": "download_restricted"}
    ]


def test_a_row_id_maps_back_to_its_file():
    row = handbook.row_id(FILE, 2)
    assert ":" not in row
    assert handbook.document_of(row) == FILE
    assert handbook.document_of("short#1") is None
    assert handbook.document_of("has:colon-in-it#1") is None


def test_malformed_results_are_dropped_and_long_text_is_bounded(monkeypatch):
    out, _ = _run(
        monkeypatch,
        {
            "results": [
                _result(fileId="bad id!"),
                _result(passages="not a list"),
                "not a result",
                _result(passages=["", 7, "x" * 5000]),
            ]
        },
    )
    [p] = out["passages"]
    assert p["id"] == f"{FILE}#2"
    assert len(p["text"]) == handbook.MAX_TEXT


def test_an_empty_query_is_refused_without_a_call(monkeypatch):
    out, calls = _run(monkeypatch, {"results": []}, query="   ")
    assert out["error"] is True and calls == []
