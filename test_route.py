import time
from helpers import call, strip_html, choose_team

teams = call("helpdesk.team", "search_read", domain=[], fields=["name", "description"])
tickets = call("helpdesk.ticket", "search_read", domain=[], fields=["name", "description", "team_id"],
               order="id desc", limit=5)

for t in tickets:
    text = f"{t['name']}\n{strip_html(t['description'])}"
    print(t["id"], "|", t["name"], "->", choose_team(text, teams))
    time.sleep(2)