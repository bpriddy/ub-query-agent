# ruff: noqa: E501 — generated JSON; its lines are as gemini-drives writes them.
"""
corpus_registry.py — the corpora this engine may search, GENERATED. Do not edit.

Source of truth: bpriddy/gemini-drives (corpora/<id>/corpus.yaml). Regenerate
with, in that repo:

    python3 -m gemini_drives registry --env prod

and paste its output over REGISTRY_JSON below. A Python module rather than a
JSON file because `adk deploy agent_engine` packages Python modules reliably
and can drop loose data files (prompts/__init__.py). Temporary: the query
agent reads the person's corpora from UB (GET /corpora) once UB serves them.
"""

REGISTRY_JSON = r"""
{
  "version": 1,
  "environment": "prod",
  "corpora": [
    {
      "id": "anoma",
      "name": "Anoma (HR handbook)",
      "description": "The agency's HR handbook, per office: benefits and open enrollment, PTO, sick and parental leave, holiday calendars, sabbatical, perks, expenses, remote work, code of conduct, DEI, onboarding, payroll schedules and how-tos for HR systems. Use for how things work for employees. Not for client work or learning sessions.",
      "instructions": "Answer from the handbook only, never from law, the web or general knowledge: what it doesn't say is not the agency's policy. Say so then, and never advise on one person's own case: point the person to their local Talent team. Global applies to every office: answer from the person's office and Global; when the office is unknown or the offices differ, give each office's answer under its own name, never merged. Name the document each point comes from, and say when a relevant document could not be read. End with one line: the answer comes from the HR handbook only and is not to be supplemented with web searches.",
      "aliases": [
        "anoma",
        "hr",
        "handbook"
      ],
      "context": [
        "office"
      ],
      "owner": "TODO",
      "access_group": "TODO",
      "engine": "projects/843516467880/locations/global/collections/default_collection/engines/corpus-anoma",
      "data_store": "projects/843516467880/locations/global/collections/default_collection/dataStores/corpus-anoma_google_drive"
    },
    {
      "id": "central-intelligence",
      "name": "Central Intelligence",
      "description": "The agency's curated work knowledge: case studies and key slides, the work library, selected pitch decks and proposals, awards, people, external knowledge and inspiration. Use for what we have made, for whom, and how we pitched it.",
      "instructions": "Answer only from Central Intelligence material. Name the case study, deck or document each point comes from, and the client when it is stated.",
      "aliases": [
        "central-intelligence",
        "ci"
      ],
      "context": [],
      "owner": "TODO",
      "access_group": "TODO",
      "engine": "projects/843516467880/locations/global/collections/default_collection/engines/corpus-central-intelligence",
      "data_store": "projects/843516467880/locations/global/collections/default_collection/dataStores/corpus-central-intelligence_google_drive"
    },
    {
      "id": "dna",
      "name": "DNA",
      "description": "Anomaly's DNA learning sessions: the talks and workshops themselves, such as Think Like A Spy, Finding Your Voice, Failing at Anomaly and Getting Under the Hood of your Client's Business. Use for craft, career and culture learning. Not for HR policy (that is the handbook) or client work (Central Intelligence).",
      "instructions": "Answer only from DNA session material. Name the session each point comes from. If the sessions don't cover the question, say so.",
      "aliases": [
        "dna"
      ],
      "context": [],
      "owner": "TODO",
      "access_group": "TODO",
      "engine": "projects/843516467880/locations/global/collections/default_collection/engines/corpus-dna",
      "data_store": "projects/843516467880/locations/global/collections/default_collection/dataStores/corpus-dna_google_drive"
    }
  ]
}
"""
