from dotenv import load_dotenv
load_dotenv()
import os, requests

BASE = "https://northstar2.odoo.com/json/2"
HEADERS = {"Authorization": f"bearer {os.environ['ODOO_API_KEY']}"}

def call(model, method, **payload):
    r = requests.post(f"{BASE}/{model}/{method}", headers=HEADERS, json=payload, timeout=30)
    r.raise_for_status()
    return r.json()

teams = call("helpdesk.team", "search_read", domain=[], fields=["name"])
print(teams)

tickets = call("helpdesk.ticket", "search_read",
               domain=[], fields=["name", "description", "partner_id", "team_id", "create_date"],
               order="id desc", limit=5)
print(tickets)