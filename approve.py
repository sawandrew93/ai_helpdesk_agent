"""Moves reviewed entries into kb/ and stamps status and date, so you never edit the files by hand.

  python3 approve.py --list                  # what is waiting (kb_draft/ and kb_suggestions/)
  python3 approve.py 09246 09179             # approve specific tickets
  python3 approve.py --all                   # approve everything waiting in kb_draft/
  python3 approve.py --all --suggestions     # ...and everything in kb_suggestions/ too
  python3 approve.py --reject 09246          # move to kb_rejected/ (never loaded)
"""
import argparse
import datetime
import os
import re
import shutil
import time

KB_DIR = "kb"
QUEUES = ["kb_draft", "kb_suggestions"]
ARCHIVE = "kb_archive"
REJECTED = "kb_rejected"
PLACEHOLDER = re.compile(r"\[(?:REDACTED|EMAIL|IP|PHONE|CARD)\]")


def names(folder):
    return sorted(f for f in os.listdir(folder) if f.endswith(".md")) if os.path.isdir(folder) else []


def title_of(path):
    with open(path, encoding="utf-8") as f:
        return f.readline().lstrip("# ").strip()


def key(name):
    return os.path.splitext(name)[0].lstrip("0")


def sidecar(path):
    return os.path.splitext(path)[0] + ".review.txt"


def put_away(path, destination):
    os.makedirs(destination, exist_ok=True)
    shutil.move(path, os.path.join(destination, os.path.basename(path)))


def finish_sidecar(src):
    side = sidecar(src)
    if os.path.exists(side):
        put_away(side, os.path.join(os.path.dirname(src), "_done"))


def approve(folder, name, force):
    src = os.path.join(folder, name)
    with open(src, encoding="utf-8") as f:
        text = f.read()
    if PLACEHOLDER.search(text) and not force:
        print(f"HELD     {name}: contains redaction placeholders (fix it, or use --force)")
        return
    text = re.sub(r"^status:.*$", "status: approved", text, count=1, flags=re.M)
    text = re.sub(r"^last_reviewed:.*$", f"last_reviewed: {datetime.date.today().isoformat()}", text, count=1, flags=re.M)
    os.makedirs(KB_DIR, exist_ok=True)
    dst = os.path.join(KB_DIR, name)
    if os.path.exists(dst):                                  # same ticket number: keep the old version
        os.makedirs(ARCHIVE, exist_ok=True)
        shutil.move(dst, os.path.join(ARCHIVE, f"{os.path.splitext(name)[0]}.{time.strftime('%Y%m%d%H%M%S')}.md"))
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.remove(src)
    finish_sidecar(src)
    print(f"APPROVED {name}: {title_of(dst)}")


def reject(folder, name):
    src = os.path.join(folder, name)
    put_away(src, REJECTED)
    finish_sidecar(src)
    print(f"REJECTED {name}")


def main():
    ap = argparse.ArgumentParser(description="Approve or reject knowledge base entries.")
    ap.add_argument("tickets", nargs="*", help="ticket numbers to act on")
    ap.add_argument("--all", action="store_true", help="act on everything waiting in kb_draft/")
    ap.add_argument("--suggestions", action="store_true", help="with --all: include kb_suggestions/")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--reject", action="store_true")
    ap.add_argument("--force", action="store_true", help="approve even if placeholders remain")
    args = ap.parse_args()

    if args.list or not (args.tickets or args.all):
        for folder in QUEUES:
            waiting = names(folder)
            print(f"\n{folder}/  ({len(waiting)} waiting)")
            for n in waiting:
                print(f"  {os.path.splitext(n)[0]:<10} {title_of(os.path.join(folder, n))}")
        return

    folders = QUEUES if (args.suggestions or args.tickets) else QUEUES[:1]
    wanted = {t.lstrip("0") for t in args.tickets}
    targets = [(f, n) for f in folders for n in names(f) if args.all or key(n) in wanted]
    missing = wanted - {key(n) for _, n in targets}
    for m in sorted(missing):
        print(f"NOT FOUND {m}")
    for folder, name in targets:
        reject(folder, name) if args.reject else approve(folder, name, args.force)


if __name__ == "__main__":
    main()
