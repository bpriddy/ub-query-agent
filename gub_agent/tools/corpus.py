"""
corpus.py — the corpora as /ask sources: one Gemini Enterprise app each,
searched as the person (bpriddy/gemini-drives).

A corpus is a curated set of documents on shared drives (the HR handbook, DNA's
learning sessions, Central Intelligence's work library). Each has its own
Gemini Enterprise app holding one Drive data store filtered to its drives, so
Gemini Enterprise's agentic search does the finding and Drive's sharing decides
what the person can read. This module turns the registry (corpus_registry.py)
into:

  * one tool per corpus, `search_<id>`, calling `agents/workspace.stream_assist`
    on that corpus's engine and store with the turn's Google token
    (`temp:workspace_token`, the connection's discoveryengine scope);
  * the executor's guidance and the router's note, generated from the
    registry, so no corpus is named in code;
  * targeting: a turn can name one corpus, and then only that corpus's tool is
    offered (agents/tool_gate.py:corpus_gate). Two ways to name one:
      - a slash command, matched STRICTLY here: the message starts with
        `/<alias>` (`/hr what is the PTO policy`);
      - plain words ("ask HR what…", "what does DNA say about…"), which are
        the router's job, never string matching: it sets
        RouterDecision.corpus, and `target_of` keeps it only if it names a
        known corpus. A slash command wins over the router.

Each passage Gemini Enterprise grounded its answer in is one evidence row,
`<document id>#<n>`, like the handbook's (tools/handbook.py), so a cited fact
maps back to its document. Only passages read from the corpus's own data store
are kept (`in_corpus`). Facts report as the `workspace` source: it IS
Gemini Enterprise over Workspace, and UB reads an unknown source as `ub`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .. import config
from ..agents import workspace
from ..corpus_registry import REGISTRY_JSON

logger = logging.getLogger(__name__)

#: A question as sent to Gemini Enterprise.
MAX_QUESTION = 2000
#: Gemini Enterprise's own answer, as the model sees it.
MAX_ANSWER = 4000
#: One passage, as the model sees it.
MAX_TEXT = 1500
#: Passages per call.
MAX_PASSAGES = 12
#: The longest corpus name put in front of a passage's title, "…" included.
#: The prefixed title becomes the document's stored title in UB and Ava, and
#: UB's `plain()` cuts a title at 120 characters: a long name leaves the
#: document's own title room.
MAX_TITLE_PREFIX = 40

_SLASH = re.compile(r"^\s*/([A-Za-z][A-Za-z0-9-]*)(?:\s+(.*))?\s*$", re.DOTALL)
_UNSAFE_ID = re.compile(r"[^A-Za-z0-9_-]")


@dataclass(frozen=True)
class Corpus:
    id: str
    name: str
    description: str
    instructions: str
    aliases: tuple[str, ...]
    context: tuple[str, ...]
    engine: str
    data_store: str

    @property
    def tool_name(self) -> str:
        return "search_" + self.id.replace("-", "_")

    @property
    def data_store_id(self) -> str:
        return self.data_store.rsplit("/", 1)[-1]


def parse_registry(raw: str) -> list[Corpus]:
    """The registry's corpora. Raises ValueError on anything malformed."""
    doc = json.loads(raw)
    if doc.get("version") != 1:
        raise ValueError(f"corpus registry version {doc.get('version')!r} is not 1")
    corpora: list[Corpus] = []
    seen: dict[str, str] = {}
    for entry in doc.get("corpora") or []:
        corpus = Corpus(
            id=entry["id"],
            name=entry["name"],
            description=entry["description"],
            instructions=entry["instructions"],
            aliases=tuple(a.lower() for a in entry.get("aliases") or [entry["id"]]),
            context=tuple(entry.get("context") or []),
            engine=entry["engine"],
            data_store=entry["data_store"],
        )
        # stream_assist names the store under the engine's collection.
        collection = corpus.engine.split("/engines/", 1)[0]
        if corpus.data_store != f"{collection}/dataStores/{corpus.data_store_id}":
            raise ValueError(f"corpus {corpus.id}: data store is not in its engine's collection")
        for alias in corpus.aliases:
            if seen.setdefault(alias, corpus.id) != corpus.id:
                raise ValueError(f"alias {alias!r} names both {seen[alias]} and {corpus.id}")
        corpora.append(corpus)
    return corpora


def _load() -> list[Corpus]:
    try:
        return parse_registry(REGISTRY_JSON)
    except (ValueError, KeyError, TypeError) as err:
        # A bad registry costs the corpora, never the engine.
        logger.error("corpus registry unreadable, no corpora offered: %s", err)
        return []


CORPORA: list[Corpus] = _load()
BY_ID: dict[str, Corpus] = {c.id: c for c in CORPORA}
BY_TOOL: dict[str, Corpus] = {c.tool_name: c for c in CORPORA}
BY_ALIAS: dict[str, Corpus] = {a: c for c in CORPORA for a in c.aliases}
TOOL_NAMES: frozenset[str] = frozenset(BY_TOOL)


def enabled() -> bool:
    """Corpora are offered on the /ask engine with CORPUS_SOURCE on. Read off
    the config module at call time, so tests can flip it."""
    return bool(config.ASK_CONTRACT and config.CORPUS_SOURCE and CORPORA)


# ── targeting ────────────────────────────────────────────────────────────────


def slash_command(text: str) -> tuple[Corpus, str] | None:
    """`/<alias> rest` at the very start of the message: that corpus and the
    rest of the message. Anything else is not a command (None): an unknown
    alias, a slash later in the text, or no slash at all."""
    match = _SLASH.match(text or "")
    if not match:
        return None
    corpus = BY_ALIAS.get(match.group(1).lower())
    if corpus is None:
        return None
    return corpus, (match.group(2) or "").strip()


def target_of(router_value: str | None, text: str) -> str | None:
    """The corpus this turn names, as an id, or None. A slash command wins;
    otherwise the router's value, kept only if it names a known corpus."""
    command = slash_command(text)
    if command is not None:
        return command[0].id
    if isinstance(router_value, str) and router_value in BY_ID:
        return router_value
    return None


# ── the tools ────────────────────────────────────────────────────────────────

_NOT_CONNECTED = {
    "error": True,
    "status": 401,
    "code": "WORKSPACE_NOT_CONNECTED",
    "message": "Connect Gemini Enterprise to search this corpus.",
}


# ── scope: only this corpus's own documents ──────────────────────────────────
#
# With the Drive connectors in ACTIONS mode, Gemini Enterprise's Drive tools
# (`search_files`, `list_recent_files`) are not bound to the corpus's store, so
# a passage can come from any file the person can open (gemini-drives
# docs/PLAN.md P1.3). A passage is kept only when every document it was read
# from sits in this corpus's own data store.

#: The data store segment of a document's resource name. Only the store id is
#: compared, not the project or collection before it, which a reply may spell
#: differently (a project number or id, another collection).
_STORE_SEGMENT = re.compile(r"(?:^|/)dataStores/([^/]+)/")
#: Names listed in one drop's log line; the count covers the rest.
_MAX_LOGGED_NAMES = 10


def in_corpus(corpus: Corpus, document_name: str | None) -> bool:
    """Whether a document, by its raw `documentMetadata.document`, sits in
    this corpus's own data store:
    `…/dataStores/<corpus.data_store_id>/branches/<n>/documents/<id>`.

    No name is no proof, so it is False: a reference that named only a uri
    cannot be shown to be in the corpus, and the canary rule (P1.3: a file
    outside the corpus is never cited) wins over losing a real passage.

    TODO(probe P1.1): this pattern comes from Discovery Engine's resource
    naming, not yet from a live answer. Confirm it against the raw
    `documentMetadata` of live answers in ACTIONS mode (gemini-drives
    docs/PLAN.md P1.1), and that ACTIONS replies name a document at all. If
    they name documents some other way, every passage is dropped (each drop
    logged: `corpus <id>: dropped …`) and the corpus reads found: 0.
    """
    if not document_name:
        return False
    match = _STORE_SEGMENT.search(document_name)
    return match is not None and match.group(1) == corpus.data_store_id


def _outside(corpus: Corpus, passage: workspace.Passage) -> list[str | None]:
    """The document names of a passage that fail `in_corpus`, one per ref
    (None for a ref with no name). Empty: every ref is in the corpus. Every
    ref counts, not just the first the row is named after: a passage read
    partly from a file outside the corpus is outside it."""
    names = list(passage.documents[: len(passage.refs)])
    names += [None] * (len(passage.refs) - len(names))
    return [name for name in names if not in_corpus(corpus, name)]


def _log_dropped(corpus: Corpus, dropped: int, kept: int, names: list[str | None]) -> None:
    """One warning per search that dropped anything: never silently. Names
    only, never passage text."""
    distinct = list(dict.fromkeys(name or "<no document name>" for name in names))
    shown = ", ".join(distinct[:_MAX_LOGGED_NAMES])
    more = len(distinct) - _MAX_LOGGED_NAMES
    logger.warning(
        "corpus %s: dropped %d passage(s) not in its store %s (kept=%d): %s%s",
        corpus.id,
        dropped,
        corpus.data_store_id,
        kept,
        shown,
        f" (+{more} more)" if more > 0 else "",
    )


def _auth_required(corpus: Corpus) -> dict[str, Any]:
    """The person has not authorised the corpus's Drive connector in Gemini
    Enterprise (streamAssist's `connectorAuthErrors`). 403, not 401: their
    token was accepted, so reconnecting at UB's /connect would not help; what
    is missing is their consent inside Gemini Enterprise. Words only, no link:
    Ava and Holocron drop every link but UB's /connect (gemini-drives
    docs/PLAN.md P4)."""
    return {
        "error": True,
        "status": 403,
        "code": "CORPUS_AUTH_REQUIRED",
        "message": (
            f"To search {corpus.name}, open Gemini Enterprise once and allow Drive "
            f"access, then ask again."
        ),
    }


def passage_title(corpus: Corpus, title: str | None) -> str:
    """`<corpus name>: <title>`, so an answer names the corpus a document came
    from: clients label a `workspace` fact by its ref's title (gemini-drives
    docs/PLAN.md P11). The name is capped at MAX_TITLE_PREFIX. A document
    with no title is named by the corpus alone, never by nothing."""
    name = corpus.name.strip()
    if len(name) > MAX_TITLE_PREFIX:
        name = name[: MAX_TITLE_PREFIX - 1].rstrip() + "…"
    title = (title or "").strip()
    return f"{name}: {title}" if title else name


def row_id(document_id: str, n: int) -> str:
    return f"{document_id}#{n}"


def document_of(row: str) -> str | None:
    """The document id a passage row came from (`row_id` reversed). A key
    with no `#` is one of the result's scalars (`found`, `message`,
    `skipped`): it names no document, so None."""
    head, sep, _ = row.partition("#")
    return head if sep and head else None


def _token(tool_context: Any) -> str | None:
    state = getattr(tool_context, "state", None)
    try:
        token = state.get(workspace.TOKEN_STATE_KEY) if state is not None else None
    except AttributeError:
        return None
    return token if isinstance(token, str) and token else None


async def search(
    corpus: Corpus,
    question: str,
    office: str | None,
    tool_context: Any,
    alternatives: list[str] | None = None,
) -> dict[str, Any]:
    question = (question or "").strip()
    if len(question) < 2:
        return {"error": True, "status": 400, "message": "Say what to look for."}
    token = _token(tool_context)
    if token is None:
        return dict(_NOT_CONNECTED)
    if config.CORPUS_MODE == "search":
        return await search_ranked(corpus, question, office, alternatives, token)
    query = question[:MAX_QUESTION]
    if office and office.strip() and "office" in corpus.context:
        query += f"\n\n(I work in the {office.strip()[:100]} office.)"
    try:
        result, _ = await workspace.stream_assist(
            engine=corpus.engine,
            data_store_ids=[corpus.data_store_id],
            token=token,
            query=query,
            session=None,
        )
    except workspace.StreamAssistError as err:
        logger.warning("corpus %s: status=%s reason=%s", corpus.id, err.status, err.reason)
        error = workspace.source_error(err, None)
        return {"error": True, "status": err.status, "code": error.code, "message": error.message}
    except Exception:  # noqa: BLE001 — a corpus failure never fails the turn
        logger.exception("corpus %s failed", corpus.id)
        return {
            "error": True,
            "status": 0,
            "code": "CORPUS_UNAVAILABLE",
            "message": f"{corpus.name} could not be searched.",
        }

    passages: list[dict[str, Any]] = []
    dropped = 0
    outside: list[str | None] = []
    for passage in result.passages:
        ref = passage.refs[0] if passage.refs else None
        document = _UNSAFE_ID.sub("_", ref.id)[:200] if ref and ref.id else ""
        if not document or not passage.text.strip():
            continue
        failed = _outside(corpus, passage)
        if failed:
            dropped += 1
            outside += failed
            continue
        row: dict[str, Any] = {
            "id": row_id(document, len(passages)),
            "document_id": document,
            "title": passage_title(corpus, ref.title if ref else None),
            "text": passage.text.strip()[:MAX_TEXT],
        }
        if ref and ref.uri:
            row["link"] = ref.uri
        passages.append(row)
        if len(passages) >= MAX_PASSAGES:
            break
    if dropped:
        # Some or all dropped: this line says why.
        _log_dropped(corpus, dropped, len(passages), outside)
    if result.unauthorized_connectors:
        # The person has not let Gemini Enterprise's Drive connector read for
        # them (or that consent expired or was revoked): the connector could
        # not search, which is not "the corpus has nothing on this".
        # With nothing found it is CORPUS_AUTH_REQUIRED, named in the line so
        # the daily count (gemini-drives docs/PLAN.md §10) can find it.
        logger.warning(
            "corpus %s: connectors not authorised: %s (passages=%d)%s",
            corpus.id,
            ", ".join(result.unauthorized_connectors),
            len(passages),
            "" if passages else ": CORPUS_AUTH_REQUIRED",
        )
        if not passages:
            return _auth_required(corpus)
    if not passages and result.skipped:
        # Gemini Enterprise declined the question (assistSkippedReasons): it
        # was not searched, so "nothing found" would be wrong. Not an error:
        # the source answered, and searching again gets the same refusal.
        logger.warning("corpus %s: Gemini Enterprise skipped the question", corpus.id)
        return {
            "passages": [],
            "found": 0,
            "skipped": True,
            "message": (
                f"Gemini Enterprise skipped this question, so {corpus.name} did not "
                f"answer it. Do not search it again this turn: say plainly that "
                f"{corpus.name} did not answer this question, not that it has nothing on it."
            ),
        }
    if not passages:
        # Nothing grounded: say so plainly, once, and drop Gemini Enterprise's
        # summary, which with nothing found is written from general knowledge.
        return {
            "passages": [],
            "found": 0,
            "message": (
                f"{corpus.name} has nothing on this, or nothing the person can open. "
                f"Do not search it again this turn: say so plainly."
            ),
        }
    # `_summary`: the evidence index and the grounding store skip `_` keys, so
    # the executor reads Gemini Enterprise's answer but can never cite it or
    # ground a number in it (agents/evidence_index.py). When a passage was
    # dropped, the answer may quote it, so it is left out: the executor reads
    # only what the corpus holds.
    if dropped:
        return {"passages": passages}
    return {"_summary": result.text[:MAX_ANSWER], "passages": passages}


# ── search mode: the app's ranked search (config.CORPUS_MODE == "search") ────
#
# Federated Drive search matches words, not meaning. So, as the HR handbook
# relay does (UB src/modules/relay/handbook), the model sends the question and
# up to MAX_ALTERNATIVES other wordings; each is searched with the office and
# without; the results are merged, and documents whose titles hold the words
# come first. On anoma's 30 HR questions this took "the expected document in
# the top 3" from 8 of 29 (the question alone) to 21 of 29 with wordings made
# by rules (gemini-drives#2); the relay's is 26 of 30. No `_summary`: search
# writes no answer, and the passages are Google's snippets (about 30 words).

#: Other wordings the model may send.
MAX_ALTERNATIVES = 3
#: Results asked of each search, and passages handed to the executor.
SEARCH_PAGE = 10
SEARCH_KEEP = 8

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    """what is are our the a an do does i how there for to in of my me can when where we get
    someone any with about which who should much many be it if on at from by this that have
    has will need you your am was were they them their its or and as so up out""".split()
)
#: How document titles name an office, beyond the office's own words.
_OFFICE_ALIASES: dict[str, tuple[str, ...]] = {
    "nyc": ("ny",),
    "new york": ("nyc", "ny"),
    "los angeles": ("la",),
    "toronto": ("tor",),
    "london": ("lon",),
    "berlin": ("ber",),
}


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower().replace("'", "").replace("’", ""))


def keywords(text: str) -> list[str]:
    """A wording's words that carry its subject."""
    return [w for w in _words(text) if w not in _STOP]


def _same(a: str, b: str) -> bool:
    """One word matches another by its first five letters (so "holiday"
    matches "holidays"), short words exactly."""
    n = min(len(a), len(b), 5)
    return a == b if n < 4 else a[:n] == b[:n]


def office_words(office: str | None) -> tuple[str, ...]:
    if not office or not office.strip():
        return ()
    key = office.strip().lower()
    return tuple(dict.fromkeys([*_words(key), *_OFFICE_ALIASES.get(key, ())]))


def title_score(title: str, words: list[str], office: tuple[str, ...]) -> int:
    """How many of the wordings' words the title holds, plus one when it
    names the person's office."""
    in_title = _words(title)
    score = sum(1 for w in dict.fromkeys(words) if any(_same(w, t) for t in in_title))
    return score + (1 if office and any(o in in_title for o in office) else 0)


def queries_for(question: str, alternatives: list[str] | None, office: str | None) -> list[str]:
    """Each wording with the office word and without, the question first."""
    wordings = [question[:MAX_QUESTION]]
    wordings += [
        a.strip()[:300] for a in alternatives or [] if isinstance(a, str) and len(a.strip()) >= 2
    ]
    wordings = list(dict.fromkeys(wordings))[: 1 + MAX_ALTERNATIVES]
    place = office.strip()[:100] if office and office.strip() else ""
    out: list[str] = []
    for wording in wordings:
        if place:
            out.append(f"{wording} {place}")
        out.append(wording)
    return list(dict.fromkeys(out))


def merge(
    results: list[list[workspace.SearchHit]], words: list[str], office: tuple[str, ...]
) -> list[workspace.SearchHit]:
    """One list: each document once, at its best rank in any search; then
    title matches first, best rank next."""
    best: dict[str, tuple[int, workspace.SearchHit]] = {}
    for hits in results:
        for rank, hit in enumerate(hits):
            if hit.document not in best or rank < best[hit.document][0]:
                best[hit.document] = (rank, hit)
    ordered = sorted(best.values(), key=lambda p: (-title_score(p[1].title, words, office), p[0]))
    return [hit for _, hit in ordered]


async def search_ranked(
    corpus: Corpus,
    question: str,
    office: str | None,
    alternatives: list[str] | None,
    token: str,
) -> dict[str, Any]:
    office = office if "office" in corpus.context else None
    queries = queries_for(question, alternatives, office)
    calls = [
        workspace.search(engine=corpus.engine, token=token, query=q, page_size=SEARCH_PAGE)
        for q in queries
    ]
    answers = await asyncio.gather(*calls, return_exceptions=True)
    results = [a for a in answers if isinstance(a, list)]
    failures = [a for a in answers if isinstance(a, BaseException)]
    for failure in failures:
        if isinstance(failure, workspace.StreamAssistError):
            logger.warning(
                "corpus %s: search status=%s reason=%s", corpus.id, failure.status, failure.reason
            )
        else:
            logger.error("corpus %s: search failed: %r", corpus.id, failure)
    if not results:
        first = failures[0] if failures else None
        if isinstance(first, workspace.StreamAssistError):
            error = workspace.source_error(first, None)
            return {
                "error": True,
                "status": first.status,
                "code": error.code,
                "message": error.message,
            }
        return {
            "error": True,
            "status": 0,
            "code": "CORPUS_UNAVAILABLE",
            "message": f"{corpus.name} could not be searched.",
        }

    words = [
        w for q in [question, *(alternatives or [])] if isinstance(q, str) for w in keywords(q)
    ]
    passages: list[dict[str, Any]] = []
    outside: list[str | None] = []
    for hit in merge(results, words, office_words(office)):
        if not in_corpus(corpus, hit.document):
            outside.append(hit.document)
            continue
        document = _UNSAFE_ID.sub("_", hit.document.rsplit("/", 1)[-1])[:200]
        row: dict[str, Any] = {
            "id": row_id(document, len(passages)),
            "document_id": document,
            "title": passage_title(corpus, hit.title),
            "text": (hit.snippet or hit.title)[:MAX_TEXT],
        }
        if hit.link:
            row["link"] = hit.link
        passages.append(row)
        if len(passages) >= SEARCH_KEEP:
            break
    if outside:
        _log_dropped(corpus, len(outside), len(passages), outside)
    if not passages:
        return {
            "passages": [],
            "found": 0,
            "message": (
                f"{corpus.name} has nothing on this, or nothing the person can open. "
                f"Do not search it again this turn: say so plainly."
            ),
        }
    return {"passages": passages}


def _tool_doc(corpus: Corpus, mode: str = "assist") -> str:
    office = (
        "\n        office: The person's office as UB's staff record names it, when known."
        if "office" in corpus.context
        else ""
    )
    if mode == "search":
        return f"""Search {corpus.name}, as the person, through Gemini Enterprise.

    {corpus.description}

    The search matches words, not meaning: use the words a document would use.

    Args:
        question: What to look for, in a few plain words: the subject
            ("holiday calendar", "parental leave"). One subject per call.{office}
        alternatives: Up to {MAX_ALTERNATIVES} other wordings of the same subject
            ("annual leave", "PTO"), so a document using other words matches.

    Returns:
        {{"passages": [{{"id", "document_id", "title", "text", "link"}}]}}, best
        first; each text is a short snippet of the document. Write from the
        passages and cite their rows; name each document by its title. On
        failure, an error dict with a `code`.
    """
    return f"""Search {corpus.name}, as the person, through Gemini Enterprise.

    {corpus.description}

    Args:
        question: The person's question, in their own words. Gemini Enterprise
            plans its own search: do not reduce it to keywords.{office}

    Returns:
        {{"_summary": Gemini Enterprise's answer, "passages": [{{"id",
        "document_id", "title", "text", "link"}}]}}. Write from the passages
        and cite their rows; name each document by its title. On failure, an
        error dict with a `code`.
    """


def _make_tool(corpus: Corpus, mode: str = "assist") -> Callable[..., Any]:
    if mode == "search" and "office" in corpus.context:

        async def tool(
            question: str,
            office: str | None = None,
            alternatives: list[str] | None = None,
            tool_context: Any = None,
        ) -> dict:
            return await search(corpus, question, office, tool_context, alternatives)

    elif mode == "search":

        async def tool(  # type: ignore[misc]
            question: str, alternatives: list[str] | None = None, tool_context: Any = None
        ) -> dict:
            return await search(corpus, question, None, tool_context, alternatives)

    elif "office" in corpus.context:

        async def tool(question: str, office: str | None = None, tool_context: Any = None) -> dict:  # type: ignore[misc]
            return await search(corpus, question, office, tool_context)

    else:

        async def tool(question: str, tool_context: Any = None) -> dict:  # type: ignore[misc]
            return await search(corpus, question, None, tool_context)

    tool.__name__ = tool.__qualname__ = corpus.tool_name
    tool.__doc__ = _tool_doc(corpus, mode)
    return tool


CORPUS_TOOLS: list[Callable[..., Any]] = [_make_tool(c, config.CORPUS_MODE) for c in CORPORA]


# ── prompts ──────────────────────────────────────────────────────────────────


def executor_guidance() -> str:
    """The executor's section on corpora, appended when they are offered."""
    lines = [
        "",
        "",
        "## Corpora",
        "",
        "Each `search_<id>` tool asks one of the agency's document corpora through",
        "Gemini Enterprise, as the person; it can read only what they can open in",
        "Drive. UB's records stay the authority for accounts, campaigns and people.",
        "",
    ]
    for c in CORPORA:
        lines.append(f"- `{c.tool_name}` ({c.name}): {c.description}")
        lines.append(f"  How to answer from it: {c.instructions}")
    if config.CORPUS_MODE == "search":
        lines += [
            "",
            "The search matches words, not meaning: pass the subject in a few plain",
            "words a document would use, and up to three other wordings in",
            "`alternatives`. Pass `office` where the tool takes it and UB's staff",
            "record gives it. Write from the `passages` (short snippets), cite the",
            "passage rows you use and name each document by its title.",
        ]
    else:
        lines += [
            "",
            "Pass the person's question in their own words. Pass `office` where the",
            "tool takes it and UB's staff record gives it. Write from the `passages`,",
            "cite the passage rows you use and name each document by its title.",
            "`_summary` is Gemini Enterprise's own answer: read it to understand, but",
            "a point it makes that no passage supports is left out.",
        ]
    lines += [
        "When a turn names one corpus",
        '(a slash command such as `/hr`, or "ask HR…"), only that corpus\'s tool',
        "is offered: answer from it alone.",
        *(
            [
                "Search each corpus once per turn, every wording in that one call:",
                "a second call adds nothing the alternatives would not.",
            ]
            if config.CORPUS_MODE == "search"
            else [
                "Search each corpus once per turn: it plans its own search, so a",
                "second try in other words finds nothing new.",
            ]
        ),
        "`found: 0` means the corpus does not cover it, or the person cannot open",
        "what does: say so plainly, and never fill the gap from general knowledge.",
        "With `skipped: true` it was not searched: say the corpus did not answer it.",
        "If the tool returns an error, say in one line that the corpus could not be",
        "searched, with the reason it gave.",
    ]
    return "\n".join(lines) + "\n"


def router_note() -> str:
    """The router's instruction for RouterDecision.corpus."""
    lines = [
        "",
        "",
        "- corpus: set ONLY when the person explicitly addresses one of these",
        '  sources by name ("ask HR what…", "what does DNA say about…", "check',
        '  Central Intelligence for…"). Leave it null when the question is merely',
        "  about a topic a source covers, or mentions a source without addressing",
        '  it ("should I ask HR for a raise?" is null). Values (id: what it is,',
        "  and other names for it):",
    ]
    for c in CORPORA:
        others = ", ".join(a for a in c.aliases if a != c.id)
        lines.append(f"    {c.id}: {c.name}" + (f"; also {others}" if others else ""))
    lines.append("  A turn with corpus set is never workspace_personal or smalltalk.")
    return "\n".join(lines) + "\n"
