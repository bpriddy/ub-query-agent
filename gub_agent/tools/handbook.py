"""
handbook.py — the HR handbook as a source for `/ask` (UB D49, UB #277).

Tools:
  search_hr_handbook  — passages from the agency's HR handbook that answer a
                        question, each with its document, the office it is
                        for, where in the document it is, and a link

UB indexes the handbook itself and serves `POST /knowledge/search` to holders
of its "Knowledge reader" grant. The tool calls it as the person, with their
UB token, like every UB read (D2).

Offered only on the `/ask` engine with `config.KNOWLEDGE_SOURCE` on.

Each passage is one evidence row. Its `id` is the document's UB id and the
passage's position (`<document uuid>#<n>`), with no colon, because evidence
ids are `<tool>:<row id>:<field>`; `agents/ask.py` turns the cited row back
into the document a `knowledge` fact names in its `ref`. UB's error codes come
back as they are (`KNOWLEDGE_NO_GRANT`, `EMBEDDINGS_NOT_CONFIGURED`, …), so the
turn reports the handbook as a failed source rather than fail the answer.
"""

from __future__ import annotations

import re
from typing import Any

from ._client import gub_post

SEARCH = "/knowledge/search"

#: Passages asked for per search. UB allows up to 20; eight keeps a turn's
#: evidence (and the formatter's brief) small.
LIMIT = 8

#: A passage's text as the model sees it. Passages are already short; this
#: bounds an unusually long one so it can't crowd the rest of the evidence.
MAX_TEXT = 1500

#: What the model is told about a passage with no office.
ALL_OFFICES = "all offices"

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def row_id(document_id: str, ord_: int) -> str:
    """A passage's evidence row id: its document's id and its position."""
    return f"{document_id}#{ord_}"


def document_of(row: str) -> str | None:
    """The document id a passage row id came from (`row_id` reversed)."""
    head = row.split("#", 1)[0]
    return head if _UUID.fullmatch(head) else None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _passage(p: Any) -> dict[str, Any] | None:
    if not isinstance(p, dict):
        return None
    document_id, ord_, text = p.get("documentId"), p.get("ord"), p.get("text")
    if (
        not isinstance(document_id, str)
        or not _UUID.fullmatch(document_id)
        or not isinstance(ord_, int)
        or not isinstance(text, str)
    ):
        return None
    office = p.get("office")
    out: dict[str, Any] = {
        "id": row_id(document_id, ord_),
        "document_id": document_id,
        "title": _str(p.get("title")) or "",
        "office": (_str(office.get("name")) if isinstance(office, dict) else None) or ALL_OFFICES,
        "folder": _str(p.get("folderPath")) or "",
        "where": _str(p.get("locator")) or "",
        "text": text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…",
    }
    for key, src in (("link", "link"), ("modified", "modified")):
        if _str(p.get(src)):
            out[key] = p[src]
    return out


async def search_hr_handbook(query: str, tool_context: Any = None) -> dict:
    """Search the agency's HR handbook for passages that answer a question.

    The handbook holds the agency's employee policies and guides: benefits and
    open enrollment, time off, sick and parental leave, holidays, sabbaticals,
    perks, expenses, remote work, the code of conduct, onboarding, and how-tos
    for HR systems. Policies differ by office; each passage says which office
    it is for, or "all offices". Use it for how things work for employees, not
    for UB's records (accounts, campaigns, people), which the other tools read.

    Args:
        query: What to look for, in plain words: the policy or benefit and,
            when it matters, the office. One subject per call.

    Returns:
        {"passages": [{"id", "document_id", "title", "office", "folder",
        "where", "text", "link", "modified"}]}, best first. Each passage is
        evidence: cite its row, name the document by its title and say which
        office it is for. An empty list means nothing in the handbook matched.
        On failure, an error dict with UB's `code`.
    """
    query = (query or "").strip()
    if not query:
        return {"error": True, "status": 400, "message": "Say what to look for."}
    response = await gub_post(SEARCH, {"query": query[:2000], "limit": LIMIT}, tool_context)
    if not isinstance(response, dict) or response.get("error"):
        return response
    passages = [p for p in map(_passage, response.get("passages") or []) if p is not None]
    return {"passages": passages}


HANDBOOK_TOOLS = [search_hr_handbook]
