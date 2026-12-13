from dotenv import load_dotenv
load_dotenv()
import os, requests

BASE = "https://northstar2.odoo.com/json/2"
HEADERS = {"Authorization": f"bearer {os.environ['ODOO_API_KEY']}"}

def call(model, method, **payload):
    r = requests.post(f"{BASE}/{model}/{method}", headers=HEADERS, json=payload, timeout=30)
    if not r.ok:
        print(r.status_code, r.text)   # shows Odoo's error message
    r.raise_for_status()
    return r.json()

TICKET_ID = 3

# 1. Set the team (same team for now, this just proves write access)
print(call("helpdesk.ticket", "write", ids=[TICKET_ID], vals={"team_id": 1}))

# 2. Post an internal log note
print(call("helpdesk.ticket", "message_post", ids=[TICKET_ID],
           body="<p><b>AI draft (test):</b></p><p>Hello, thanks for contacting us. This is a test note.</p>",
           message_type="comment", subtype_xmlid="mail.mt_note"))