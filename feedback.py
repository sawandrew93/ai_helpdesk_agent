"""Feedback loop. When a ticket is closed, compare the reply staff actually sent with the AI draft
and queue a suggested knowledge base entry for human review. Nothing here touches kb/.

  python3 feedback.py                  # analyse tickets closed since the last run
  python3 feedback.py --report         # statistics
  python3 feedback.py --check-fields   # check this Odoo version has the fields we rely on
  python3 feedback.py --ticket 123     # analyse one Odoo ticket id now, even if it is not closed

agent.py calls record_draft() after it posts a note.
"""
import argparse
import difflib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from helpers import call

DB_FILE = os.getenv("FEEDBACK_DB", "feedback.db")
SUGGESTIONS_DIR = os.getenv("SUGGESTIONS_DIR", "kb_suggestions")
KB_DIR = os.getenv("KB_DIR", "kb")
NOTE_MARKER = "AI draft (review before sending)"      # must match agent.py
SIM_OK = float(os.getenv("FEEDBACK_SIM_OK", "0.6"))   # draft and reply at least this similar: the draft was fine
MAX_ATTEMPTS = 3
FAILED_FILE = "failed_feedback.txt"
# Automatic acknowledgements and closing mails are not "the reply"; adjust the pattern to your templates.
IGNORE_REPLY = re.compile(os.getenv(
    "FEEDBACK_IGNORE_REGEX",
    r"we have received your support request|has been created for you|closed your ticket|your ticket .{0,80}has been closed"),
    re.I)

SCHEMA = """CREATE TABLE IF NOT EXISTS drafts (
    ticket_id INTEGER PRIMARY KEY, created TEXT, draft TEXT, can_answer INTEGER, sources TEXT, matches TEXT,
    team_id INTEGER, confidence REAL, status TEXT DEFAULT 'open', attempts INTEGER DEFAULT 0,
    closed_at TEXT, similarity REAL, verdict TEXT, suggestion TEXT, note TEXT)"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _run(sql, args=()):
    con = sqlite3.connect(DB_FILE)
    con.row_factory = sqlite3.Row
    try:
        con.execute(SCHEMA)
        rows = con.execute(sql, args).fetchall()
        con.commit()
        return rows
    finally:
        con.close()


def record_draft(ticket_id, draft, route):
    """Called by agent.py right after it posts a note: remember what the AI proposed."""
    matches = [[m["ticket"], round(m["score"], 3)] for m in draft.get("matches", [])]
    _run("INSERT OR REPLACE INTO drafts (ticket_id, created, draft, can_answer, sources, matches, team_id, "
         "confidence, status) VALUES (?,?,?,?,?,?,?,?, 'open')",
         (ticket_id, now(), draft.get("reply", ""), int(bool(draft.get("can_answer"))),
          json.dumps(draft.get("sources", [])), json.dumps(matches), route.get("team_id"), route.get("confidence")))


# ---------- reuse of make_kb.py (imported only when needed, so agent.py stays light) ----------
_mk = None


def mk():
    global _mk
    if _mk is None:
        import make_kb
        _mk = make_kb
    return _mk


# ---------- Odoo ----------
_fields = {}


def existing_fields(model, wanted):
    if model not in _fields:
        _fields[model] = set(call(model, "fields_get", attributes=["type"]))
    return [f for f in wanted if f in _fields[model]]


def staff_partner_ids():
    users = call("res.users", "search_read", domain=[("share", "=", False)], fields=["partner_id"])
    return {u["partner_id"][0] for u in users if u.get("partner_id")}


def internal_subtypes():
    rows = call("mail.message.subtype", "search_read", domain=[], fields=["internal"])
    return {r["id"] for r in rows if r.get("internal")}


def closed_ids(ids):
    fields = existing_fields("helpdesk.ticket", ["stage_id", "close_date"])
    if not fields:
        raise SystemExit("Cannot tell which tickets are closed. Run: python3 feedback.py --check-fields")
    rows = call("helpdesk.ticket", "search_read", domain=[("id", "in", ids)], fields=fields)
    stage_ids = list({r["stage_id"][0] for r in rows if r.get("stage_id")})
    closing = set()
    if stage_ids:
        try:
            if existing_fields("helpdesk.stage", ["is_close"]):
                closing = {s["id"] for s in call("helpdesk.stage", "search_read",
                                                 domain=[("id", "in", stage_ids), ("is_close", "=", True)], fields=["id"])}
        except requests.exceptions.HTTPError:
            pass
    return [r["id"] for r in rows
            if (r.get("stage_id") and r["stage_id"][0] in closing) or r.get("close_date")]


def fetch_ticket(tid):
    fields = existing_fields("helpdesk.ticket", ["name", "description", "ticket_ref"])
    rows = call("helpdesk.ticket", "search_read", domain=[("id", "=", tid)], fields=fields)
    return rows[0] if rows else None


def ticket_number(t):
    ref = str(t.get("ticket_ref") or "").strip()
    return ref.zfill(5) if ref.isdigit() else (ref or str(t["id"]).zfill(5))


def fetch_messages(tid):
    return call("mail.message", "search_read",
                domain=[("model", "=", "helpdesk.ticket"), ("res_id", "=", tid),
                        ("message_type", "in", ["comment", "email", "email_outgoing"])],
                fields=["body", "author_id", "subtype_id"], order="id asc")


# ---------- reading and comparing messages ----------
def plain(html_text):
    return "\n".join(mk().to_lines(html_text or ""))


def split_messages(msgs, staff, internal):
    """Return (replies sent to the customer by staff, every message in order as plain text)."""
    replies, everything = [], []
    for m in msgs:
        text = plain(m.get("body"))
        if not text or NOTE_MARKER in text or IGNORE_REPLY.search(text):
            continue
        everything.append(text)
        author = m["author_id"][0] if m.get("author_id") else None
        is_internal = bool(m.get("subtype_id")) and m["subtype_id"][0] in internal
        if author in staff and not is_internal:
            replies.append(text)
    return replies, everything


def clean_text(text):
    m = mk()
    return m.norm(" ".join(m.clean_message(line) for line in m.to_lines(text)))


def similarity(draft, replies):
    d = clean_text(draft)
    return max((difflib.SequenceMatcher(None, d, clean_text(r)).ratio() for r in replies), default=0.0)


# ---------- suggestion generation ----------
def make_config():
    """Same server settings as make_kb.py (API_BASE_URL, MODEL, API_KEY in .env).
    Falls back to the runtime agent settings LLM_BASE_URL / LLM_MODEL / LLM_API_KEY."""
    m = mk()
    base = os.getenv("API_BASE_URL", "").rstrip("/")
    if not base:
        base = os.getenv("LLM_BASE_URL", "").rstrip("/")
    if not base and os.getenv("LOCAL_HOST"):
        host = re.sub(r"^https?://", "", os.getenv("LOCAL_HOST")).rstrip("/")
        base = f"http://{host}:{os.getenv('LOCAL_PORT', '11434')}/v1"
    base = base or "http://localhost:11434/v1"
    headers = {"Content-Type": "application/json"}
    api_key = os.getenv("API_KEY") or os.getenv("LLM_API_KEY")
    if api_key and base.startswith("https"):
        headers["Authorization"] = f"Bearer {api_key}"
    model = os.getenv("MODEL") or os.getenv("LLM_MODEL", "")
    if not model:
        models = m.list_models(base, headers)
        if len(models) != 1:
            raise SystemExit(f"Set MODEL in .env. Models found on the server: {models}")
        model = models[0]
    setting = os.getenv("NO_THINK", "auto").lower()
    no_think = ("qwen3" in model.lower()) if setting == "auto" else setting == "true"
    return {"url": f"{base}/chat/completions", "model": model, "headers": headers,
            "response_format": os.getenv("RESPONSE_FORMAT", "json_schema").lower(),
            "no_think": no_think, "module_col": ""}


def llm_context(ctx):
    if "config" not in ctx:
        import certifi
        ctx["config"] = make_config()
        session = requests.Session()
        session.verify = certifi.where() if ctx["config"]["url"].startswith("https") else False
        ctx["session"] = session
    return ctx["config"], ctx["session"]


def write_review(path, tid, row, sim, replies, sources):
    m = mk()
    sim_text = "n/a (no customer-visible reply found in Odoo)" if sim is None else f"{sim:.2f}"
    matches = ", ".join(f"{a} ({b})" for a, b in json.loads(row["matches"] or "[]")) or "none"
    lines = [f"Odoo ticket id: {tid}",
             f"Similarity between the AI draft and the reply sent: {sim_text}",
             f"Draft had a matching entry: {bool(row['can_answer'])}",
             f"Entries the draft used: {', '.join(sources) or 'none'}",
             f"Closest matches when drafted: {matches}", "",
             "----- AI DRAFT -----", m.redact(row["draft"] or ""), "",
             "----- REPLIES ACTUALLY SENT TO THE CUSTOMER -----"]
    lines += [m.redact(r) + "\n" for r in replies] or ["(none found)"]
    for src in sources:
        old = os.path.join(KB_DIR, f"{src}.md")
        if os.path.exists(old):
            with open(old, encoding="utf-8") as a, open(path, encoding="utf-8") as b:
                diff = list(difflib.unified_diff(a.read().splitlines(), b.read().splitlines(),
                                                 f"existing {src}", "suggested", lineterm=""))
            lines += ["", f"----- DIFFERENCES FROM EXISTING ENTRY {src} -----"] + (diff or ["(identical)"])
            break
    with open(os.path.splitext(path)[0] + ".review.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def process(row, ctx):
    tid = row["ticket_id"]
    out = {"status": "done", "number": "", "similarity": None, "verdict": "", "suggestion": "", "note": ""}
    t = fetch_ticket(tid)
    if not t:
        return {**out, "status": "failed", "note": "ticket not found in Odoo"}
    out["number"] = ticket_number(t)
    replies, everything = split_messages(fetch_messages(tid), ctx["staff"], ctx["internal"])
    sim = similarity(row["draft"] or "", replies) if replies else None
    sources = json.loads(row["sources"] or "[]")
    out["similarity"] = sim
    out["verdict"] = "no reply found" if sim is None else ("close" if sim >= SIM_OK else "different")

    if row["can_answer"] and sources and sim is not None and sim >= SIM_OK:
        out["note"] = "draft was close to the reply sent"
        return out

    m = mk()
    config, session = llm_context(ctx)
    ticket_row = {m.COL_NUMBER: out["number"], m.COL_TITLE: t.get("name") or "",
                  m.COL_DESC: t.get("description") or "", m.COL_NOTES: "\n".join(everything)}
    res = m.process_ticket(0, ticket_row, session, config, FAILED_FILE)
    if res is None:
        return {**out, "status": "retry", "note": "entry generation failed"}
    if not res["resolution_steps"]:
        out["note"] = "no resolution found in the ticket, nothing to suggest"
        return out
    m.write_entry(res, SUGGESTIONS_DIR, "draft")
    path = m.entry_path(SUGGESTIONS_DIR, res["ticket_number"])
    write_review(path, tid, row, sim, replies, sources)
    out["suggestion"] = path
    out["note"] = "suggestion queued"
    return out


# ---------- commands ----------
def check_fields():
    checks = [("helpdesk.ticket", ["stage_id", "close_date", "ticket_ref", "description"]),
              ("helpdesk.stage", ["is_close"]),
              ("mail.message.subtype", ["internal"]),
              ("mail.message", ["author_id", "subtype_id", "message_type", "body"])]
    for model, wanted in checks:
        try:
            found = existing_fields(model, wanted)
            missing = [f for f in wanted if f not in found]
            print(f"{model}: found {found}" + (f" | MISSING {missing}" if missing else ""))
        except Exception as e:
            print(f"{model}: could not check ({e})")
    try:
        print(f"Staff partners visible to the bot user: {len(staff_partner_ids())}")
    except Exception as e:
        print(f"Could not read staff users ({e}): the bot user may need read access to users")


def report():
    rows = _run("SELECT * FROM drafts")
    if not rows:
        print("No drafts recorded yet.")
        return
    done = [r for r in rows if r["status"] == "done"]
    print(f"Drafts recorded: {len(rows)} | waiting for closure: {sum(r['status'] == 'open' for r in rows)} | "
          f"analysed: {len(done)} | failed: {sum(r['status'] == 'failed' for r in rows)}")
    print(f"Draft had a matching entry: {sum(1 for r in rows if r['can_answer'])}/{len(rows)}")
    sims = [r["similarity"] for r in done if r["similarity"] is not None]
    if sims:
        close = sum(1 for s in sims if s >= SIM_OK)
        print(f"Average similarity of draft and reply: {sum(sims) / len(sims):.2f} ({close}/{len(sims)} close)")
    print(f"Closed without a customer-visible reply in Odoo: {sum(1 for r in done if r['similarity'] is None)}")
    print(f"Suggestions queued: {sum(1 for r in done if r['suggestion'])}")
    per = {}
    for r in done:
        if r["similarity"] is not None:
            for s in json.loads(r["sources"] or "[]"):
                per.setdefault(s, []).append(r["similarity"])
    weak = sorted((sum(v) / len(v), s, len(v)) for s, v in per.items() if len(v) >= 2 and sum(v) / len(v) < SIM_OK)
    if weak:
        print("\nEntries staff often rewrite (candidates to improve):")
        for avg, s, n in weak:
            print(f"  {s}: used {n} times, average similarity {avg:.2f}")


def main():
    ap = argparse.ArgumentParser(description="Compare AI drafts with the replies staff sent and queue KB suggestions.")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--check-fields", action="store_true")
    ap.add_argument("--ticket", type=int, help="analyse one Odoo ticket id now, even if it is not closed")
    args = ap.parse_args()
    if args.report:
        return report()
    if args.check_fields:
        return check_fields()

    try:
        if args.ticket:
            rows = _run("SELECT * FROM drafts WHERE ticket_id=?", (args.ticket,))
        else:
            rows = _run("SELECT * FROM drafts WHERE status='open' ORDER BY ticket_id")
            if rows:
                closed = set(closed_ids([r["ticket_id"] for r in rows]))
                print(f"{len(closed)} of {len(rows)} waiting tickets are closed")
                rows = [r for r in rows if r["ticket_id"] in closed]
        if not rows:
            print("Nothing to analyse.")
            return
        ctx = {"staff": staff_partner_ids(), "internal": internal_subtypes()}
        for row in rows:
            out = process(row, ctx)
            attempts = row["attempts"] + 1
            status = out["status"]
            if status == "retry":
                status = "failed" if attempts >= MAX_ATTEMPTS else "open"
            _run("UPDATE drafts SET status=?, attempts=?, closed_at=?, similarity=?, verdict=?, suggestion=?, note=? "
                 "WHERE ticket_id=?",
                 (status, attempts, now(), out["similarity"], out["verdict"], out["suggestion"], out["note"],
                  row["ticket_id"]))
            sim = "n/a" if out["similarity"] is None else f"{out['similarity']:.2f}"
            print(f"Ticket {row['ticket_id']} ({out['number']}): {out['verdict'] or '-'}, similarity {sim} -> {out['note']}")
    except SystemExit as e:
        print(f"Stopped: {e}. Tickets not yet analysed stay waiting; run it again later.")
        sys.exit(1)


if __name__ == "__main__":
    main()
