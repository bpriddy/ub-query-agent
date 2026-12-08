"""
handbook.py — the HR handbook as a source for `/ask` (UB #277).

Tools:
  search_hr_handbook  — passages from the agency's HR handbook that answer a
                        question, each with its document, the office it is
                        for, and a link

The handbook stays in Drive. UB's `POST /relay/handbook/search` searches and
reads it as the person, with their UB token and their Google access token
(`X-Workspace-Token`, UB D8), and stores nothing. The Google token is the one
the query agent service mints for the turn into `temp:workspace_token`
(agents/workspace.py reads the same key); without it there is nothing to
read as, and the tool says the person needs to connect.

Offered only on the `/ask` engine with `config.KNOWLEDGE_SOURCE` on.

Each passage is one evidence row. Its `id` is the Drive file id and the
passage's position (`<file id>#<n>`), with no colon, because evidence ids are
`<tool>:<row id>:<field>`; `agents/ask.py` turns the cited row back into the
document a `knowledge` fact names in its `ref`. UB's error codes come back as
they are, except the Google-connection ones, which become
WORKSPACE_NOT_CONNECTED so the caller shows the connect link; the turn then
reports the handbook as a failed source rather than fail the answer.
"""

from __future__ import annotations

import re
from typing import Any

from ._client import _state_of_tool_context, gub_post

SEARCH = "/relay/handbook/search"

#: The engine state key holding the person's Google access token for the turn.
TOKEN_STATE_KEY = "temp:workspace_token"
WORKSPACE_TOKEN_HEADER = "X-Workspace-Token"

#: Files read per search. UB allows up to 5; three keep a turn's evidence (and
#: its latency: each file is a Drive read) small.
LIMIT = 3

#: Extra phrasings sent with the query. UB allows 3.
MAX_ALTERNATIVES = 3

#: A passage's text as the model sees it. UB cuts passages at ~900 characters;
#: this bounds an unusually long one so it can't crowd the rest of the evidence.
MAX_TEXT = 1500

#: The office label of the documents that apply to everyone, ranked first with
#: the person's own. Matches the handbook config's label for the shared folder.
ALL_OFFICES = "Global"

#: UB codes that mean "connect (or reconnect) Google".
NOT_CONNECTED_CODES = {
    "WORKSPACE_TOKEN_REQUIRED",
    "WORKSPACE_TOKEN_INVALID",
    "WORKSPACE_SCOPE_MISSING",
}

_NOT_CONNECTED = {
    "error": True,
    "status": 401,
    "code": "WORKSPACE_NOT_CONNECTED",
    "message": "Connect Google (with Drive access) to read the HR handbook.",
}

_DRIVE_ID = re.compile(r"[A-Za-z0-9_-]{10,}")


def row_id(file_id: str, n: int) -> str:
    """A passage's evidence row id: its file's id and its position."""
    return f"{file_id}#{n}"


def document_of(row: str) -> str | None:
    """The Drive file id a passage row id came from (`row_id` reversed)."""
    head = row.split("#", 1)[0]
    return head if _DRIVE_ID.fullmatch(head) else None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _rows(result: Any) -> list[dict[str, Any]]:
    """One row per passage of a file UB read."""
    if not isinstance(result, dict):
        return []
    file_id = result.get("fileId")
    passages = result.get("passages")
    if not isinstance(file_id, str) or not _DRIVE_ID.fullmatch(file_id):
        return []
    if not isinstance(passages, list):
        return []
    common: dict[str, Any] = {
        "document_id": file_id,
        "title": _str(result.get("title")) or "",
        "office": _str(result.get("office")) or "",
    }
    for key, src in (("link", "link"), ("modified", "modifiedTime")):
        if _str(result.get(src)):
            common[key] = result[src]
    rows = []
    for n, text in enumerate(passages):
        if not isinstance(text, str) or not text:
            continue
        rows.append(
            {
                "id": row_id(file_id, n),
                **common,
                "text": text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…",
            }
        )
    return rows


def _unreadable(skip: Any) -> dict[str, str] | None:
    if not isinstance(skip, dict) or not _str(skip.get("title")):
        return None
    return {
        "title": skip["title"],
        "office": _str(skip.get("office")) or "",
        "reason": _str(skip.get("reason")) or "read_failed",
    }


def _token(tool_context: Any) -> str | None:
    state = _state_of_tool_context(tool_context)
    try:
        token = state.get(TOKEN_STATE_KEY) if state is not None else None
    except AttributeError:
        return None
    return token if isinstance(token, str) and token else None


async def search_hr_handbook(
    query: str,
    office: str | None = None,
    alternatives: list[str] | None = None,
    tool_context: Any = None,
    purpose: str = "",
) -> dict:
    """Search the agency's HR handbook for passages that answer a question.

    The handbook holds the agency's employee policies and guides: benefits and
    open enrollment, time off, sick and parental leave, holidays, sabbaticals,
    perks, expenses, remote work, the code of conduct, onboarding, and how-tos
    for HR systems. Policies differ by office; each passage says which office
    it is for ("Global" applies to every office). Use it for how things work
    for employees, not for UB's records (accounts, campaigns, people), which
    the other tools read.

    The search matches words, not meaning: use the words a policy would use.

    Args:
        query: What to look for, in a few plain words: the policy or benefit
            ("holiday allowance", "parental leave"). One subject per call.
        office: The person's office as UB's staff record names it, when known;
            that office's documents and the Global ones come first.
        alternatives: Up to 3 other wordings of the same subject
            ("annual leave", "PTO"), so a document using other words matches.
        purpose: A few words on what this call is looking for, starting "for" or "to"
            (e.g. "for recent launches"). Shown to the person as progress: say what you
            are looking for, never what you expect to find.

    Returns:
        {"passages": [{"id", "document_id", "title", "office", "text", "link",
        "modified"}], "unreadable": [{"title", "office", "reason"}]}, best
        file first. Each passage is evidence: cite its row, name the document
        by its title and say which office it is for. `unreadable` lists
        matching documents UB could not read (the person's access, or a
        file whose text does not extract). Empty lists mean nothing in the
        handbook matched. On failure, an error dict with a `code`.
    """
    query = (query or "").strip()
    if len(query) < 2:
        return {"error": True, "status": 400, "message": "Say what to look for."}
    token = _token(tool_context)
    if token is None:
        return dict(_NOT_CONNECTED)

    wordings = [a.strip()[:300] for a in (alternatives or []) if isinstance(a, str)]
    body: dict[str, Any] = {
        "query": query[:300],
        "queries": [w for w in dict.fromkeys(wordings) if len(w) >= 2][:MAX_ALTERNATIVES],
        "limit": LIMIT,
    }
    if office and office.strip():
        body["offices"] = [office.strip()[:100], ALL_OFFICES]

    response = await gub_post(
        SEARCH, body, tool_context, extra_headers={WORKSPACE_TOKEN_HEADER: token}
    )
    if not isinstance(response, dict):
        return {"error": True, "status": 0, "message": "The handbook could not be read."}
    if response.get("error"):
        if response.get("code") in NOT_CONNECTED_CODES:
            return dict(_NOT_CONNECTED)
        return response
    passages = [row for r in response.get("results") or [] for row in _rows(r)]
    unreadable = [u for u in map(_unreadable, response.get("skipped") or []) if u is not None]
    return {"passages": passages, "unreadable": unreadable}


HANDBOOK_TOOLS = [search_hr_handbook]
