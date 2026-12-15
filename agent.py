import json, time, html, argparse, os, logging, sqlite3
from helpers import call, strip_html, choose_team
from draft import draft_reply
from feedback import record_draft
import kb

STATE_DB = os.getenv("AGENT_STATE_DB", "agent_state.db")
LEGACY_STATE_FILE = "state.json"   # migrated into SQLite on first load, then ignored
CONFIDENCE_THRESHOLD = 0.8      # below this, the ticket is NOT moved to another team
MAX_ATTEMPTS = 3                # give up on a ticket after this many failures so the queue cannot stall
POLL_SECONDS = 60
NOTE_MARKER = "AI draft (review before sending)"

def _state_conn():
    con = sqlite3.connect(STATE_DB)
    con.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)")
    con.commit()
    return con

def load_state():
    con = _state_conn()
    row = con.execute("SELECT value FROM state WHERE key='data'").fetchone()
    con.close()
    if row:
        return json.loads(row[0])
    state = {}
    if os.path.exists(LEGACY_STATE_FILE):   # one-time migration from the old flat file
        try:
            state = json.load(open(LEGACY_STATE_FILE))
        except Exception:
            state = {}
    save_state(state)
    return state

def save_state(state):
    con = _state_conn()
    con.execute("INSERT OR REPLACE INTO state VALUES ('data', ?)", (json.dumps(state),))
    con.commit()
    con.close()

def kb_stamp():
    """Newest modification time across kb/*.md; detects newly approved entries without a restart."""
    if not os.path.isdir(kb.KB_DIR):
        return 0.0
    latest = 0.0
    for name in os.listdir(kb.KB_DIR):
        if name.endswith(".md"):
            latest = max(latest, os.path.getmtime(os.path.join(kb.KB_DIR, name)))
    return latest

def get_ticket_text(t):
    text = strip_html(t.get("description"))
    if not text:   # tickets created from email may keep the customer text in the first message
        try:
            msgs = call("mail.message", "search_read",
                        domain=[("model", "=", "helpdesk.ticket"), ("res_id", "=", t["id"]),
                                ("message_type", "=", "email")],
                        fields=["body"], order="id asc", limit=1)
            if msgs:
                text = strip_html(msgs[0]["body"])
        except Exception as e:
            print("  (could not read first message:", e, ")")
    return f"{t['name']}\n{text}".strip()

def already_processed(ticket_id):
    n = call("mail.message", "search_count",
             domain=[("model", "=", "helpdesk.ticket"), ("res_id", "=", ticket_id),
                     ("body", "ilike", NOTE_MARKER)])
    return n > 0

def process_ticket(t, teams, write):
    print(f"\nTicket {t['id']}: {t['name']}")
    if already_processed(t["id"]):
        print("  already has an AI note, skipping")
        return
    text = get_ticket_text(t)
    route = choose_team(text, teams)
    draft = draft_reply(text)

    team_names = {x["id"]: x["name"] for x in teams}
    current = t["team_id"][0] if t.get("team_id") else None
    suggested = route.get("team_id")
    confident = suggested is not None and route.get("confidence", 0) >= CONFIDENCE_THRESHOLD
    move = confident and suggested != current

    esc = html.escape
    parts = [f"<p><b>{NOTE_MARKER}</b></p>"]
    if suggested is not None:
        line = (f"Suggested team: {team_names[suggested]} (confidence {route['confidence']:.2f}). "
                f"{route.get('reason', '')}")
        if not confident:
            line += " Confidence is low, so the team was NOT changed."
        parts.append(f"<p><i>{esc(line)}</i></p>")
    if not draft.get("can_answer"):
        parts.append("<p><i>No matching knowledge base entry found. Please check before replying.</i></p>")
    parts.append("<hr/><p><b>Draft reply (copy below)</b></p>")
    parts.append("<p>" + esc(draft.get("reply", "")).replace("\n", "<br/>") + "</p><hr/>")
    
    matches = draft.get("matches", [])
    used = set(draft.get("sources", []))
    best = next((m for m in matches if m["ticket"] in used), None)
    if best:
        parts.append("<p><b>Internal analysis (not for the customer)</b></p>")
        parts.append(f"<p>Best match: ticket {esc(best['ticket'])}, {esc(best['title'])} "
                     f"(similarity {best['score']:.2f})</p>")
        if best["cause"] and best["cause"] != "Not stated":
            parts.append(f"<p><i>Likely cause:</i> {esc(best['cause'])}</p>")
        if best["internal_steps"]:
            parts.append("<p><i>Internal steps:</i></p><ol>"
                         + "".join(f"<li>{esc(s)}</li>" for s in best["internal_steps"]) + "</ol>")
        others = [f"{x['ticket']} ({x['score']:.2f})" for x in matches if x is not best]
        if others:
            parts.append("<p><i>Other similar tickets:</i> " + esc(", ".join(others)) + "</p>")
    note = "".join(parts)

    print(f"  route: {route}")
    print(f"  will move team: {move}")
    print(f"  draft can_answer={draft.get('can_answer')}, sources={draft.get('sources')}")
    print("  " + draft.get("reply", "").replace("\n", "\n  "))

    if write:
        if move:
            call("helpdesk.ticket", "write", ids=[t["id"]], vals={"team_id": suggested})
        call("helpdesk.ticket", "message_post", ids=[t["id"]], body=note, body_is_html=True,
             message_type="comment", subtype_xmlid="mail.mt_note")
        record_draft(t["id"], draft, route)
        print("  -> written to Odoo")
    else:
        print("  (dry run: nothing written)")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticket", type=int, help="process one ticket id")
    ap.add_argument("--watch", action="store_true", help="poll for new tickets")
    ap.add_argument("--write", action="store_true", help="actually write to Odoo (default is a dry run)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S",
                        handlers=[logging.FileHandler("agent.log"), logging.StreamHandler()])
    write = args.write
    if os.getenv("AGENT_WRITE_ENABLED", "true").strip().lower() in ("false", "0", "no", "off"):
        if write:
            logging.warning("AGENT_WRITE_ENABLED is off: forcing dry-run (--write ignored).")
        write = False

    teams = call("helpdesk.team", "search_read", domain=[], fields=["name", "description"])
    fields = ["name", "description", "team_id"]

    if args.ticket:
        for t in call("helpdesk.ticket", "search_read", domain=[("id", "=", args.ticket)], fields=fields):
            process_ticket(t, teams, write)
        return

    if args.watch:
        state = load_state()
        if "last_id" not in state:   # first run: ignore existing tickets, handle only new ones
            top = call("helpdesk.ticket", "search_read", domain=[], fields=["id"], order="id desc", limit=1)
            state["last_id"] = top[0]["id"] if top else 0
            save_state(state)
            logging.info(f"First run: starting after ticket {state['last_id']}")
        logging.info(f"Watching every {POLL_SECONDS}s (write={write}). Ctrl+C to stop.")
        stamp = kb_stamp()
        poll_failures = 0
        while True:
            try:
                new = call("helpdesk.ticket", "search_read", domain=[("id", ">", state["last_id"])],
                           fields=fields, order="id asc", limit=20)
            except Exception as e:
                poll_failures += 1
                logging.warning(f"Poll failed ({poll_failures} in a row): {e}")
                if poll_failures >= 5:
                    logging.error("Odoo unreachable for several polls; check network and Odoo status.")
                time.sleep(POLL_SECONDS)
                continue
            poll_failures = 0
            current_stamp = kb_stamp()
            if current_stamp != stamp:
                try:
                    if kb.reload_kb():
                        logging.info("Knowledge base reloaded (%d entries).", len(kb.ENTRIES))
                        stamp = current_stamp
                except Exception as e:
                    logging.warning(f"KB reload failed, will retry next poll: {e}")
            for t in new:
                attempts = state.setdefault("attempts", {})
                try:
                    process_ticket(t, teams, write)
                except Exception as e:
                    n = attempts.get(str(t["id"]), 0) + 1
                    attempts[str(t["id"])] = n
                    logging.warning(f"ERROR on ticket {t['id']} (attempt {n}/{MAX_ATTEMPTS}): {e}")
                    if n >= MAX_ATTEMPTS:
                        logging.error(f"SKIPPING ticket {t['id']} after {MAX_ATTEMPTS} failures. It will not be retried.")
                        del attempts[str(t["id"])]
                        state["last_id"] = t["id"]
                        save_state(state)
                        continue
                    save_state(state)
                    break
                attempts.pop(str(t["id"]), None)
                state["last_id"] = t["id"]
                save_state(state)
            time.sleep(POLL_SECONDS)

if __name__ == "__main__":
    main()
