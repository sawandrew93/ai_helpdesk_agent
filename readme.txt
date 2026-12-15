AI Helpdesk Agent for Odoo - status and runbook
================================================
Last updated: 2026-12-15. This file is the handoff/status record for the
project. README.md is the short project overview; this file tracks state,
daily operations, and what remains before production.

WHAT IT DOES
------------
For each new Odoo Helpdesk ticket the agent:
  1. suggests the right helpdesk team (moves the ticket only when the model
     confidence is >= 0.8, otherwise it just notes the suggestion),
  2. looks up approved knowledge-base (KB) entries matching the ticket,
  3. posts an INTERNAL log note with a draft customer reply for staff to
     copy/edit/send, plus internal analysis (likely cause, internal steps).
It never sends anything to the customer. Humans stay in the loop.

A feedback loop (feedback.py) learns from closed tickets: it compares the
reply staff actually sent with the AI draft and queues suggested KB updates
in kb_suggestions/ for human review. Nothing writes to kb/ automatically;
approve.py is the only way in.

CURRENT STATE (test database, Odoo saas-20.1, 2 teams)
-------------------------------------------------------
DONE AND WORKING
  * Routing, KB drafts, HTML notes with internal analysis, polling with
    dry-run/--write, KB generation from CSV, folder-based approval, local
    embeddings with cache, switchable chat provider (llm.py).
  * KB built from the 60-ticket CSV export: 57 approved entries in kb/.
    17 generated drafts were rejected (duplicates, no resolution steps,
    near-duplicate PO print-form entry).
  * Feedback loop verified end to end on real tickets (draft recorded ->
    ticket closed -> analysis -> suggestion queued -> approved into kb/).
  * Team descriptions set for both test teams (Customer Care, Technical
    Team) - routing prompt reads these; login/password issues now route to
    Technical Team.
  * Hardening: per-ticket retry cap (3, then skip+log), poll loop survives
    Odoo outages (warning per failure, ERROR alert after 5 in a row),
    file logging to agent.log, env kill-switch AGENT_WRITE_ENABLED=false
    forces dry-run even with --write, SQLite state in agent_state.db
    (auto-migrates legacy state.json), automatic KB reload in watch mode
    when kb/ changes (no restart needed after approvals).
  * Guardrails: make_kb strips timeline promises and internal jargon from
    customer guidance (test_guidance.py covers this); approve.py holds
    entries containing redaction placeholders.

MEASURED (small samples - treat as indicative, not proof)
  * Routing: 11/11 on eval.py labelled cases incl. the prompt-injection
    case, after the team-description fix. Note: confidences are
    overconfident (a wrong route scored 0.95 before the fix). Two teams
    only; production has many more.
  * Retrieval: 4/4 paraphrased queries matched the correct entry
    (scores 0.79-0.90 vs threshold 0.67); 3/3 unrelated queries correctly
    filtered out. One paraphrase miss observed (statement-download query
    fell below threshold).
  * Drafts: 4/4 related paraphrase drafts had the correct source entry and
    zero internal-detail leaks (checked mechanically). Staff review of
    draft quality on ~20 real tickets is still owed.

NOT STARTED / PENDING
  * Production Odoo setup (bot user with minimal rights, descriptions on
    every production team, key-expiry reminder).
  * Larger labelled evaluation (target: 50+ anonymised tickets with correct
    team; hold out tickets not in the KB) before trusting thresholds.
  * Shadow rollout: ~1 week dry-run comparing with staff decisions, then
    notes-only, then team moves.
  * Data-policy decision: chat provider is currently Groq (hosted) for
    routing/drafts and KB generation was run partly on Groq, partly local.
    Ticket text leaves the machine when a hosted model is used. Decide
    explicitly before production; local-only is the privacy-safe default.
  * Headless model serving on an always-on host (Ollama or LM Studio
    headless) instead of a laptop GUI app; service/Docker with restart.

SETUP
-----
  python3 -m venv .venv
  ./.venv/bin/pip install requests python-dotenv numpy pandas certifi
  cp .env.example .env   # then fill in keys; never commit .env

Local servers expected:
  * LM Studio on http://localhost:1234/v1 - embedding model
    (text-embedding-nomic-embed-text-v1.5) must be loaded for kb.py/draft.py.
  * Chat model via LLM_* in .env (Groq currently; any OpenAI-compatible
    server works through llm.py).
  * KB generation model via API_BASE_URL/MODEL/API_KEY, or it falls back
    to LLM_* (feedback.py does; make_kb.py honours API_BASE_URL now).
    Local option: API_BASE_URL=http://localhost:1234/v1 MODEL=gpt-oss-20b
    with --api-key "" (empty).

CONFIGURATION (.env)
--------------------
  ODOO_API_KEY
  LLM_BASE_URL (base URL only, WITHOUT /chat/completions - llm.py appends
    it), LLM_MODEL, LLM_API_KEY, LLM_JSON_MODE, LLM_TIMEOUT, LLM_MAX_TOKENS
  EMBED_BASE_URL, EMBED_MODEL, EMBED_DOC_PREFIX, EMBED_QUERY_PREFIX
    (quote the prefixes in .env; nomic needs "search_document: " /
    "search_query: " with trailing space), EMBED_CACHE
  KB_MIN_SCORE=0.67, KB_REL_MARGIN=0.05
  make_kb/feedback model: API_BASE_URL, MODEL, API_KEY, RESPONSE_FORMAT,
    NO_THINK, MAX_OUTPUT_TOKENS, TIMEOUT_SECONDS, COL_MODULE, MODULES
  Feedback: FEEDBACK_DB, SUGGESTIONS_DIR, KB_DIR, FEEDBACK_SIM_OK=0.6,
    FEEDBACK_IGNORE_REGEX
  Agent safety: AGENT_WRITE_ENABLED (false = always dry-run),
    AGENT_STATE_DB (default agent_state.db)

DAILY COMMANDS
--------------
  Generate KB drafts:  python3 make_kb.py tickets.csv --out-dir kb_draft
                       (skips tickets already generated; re-run resumes)
  Review queue:        python3 approve.py --list
  Approve:             python3 approve.py 09246   (or --all for kb_draft)
  Reject:              python3 approve.py --reject 09246
  Check retrieval:     python3 kb.py "ticket text here"
  Check a draft:       python3 draft.py "ticket text here"
  Agent one ticket:    python3 agent.py --ticket ODOO_ID [--write]
                       (note: ODOO_ID is the internal id, not ticket_ref)
  Agent continuous:    python3 agent.py --watch --write
                       (KB reloads automatically when kb/ changes;
                       restart the process only after code changes)
  Routing accuracy:    python3 eval.py
  Feedback (daily):    python3 feedback.py [--report | --check-fields]
                       Suggested cron on weekday mornings.
  Guidance tests:      python3 test_guidance.py

RUNBOOK
-------
Restart agent: stop the --watch process and start it again. KB changes do
  NOT need a restart any more (auto-reload); code changes do. Check
  agent.log if it misbehaves. Emergency stop for writes without stopping
  the watcher: set AGENT_WRITE_ENABLED=false in .env and restart (or just
  run without --write).
Key rotation: create the new key (Odoo user preferences / Groq console),
  update .env, restart agent (it reads .env at start), verify with
  python3 llm.py and python3 feedback.py --check-fields, then revoke the
  old key. Never commit .env; rotate immediately if a key was ever pasted
  into chat/git.
Adding KB entries: export tickets to CSV -> make_kb.py into kb_draft ->
  skim each entry (no person/company names, no document/account numbers,
  customer steps only where the customer can do them) -> approve.py.
  Entries are live the moment they land in kb/ (watcher reloads within
  one poll). Feedback suggestions land in kb_suggestions/ the same way.
Backups: back up kb/, agent_state.db and feedback.db (and .env in a
  secrets store, not git). kb_archive/ holds replaced versions.
Troubleshooting:
  * "Cannot reach the embedding server" -> start LM Studio, load the
    embedding model.
  * Odoo poll warnings in agent.log -> network/Odoo outage; watcher keeps
    retrying and alerts at ERROR after 5 failed polls.
  * Groq 429s during make_kb -> built-in 60s backoff now; re-running
    make_kb.py resumes (skips saved entries). Local generation avoids
    rate limits but gpt-oss-20b takes ~3-6 min per ticket on this laptop.
  * Wrong team suggested -> check that team's Odoo description; routing
    reads it verbatim. Re-run eval.py after editing.

KNOWN LIMITATIONS
-----------------
  * Model confidence is overconfident; treat 0.8 as a rough signal and
    review shadow-mode disagreements with staff before enabling moves.
  * Feedback similarity is lexical (threshold 0.6); replies sent outside
    Odoo are invisible; only tickets drafted after record_draft existed
    are tracked.
  * Drafts from entries without customer steps are mostly generic
    (acknowledge + ask for information) - by design, per KB format.
  * body_is_html is deprecated in some Odoo discussions - re-check after
    any Odoo upgrade. helpdesk.stage has no is_close on saas-20.1;
    closure detection uses close_date.

FILE MAP
--------
  agent.py      runtime watcher (poll, route, draft, note, retry cap,
                logging, kill-switch, SQLite state, KB auto-reload)
  helpers.py    Odoo JSON-2 client + choose_team routing
  llm.py        single OpenAI-compatible chat adapter (run for conn test)
  kb.py         KB loading, embeddings + cache, search with thresholds
  draft.py      customer-safe drafting from matched entries only
  make_kb.py    CSV -> KB draft entries (clean, redact, generate, guard)
  approve.py    queue -> kb/ approval with metadata stamps + archiving
  feedback.py   closed-ticket comparison -> kb_suggestions/ (+ review.txt)
  eval.py       labelled routing cases incl. prompt-injection case
  test_guidance.py  customer-guidance guardrail regression tests
  kb/           approved entries (live). kb_draft/, kb_suggestions/,
                kb_rejected/, kb_archive/ are the workflow queues.

CHANGES MADE 2026-12-15 (this session)
---------------------------------------
Fixes: broken indentation in agent.py; record_draft was imported but never
called (feedback loop could never record drafts); LLM_BASE_URL had a
doubled /chat/completions path; feedback.py now falls back to LLM_* model
settings; make_kb.py honours API_BASE_URL before prompting and backs off
60s on HTTP 429; guidance guardrail now also strips time promises.
Built: KB for all 60 CSV tickets (57 approved total), both test-team
descriptions, eval 11/11, retrieval 7/7 synthetic checks. Hardened per
above. .gitignore now covers state, DBs, queues, logs (note: some
__pycache__ files are already tracked in git - untrack with
"git rm -r --cached __pycache__" when convenient).
