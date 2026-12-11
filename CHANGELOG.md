# Changelog

All notable changes to this repository are tracked here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Security entries
describe what controls were added; operational detail that could narrow
an attacker's search space (which values lived where, timing of rotations,
remaining exposures) lives in internal notes instead of this public log.

### Changed (<YYYY-MM-DD>: date it when the prod deploy ships it)

- **The HR handbook relay is off; corpus `anoma` answers HR questions (gemini-drives `docs/PLAN.md` §6).** `deploy-prod.env` sets `KNOWLEDGE_SOURCE=0`: `search_hr_handbook` and the handbook section leave the executor, and `sources.knowledge` is still reported `skipped`, so UB and its clients see no change of shape (pinned in `test_knowledge_source_gate.py`). UB's `/relay/handbook` route and `HANDBOOK_RELAY_CONFIG` stay for rollback: `KNOWLEDGE_SOURCE=1` and redeploy. `deploy-sandbox.env` matches prod's sources (`KNOWLEDGE_SOURCE=0`, `CORPUS_SOURCE=1`) for direct engine experiments; the sandbox is not on UB's `/ask` path (P13).

### Fixed (2026-12-11)

- **A corpus says why it found nothing, and keeps to its own store (gemini-drives `docs/PLAN.md` P3, P4, P1.3).**
  - **No seat:** a full seat pool (400 `FAILED_PRECONDITION`, "reached license config quota") is `WORKSPACE_NO_LICENSE`, the same as `LICENSE_INACTIVE`, for every corpus and for the Workspace source. It read `WORKSPACE_UNAVAILABLE`. Any other 400 is unchanged.
  - **Connector not authorised:** streamAssist's `connectorAuthErrors` with no passages is an error, `CORPUS_AUTH_REQUIRED` (403): "To search <corpus>, open Gemini Enterprise once and allow Drive access, then ask again." Words only, because Ava and Holocron drop every link but UB's `/connect`. Passages found despite it are kept, and a warning names the connectors.
  - **Skipped:** a question Gemini Enterprise skipped (`assistSkippedReasons`) is the empty result plus `skipped: true`, and the executor says the corpus did not answer it, not that it has nothing on it. The source stays `ok`. The executor's corpus section has one line on it.
  - **Scope:** with the Drive connectors in `ACTIONS` mode, Gemini Enterprise's Drive tools are not bound to the corpus. `search()` keeps a passage only when every document it was read from sits in the corpus's own data store (`corpus.in_corpus`, on the raw `documentMetadata.document`, carried on the internal `workspace.Passage`; the wire's `Ref` is unchanged). A reference with no document name is dropped. Each search that drops anything logs a warning with the names, never the text. The name pattern is still to be confirmed by the live probe (P1.1).
- **Corrected: corpora do not use a token "with no Drive scope".** The 2026-12-10 entry, `config.py` and `deploy-prod.env` said so. The token the query service mints carries `drive.readonly` for anyone who granted it (`query_service/connect.py` `CONNECT_SCOPES`); streamAssist needs only its assist scope, and Gemini Enterprise's connector reads Drive with its own per-person authorisation. The connect page's docstring said only the assist scope is recorded on a grant: every connect scope granted is.

### Changed (2026-12-11)

- **Corpus answers name their corpus (P11).** A passage's title is `<corpus name>: <title>`, the name capped at 40 characters, and a document with no title is named by its corpus alone. Ava labels a `workspace` fact by its ref's title, so it now says which corpus a document came from. No schema change. The progress line counts the documents an answer cites from the corpora, so a corpus turn says "Found N items in Workspace", not "Checked Workspace".

### Fixed (2026-12-10)

- **A corpus is searched once a turn, and "nothing found" is said plainly (#133 review).** On `/ci` the executor searched an empty corpus four times, hit the round cap and timed out at 120 s.
  - **`circuit_breaker`** refuses a second search of the same corpus in a pass (`CORPUS_ALREADY_SEARCHED`): Gemini Enterprise plans its own search, so other words find nothing new. A critic retry is a new pass.
  - **An empty result** is `{"passages": [], "found": 0, "message": …}` telling the executor not to search again and to say so, and it drops Gemini Enterprise's summary, which with nothing found was written from general knowledge (made-up case studies). The executor prompt says never to fill the gap from general knowledge.

### Added (2026-12-10)

- **Corpora as /ask sources (`CORPUS_SOURCE`, on in prod).** A corpus is a curated set of documents on shared drives with its own Gemini Enterprise app (bpriddy/gemini-drives): `anoma` (the HR handbook's office folders), `dna` (DNA's learning sessions) and `central-intelligence`. Gemini Enterprise searches it as the person, so Drive decides what they can read.
  - **Tools** (`tools/corpus.py`): one `search_<id>` per corpus, generated from `corpus_registry.py` (vendored from gemini-drives' registry until UB serves `/corpora`). Each calls `agents/workspace.stream_assist` on its own engine and store with the token the query service already mints (its assist scope; the token also carries `drive.readonly` for anyone who granted it: corrected 2026-12-11, this said "no Drive scope"). Grounded passages become `<document id>#<n>` evidence rows, like the handbook's. Facts report as `workspace` (UB reads an unknown source as `ub`) with a `document` ref; Gemini Enterprise's own summary is never a fact.
  - **Targeting:** `/<alias> …` at the start of a message (`/hr`, `/handbook`, `/dna`, `/ci`) names a corpus, matched strictly in code. Plain words ("ask HR what…") are the router's: `RouterDecision.corpus`, kept only for a known corpus. `decision_from` settles it (a slash command wins and counts before the router answers), the dispatcher sends such a turn down the deep path, and `corpus_gate` offers that corpus's tool alone.
  - **Prompts:** the executor's corpus section and the router's `corpus` note are generated from the registry and appended only where corpora are offered; elsewhere both prompts are unchanged.
  - Taras's HR handbook relay (`search_hr_handbook`, `KNOWLEDGE_SOURCE`) is unchanged and runs beside `search_anoma`.
  - Each asker needs a Gemini Enterprise licence in the project; without one a corpus reports an error and the answer goes on without it.

### Changed (2026-12-09)

- **A handbook question about the person's own office reaches the handbook.** Ava asks UB in full, "What are the paid holidays in the LA office? I am the person asking, working in the LA office.", and the router read "my own" as `workspace_personal`, which abstains with no model and no tool call (`NO_COMPANY_RECORDS`). On dev, 2 of 3 such asks never searched the handbook. The router prompt now says that how things work for employees (holidays, time off, leave, benefits, expenses, pay, conduct) is never personal, even about the person's own office, and adds that question as an example of `exploratory`. The router base prompt hash is re-pinned in `test_tenant.py`.

- **No caps on Ava's answers at the base (#130).** Asked "what about nyc?" (creatives free tomorrow), the answer showed 7 of 23 people, then said "UB did not send me the names of the other 16", which was false. The base contract capped every answer: 250 words in all (450 for a rundown), 20/60/25/40 words per headline, text block, bullet or assumption, 7 bullets a block, 4 blocks, 6 table columns, 3 follow-ups and 2 assumptions.
  - **Schema** (`schemas/answer.py`): no word budget and no count limit. It keeps the structure rules: the kind, a headline, the three block kinds, tables with rows as wide as their header, an answer with blocks and citations, facts that echo the citations exactly, no filler, and candidates only on a clarify. The rundown's budget switch (`answer_budgets`, `wants_rundown`) is gone with the budgets. The rundown SHAPE is still the formatter prompt's.
  - **Formatter prompt:** asks for concision in words, never a number of words or items. Every record in a list gets its bullet or row. It never blames a source for what an answer leaves out, and it keeps the executor's line naming the values it counted ("Creatives: …") as an assumption.
  - **Executor prompt:** names the planner each person comes from by their row's `source` (it had said "Runn" for London people who are all in Float).
  - A limit belongs to a context (a surface, an answer shape), never the base. The Chat bot enforces its own (100 widgets per card) where it renders. The template fallback still cuts the executor's text to a 20-word headline and a 60-word block: that is the template's own shaping.
  - Latency (#5's reason for the budgets) is left to the prompt's "be concise". Watch long narrative turns after this deploys.

- **Staffing questions are mapped onto what resourcing holds, not keywords (Anomaly-Technology/resourcing-aggregate#25).** Asked for "creatives with availability in London this week", Ava named 3 of 5: the evidence cap dropped most of London's capacity rows, and roles were matched by substring.
  - **`resourcing_catalog`** (new tool) reads resourcing's data dictionary through UB (`/relay/resourcing/catalog`, field tiers applied): every view and column, what it means, and its values with counts. The executor prompt has it read first whenever a question names people, work or leave in its own words, choose every value the question means by meaning, pass them exactly, and say which values it counted.
  - **`resourcing_capacity`** takes `roles` and `teams` as exact values from the catalog instead of `role` and `team` substrings. With an office, someone with no planner role is matched on a UB job title equal to one of the roles (`role_from: ub_title`). A warning says how many people have no role, and when nothing matched.
  - **Evidence index:** rows of the resourcing tools are indexed whole, one entry per person instead of ~18 (`WHOLE_ROW_TOOLS`). The whole-row entry carries every field, so a whole office fits under `MAX_ENTRIES`. Other tools are unchanged.
  - **Office from the planner's `region`:** a person's `region` (a UB office name, now a contract column: Anomaly-Technology/resourcing-aggregate#27) decides their office; UB's staff directory, matched by email then name, is only the fallback for people with no region yet. Capacity rows carry `region`.
  - **Source name:** the resourcing tools report as `resourcing`, not `runn` (UB #302, which UB already accepts; the query service's list matches).
  - The executor prompt says when `people_not_listed` cut the rows ("the 80 most available of 112").

### Changed (2026-12-08)

- **Altitude score: the loop's budget and the critic's bar scale with how high-level the question is (#126).**
  - **Router:** it scores every question 1-10 in a new `altitude` field. One value of one record is low, a whole client ("How is Chevy doing?") is around 9, and the agency as a whole is 10. A missing score counts as 5.
  - **Ceiling** (`agents/altitude.py:limits`): up to 5 the limits are unchanged (2 passes, 3 rounds, 8 calls). Above 5 they rise to 3 passes, 5 rounds and 16 calls at 10, with the third pass from 8. The round limiter and circuit breaker read the score when they count. The loop's bound is 3, and the escalator ends each turn at its own pass count. The critic still ends the loop early when it is satisfied.
  - **Critic:** its facts carry the score and the current campaigns (awarded, in progress, live, paused) that an account read listed but `get_campaign` never read. The old rule that one detail call covers an assessment is replaced by a bar that slides with the score. At 7 and up, every current campaign must be read.
  - **Executor:** office records blend into one answer, which replaces the #119 rule against merging them. Real differences are said inside the answer, and budgets are still never added across offices. A high-level question reads every current campaign in one parallel turn.
  - The executor, router and critic prompt hashes are re-pinned.
- **HR handbook answers stay in the handbook.** The handbook section of the executor prompt (`HANDBOOK_GUIDANCE`, on `/ask` engines with `KNOWLEDGE_SOURCE` only) now says: a question about how something works for employees is answered from the handbook only. Holidays, rules or amounts from general knowledge, the web or local law (statutory holidays, legal minimums) are never added. A gap goes to the local Talent team, and the answer ends with one line saying it is from the HR handbook only and not to be supplemented with web searches, so a client that can search the web (Claude through Ava) doesn't mix outside facts into company policy. Every other engine's prompt is unchanged.
- **Answers across offices, and by office (#119, UB D48).** UB's account and campaign reads now carry each office's own record in `offices`, beside the global one.
  - **Evidence index:** each office's fields are indexed as fields of the entity, labeled by office (`offices[NYC].statusMarkdown`). An office's status text keeps the priority the global text has, and its `[src: …]` markers attribute the entity.
  - **Executor prompt:** a question that names no office draws on every record; one that names an office uses that office's record and the global one. Where records differ, the answer says so by office and never chooses or merges. Statements name their office, and budgets are never added across offices. Campaigns can be found and counted by office through `org_query` (`officeId`).
  - The account and campaign tool descriptions say the same. The base executor prompt hash is re-pinned.
- **`/ask` moves to the production engine (#106).** `deploy-prod.env` turns on `ASK_CONTRACT` and `KNOWLEDGE_SOURCE`, so the production engine serves the resourcing and HR handbook tools `/ask` had on the sandbox engine. The query service deploys (`deploy-query-service.yml`, `deployment/deploy-service.sh`) no longer refuse the production engine id; prod's `QUERY_SERVICE_ENGINE_ID` points at it. The sandbox engine stays for experiments. `EMIT_THINKING`, `FORMAT_GATE_EARLY_ABORT` and the sandbox settings keep production's values.

### Changed (2026-09-08)

- **`debug_client/` moved** to `Anomaly-Technology/gub-sandbox-ui` (history
  preserved) and became the QA sandbox UI on Cloud Run behind IAP
  (`task-specs/sandbox-07`). A pointer README stays; `src/lib/sandbox.ts`
  there still mirrors `gub_agent/sandbox.py`.
- **UB's field tiers (gcp-universal-backend#300):** a column UB withholds from the user is named in the tool's `withheld`, and the model says the user isn't allowed to see it. A `FIELD_NOT_PERMITTED` refusal is passed back with its fields and doesn't count as the source failing. The UB client now keeps an error's `details`.

## [Unreleased]

### Added (2026-12-03) — the HR handbook as an /ask source

- **`search_hr_handbook(query)`**: passages from the HR handbook UB indexes
  itself (UB D49), through UB's `/knowledge/search`, as the person. Each
  passage names its document and the office it is for ("all offices" when it
  is global), and is one evidence row with a colon-free id
  (`<document id>#<n>`).
- **`/ask`'s `knowledge` source**: reported in every answer (`skipped` when
  not offered or not needed); a handbook fact names its document in `ref`
  (`type: "document"`, UB's document id, title and link), rebuilt from the
  row id so it survives the index cap. A UB error (`KNOWLEDGE_NO_GRANT`, …)
  is a failed source, not a failed turn.
- **The prompt section** says to answer from the person's office when UB
  knows it, otherwise to give each office's answer under its own name, never
  merged, and never to advise on one person's own case.
- **Off by default (`KNOWLEDGE_SOURCE`)**, and only on the `/ask` engine
  (`ASK_CONTRACT`): off, the engine's tools and prompt are unchanged. Deploy
  UB with `/knowledge/search` and the `knowledge` source first.

### Changed (2026-12-04) — resourcing tools match the old Runn tools; Float tools removed (#117)

- **`resourcing_capacity` carries what `runn_capacity` gave**, from
  resourcing's `/v1/capacity` (resourcing-aggregate#21): `confirmed_h`,
  `tentative_h` and `available_if_tentative_drops_h` in each row and in the
  totals (with `confirmed_pct`); `projects` (hours per project, largest
  first, tentative marked); `leave`, `holidays` with their names (and the
  window's `public_holidays`), `works` ("Mon-Thu 8h", from
  `hoursByWeekday`), `contract_ends`, resourcing's `partTime`, and
  the old flags (`part_time`, `on_leave_whole_window`,
  `contract_ends_in_window`, …) and lists (`on_leave`, `part_time`, …).
  Windows run to 190 days, and the prompt's default window is six months
  again.
- **`skill`** is back: `skills.contains` on the planners' people
  (runn-resourcing-dashboard#13), stemmed as role is.
- **Role falls back to the UB job title**: a person whose planner role
  doesn't match but whose UB title does (joined by email, then unique name)
  is included, marked `role_from: "ub_title"`. With an office, the office's
  staff list is reused; without one, one `/org/query` on the title.
- **Float tools removed** (`float_allocations`, `float_availability`,
  `float_capacity`, `tools/float.py`, `FLOAT_SOURCE`, the Float prompt and
  the eval's Float run): Float reaches `/ask` through resourcing as a leg
  (rows with `source: "float"`), and UB removes `/relay/float`
  (gcp-universal-backend#303). `capacity.py` keeps only UB's side and the
  shared wording helpers.

### Changed (2026-11-24) — staffing from resourcing, not the Runn relay (#117)

- **`resourcing_allocations(person_email?, project_name?, start_date?,
  end_date?)`** and **`resourcing_capacity(start, end, office?, role?,
  team?, person?)`** replace `runn_allocations` and `runn_capacity`
  (`gub_agent/tools/runn.py` is removed). They read UB's
  `/relay/resourcing/*` (gcp-universal-backend#301) as the person, so UB
  checks the "Resourcing reader" grant. Allocations join resourcing's blended
  `assignments`, `projects` and `people` views by leg; a date range reads the
  open-ended allocations apart (`end_date.is_null`) and merges them.
  Capacity is resourcing's own (`/relay/resourcing/capacity`, at most 100
  days); the agent no longer computes Runn capacity. Office still comes from
  UB's staff directory, joined to the planner's people by email, then by
  name, with a warning naming who could not be placed. Role and team are
  `.contains` filters; the skill filter is gone (planners hold almost no
  skills). Every result carries `sources`, each leg with its `as_of`, and the
  prompt asks the answer to cite it.
- **Errors are failed sources, not failed turns**: `RESOURCING_NO_GRANT`,
  `RESOURCING_CAPACITY_OFF` (UB serves no capacity yet) and the other relay
  codes come back with a `hint`. On the wire the source is still `runn`
  until UB #302 renames it.
- **Eval**: the fake UB serves `/relay/resourcing` over the Runn fixtures,
  with capacity from the ground truth.

### Added (2026-11-21) — staffing capacity from Runn and Float

- **`runn_capacity(start, end, office?, role?, skill?, team?, person?)`**
  and **`float_capacity(...)`** (same interface, same answer): one call
  reads the planner in bulk through UB's relay (paged, at most 4 requests
  at a time) and works out each person's capacity (contract hours on their
  working days, less leave, rostered days off and public holidays),
  confirmed, tentative and free hours, with totals and whole name lists
  (on leave, over capacity, nothing booked, part-time). Office comes from
  UB staff joined on email, then on normalized name (flagged). UB staff
  with no planner record are listed as "no record", never as free. The
  shared arithmetic is in `gub_agent/tools/capacity.py`.
- **`runn_allocations`**: confirmed vs tentative, placeholders, role names,
  the person's working days, their leave, and a project summary (people
  and hours a day). A date range alone is enough. A UB email that Runn
  holds differently is matched by the name it spells, with a note.
- **Routing**: on the `/ask` engine, the fast path declines staffing
  questions about a named person (free, booked, on, leave, capacity), and
  short follow-ups to one, so they reach the deep path and the planner.
- **Prompt**: ask which person or project when ambiguous, state the window's
  working days and holidays, keep tentative work apart, never call someone
  with no planner record free, and use the capacity tools for totals.
- **Eval** (`tests/evals/runn_resourcing/`): the fake UB serves the new
  Runn routes and a Float relay; `--source float` runs 16 questions against
  the same agency in Float. Live run: 31.5/37 on Runn (9.5/37 before) and
  15/16 on Float.

### Fixed (2026-11-21)

- **An accepted rundown no longer crashes the `/ask` turn.** The format gate
  can pass a payload under the rundown's wider word budgets. `AskTurn` then
  re-validated it under the standard ones, and a 30-word bullet raised.

### Changed (2026-11-21): connect page through UB, UB's own OAuth client

- **The connect page is served through UB** (#93). This service stays
  private; UB forwards exactly `/connect`, `/connect/start`,
  `/connect/callback` and `POST /connect/disconnect`. `PUBLIC_BASE_URL` is now
  UB's public origin, with no path (the service refuses one at startup), and
  the redirect URI is `<it>/connect/callback`. A forwarded
  `X-UB-Connect-Origin` that differs from it answers
  `503 CONNECT_ORIGIN_MISMATCH`. URLs never come from Host or X-Forwarded-*.
- **UB's own Google OAuth client per environment**, not the chat bot's.
  `QUERY_SERVICE_CONNECT_CLIENT` (`ub`, `bot` as a prod-only fallback, or
  unset for none, the default) picks the secret names
  (`deployment/connect-client.sh`): `ub` mounts `ub-connect-google-client-id`
  and `ub-connect-google-client-secret`. Unset, nothing changes. The console
  steps are in `query_service/README.md`, "The OAuth client".

### Added (2026-11-21)

- **Similar-ideas tools** (UB D40): `similar_ideas(facets, …)` posts weighted
  facets to `POST /org/ideas/similar`; `similar_to_idea(idea_id, …)` reads
  `GET /org/ideas/{id}/similar` (`gub_agent/tools/similarity.py`, in
  `ALL_TOOLS`). Only the options the model sets are sent. Each result gains
  `matchedOn`, the text of its top evidence entry, so the match is a citable
  field row. Where UB answers 404 (`IDEA_SIMILARITY` off) or 503
  `EMBEDDINGS_NOT_CONFIGURED`, the result keeps its status and code, adds
  `similarity_unavailable: true` and tells the model to fall back to
  `list_ideas` and match by meaning; 409 `IDEA_NOT_EMBEDDED` says how to query
  the idea's facets instead. Other errors pass through unchanged. `/ask` maps
  both tools to `idea` rows with their own progress lines.
- **Prompts**: the executor (and tenant capabilities) send concept questions
  to `similar_ideas` first with weighted facets (low for the categorical, high
  for the specific), cite what each result matched on, and keep `list_ideas`
  for structured listing and as the fallback. The critic accepts
  `similar_ideas` as the retrieval for a concept question. Executor and critic
  pins in `test_tenant.py` re-pinned. The variants compose the baseline, so
  they pick this up.

### Changed (2026-11-18)

- **Abstention is confirmed before it stands** (#102). A pass that searched
  and abstains is sent back once, in code, to confirm "none" by a different
  route (`CriticGate._abstain_verdict`, `CONFIRM_ABSTENTION`, default on, 0 is
  the rollback). A turn whose only searches were `find_files` keeps today's
  pass (Drive file names are all that is indexed), as does the loop's last
  pass. The critic prompt holds a "not found" answer to the same rule. Critic
  pin in `test_tenant.py` re-pinned.

### Added (2026-09-04)

- **Per-call overrides — prompt, model, thinking level, temperature**
  (`gub_agent/sandbox.py`, new). One `sandbox` key in session state now steers a
  single run: `executor_instruction`/`critic_instruction` (or a variant name),
  `model` (allowlisted), `thinking_level`/`critic_thinking_level`,
  `temperature`, `critic_enabled`, `label`. Experiments no longer need
  `adk deploy agent_engine` (10-15 min per iteration into the engine that serves
  the Chat bot). Applied at three points: the agents' instruction providers, the
  `before_model_callback` chain (overwriting `llm_request.model` and
  `llm_request.config`), and `CriticGate` for `critic_enabled`. A new first
  sub-agent, `sandbox_echo`, emits the resolved config — model, thinking,
  temperature, prompt source, `sha256[:12]`, label — as a `sandbox_resolved`
  state delta in the caller's event stream.
  - Gated by `SANDBOX_ENABLED` (default **off**): with the flag off, or with no
    `sandbox` key, every override point is a no-op — nothing touched, nothing
    logged, no extra event in the trace. Pinned by tests, since prod runs this
    code path on every turn.
  - No silent fallbacks: an unknown key warns and is ignored, while an invalid
    value of a known key (model off `SANDBOX_MODEL_ALLOWLIST`, temperature
    outside 0.0-2.0, prompt over 64 KB, unknown variant name) fails the run —
    an A/B that quietly ran the baseline in both arms is worse than one that
    didn't run.
  - Documented that ADK **skips** `{var}` state injection for callable
    instructions (`bypass_state_injection=True`, ADK 2.6.1), so a prompt
    arriving from session state may contain literal braces. The README's and
    `prompts/__init__.py`'s brace-trap notes were overstated and now name the
    condition: the trap applies to plain-string instructions only.

### Performance (2026-08-12)

- **Agent latency cut ~30%** (mean 44s → 31s, worst case 79s → 46s; prompt
  tokens 3.05M → 1.16M) via three measured levers, benchmarked on a prod-DB copy:
  - **Round-level cutoff** (`gub_agent/agents/round_limiter.py`, new) — caps
    ReAct at `MAX_ROUNDS` gather rounds, then strips the tool declarations so the
    model must synthesize instead of fanning out endlessly.
  - **Thinking budget MEDIUM** (`agent.py`) — the executor's unbounded dynamic
    thinking was the top latency driver (thinking_tokens ↔ elapsed r=0.86);
    MEDIUM cuts the runaway tail. Critic already runs LOW.
  - **`_sources` observation masking** (`gub_agent/agents/context_pruning.py`) —
    strips Drive citation plumbing (128k tokens on one account overview, re-sent
    every round) that the prompts already tell the model to ignore. Copy-on-write,
    so the session-shared payload is never mutated in place.
- **Circuit breaker** (`gub_agent/agents/circuit_breaker.py`, new) — per-executor-
  pass tool-call budget + identical-call dedup; a reliability guard against
  runaway fan-out / loops. Both the round and tool budgets reset at the start of
  each executor pass (`before_agent_callback`), so a critic-requested retry
  starts with a fresh budget rather than inheriting the previous pass's count.

### Added (2026-06-15)

- **Multi-agent pipeline** (`gub_agent/agents/critic.py`, `agent.py`). The
  agent is now `LoopAgent([executor, critic, escalator], max_iterations=2)` —
  a minimal critic-before-commit borrowing from the Agentic-RAG pattern. The
  critic emits a two-axis `CriticVerdict` (`info_sufficient` = did we retrieve
  enough; `answer_satisfies` = right kind of closure, grounded, recent),
  gating a retry. Same engine id; callers unaffected.
- **`org_query` tool** (`gub_agent/tools/org_query.py`) — structured
  query primitive (filter/sort/group/aggregate/`similar_to`) preferred for
  all filter/count/sort/aggregate questions.
- **Deterministic current-date injection** (`gub_agent/instruction_utils.py`).
  Executor + critic use an ADK `InstructionProvider` (callable instruction)
  that appends today's UTC date per request — no LLM-mediated tool, never
  stale — so recency reasoning ("this week") is reliable.
- **Synthesis principles** in the executor prompt: author to the question's
  intended *closure* (fact → value, assessment → verdict, exploratory →
  shortlist), ground every named entity, weight recency. General, not tuned
  to specific phrasings.
- **`debug_client/`** — local-only Next.js tool for inspecting the agent's
  decomposition trace (tool calls, two-axis critic verdict, sources).

### Added (2026-04-23)

- `README.md` — project overview, local setup, deploy pointers. The
  repo had no README before.

### Security (2026-04-23)

- Added a `gitleaks` pre-commit hook (`.githooks/pre-commit`) that scans
  staged changes before every commit and rejects the commit on any
  finding. One-time setup per clone is documented in the README
  ("Local setup").
- Tightened `.gitignore` coverage to block additional secret-file shapes
  from slipping through (additional `.env.*` variants, typical key/cert
  file extensions, common service-account JSON name patterns).
