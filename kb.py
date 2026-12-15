"""Loads approved knowledge base entries (kb/*.md) and finds the ones that match a ticket.
Embeddings come from a local OpenAI-compatible server (LM Studio by default).

  python3 kb.py "text of a ticket"      # show the best matches and their scores
"""
import glob
import os
import re
import sys
import hashlib
import json

import numpy as np
import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

KB_DIR = "kb"
EMBED_BASE_URL = os.getenv("EMBED_BASE_URL", "http://localhost:1234/v1").rstrip("/")
EMBED_MODEL = os.getenv("EMBED_MODEL", "")
DOC_PREFIX = os.getenv("EMBED_DOC_PREFIX", "")
QUERY_PREFIX = os.getenv("EMBED_QUERY_PREFIX", "")
MIN_SCORE = float(os.getenv("KB_MIN_SCORE", "0.35"))   # tune after checking real scores
REL_MARGIN = float(os.getenv("KB_REL_MARGIN", "0.15"))   # drop matches this far below the best one


# ---------- embeddings ----------
def pick_model():
    if EMBED_MODEL:
        return EMBED_MODEL
    try:
        data = requests.get(f"{EMBED_BASE_URL}/models", timeout=15).json().get("data", [])
    except requests.exceptions.RequestException:
        raise SystemExit(f"Cannot reach the embedding server at {EMBED_BASE_URL}. Start the LM Studio server.")
    ids = [m["id"] for m in data]
    embed_ids = [i for i in ids if "embed" in i.lower()]
    if len(embed_ids) == 1:
        return embed_ids[0]
    raise SystemExit(f"Set EMBED_MODEL in .env. Models found on the server: {ids}")


MODEL_ID = pick_model()


def embed(texts, prefix=""):
    vectors = []
    for i in range(0, len(texts), 16):
        batch = [prefix + t for t in texts[i:i + 16]]
        try:
            r = requests.post(f"{EMBED_BASE_URL}/embeddings", json={"model": MODEL_ID, "input": batch}, timeout=120)
        except requests.exceptions.ConnectionError:
            raise SystemExit(f"Cannot reach the embedding server at {EMBED_BASE_URL}. "
                             "Start the LM Studio server and load the embedding model.")
        if not r.ok:
            raise SystemExit(f"Embedding request failed (HTTP {r.status_code}): {r.text[:300]}")
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        vectors.extend(d["embedding"] for d in data)
    arr = np.array(vectors, dtype=np.float32)
    return arr / np.maximum(np.linalg.norm(arr, axis=1, keepdims=True), 1e-12)


# ---------- entry parsing ----------
def _text(sections, prefix):
    for key, lines in sections.items():
        if key.startswith(prefix):
            return "\n".join(lines).strip()
    return ""


def _steps(text):
    steps = [re.sub(r"^\d+\.\s*", "", ln).strip() for ln in text.splitlines() if ln.strip()]
    return [s for s in steps if s.lower() != "(none)"]


def parse_entry(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    text = open(path, encoding="utf-8").read()
    lines = text.splitlines()
    title = lines[0].lstrip("# ").strip() if lines else stem
    meta = dict(re.findall(r"^(ticket|module|status|last_reviewed):[ \t]*(.*)$", text, re.M))

    sections, current = {}, None
    for ln in lines[1:]:
        if ln.startswith("## "):
            current = ln[3:].strip().lower()
            sections[current] = []
        elif current is not None:
            sections[current].append(ln)

    error_text, symptom_lines = "", []
    for ln in _text(sections, "symptoms").splitlines():
        m = re.match(r"error text:\s*(.*)", ln, re.I)
        if m:
            error_text = m.group(1).strip()
        else:
            symptom_lines.append(ln)
    if error_text.lower() in ("(none)", "none"):
        error_text = ""

    return {
        "id": stem,
        "ticket": meta.get("ticket", "").strip() or stem,
        "title": title,
        "module": meta.get("module", "").strip(),
        "status": meta.get("status", "").strip().lower(),
        "symptoms": "\n".join(symptom_lines).strip(),
        "error_text": error_text,
        "info_to_request": _text(sections, "information to request"),
        "cause": _text(sections, "likely cause"),
        "customer_steps": _steps(_text(sections, "steps the customer")),
        "internal_steps": _steps(_text(sections, "internal resolution")),
        "guidance": _text(sections, "customer-safe reply"),
        "notes": _text(sections, "notes"),
    }


def load_entries():
    """Everything in kb/ is live. Entries are approved by moving them there (see approve.py)."""
    return [parse_entry(p) for p in sorted(glob.glob(os.path.join(KB_DIR, "*.md")))]

def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


CACHE_FILE = os.getenv("EMBED_CACHE", ".kb_embeddings.json")


def embed_documents(texts):
    """Embed entries, reusing saved vectors for text that hasn't changed."""
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    keys = [hashlib.sha256(f"{MODEL_ID}|{DOC_PREFIX}|{t}".encode("utf-8")).hexdigest() for t in texts]
    missing = [i for i, k in enumerate(keys) if k not in cache]
    if missing:
        new_vectors = embed([texts[i] for i in missing], DOC_PREFIX)
        for i, vec in zip(missing, new_vectors):
            cache[keys[i]] = vec.tolist()
    cache = {k: cache[k] for k in keys}              # drop vectors of deleted or edited entries
    if missing or len(cache) != len(keys):
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    print(f"kb: {len(texts) - len(missing)} vectors from cache, {len(missing)} newly embedded")
    return np.array([cache[k] for k in keys], dtype=np.float32)

# ---------- index ----------
ENTRIES = load_entries()
if not ENTRIES:
    raise SystemExit(f"No approved entries found in '{KB_DIR}/'. Set 'status: approved' in reviewed files and copy them there.")

# Search on what a customer would write: title, symptoms and error text (not the cause or internal steps)
EMB = embed_documents([f"{e['title']}\n{e['symptoms']}\n{e['error_text']}".strip() for e in ENTRIES])
NORM_ERRORS = [norm(e["error_text"]) for e in ENTRIES]
print(f"kb: {len(ENTRIES)} approved entries loaded (embedding model: {MODEL_ID})")


def reload_kb():
    """Re-read kb/ and refresh the in-memory index in place, so a long-running watcher picks up
    newly approved entries without a restart. Keeps the old index if anything fails."""
    global ENTRIES, EMB, NORM_ERRORS
    entries = load_entries()
    if not entries:
        print("kb: reload skipped, no entries in kb/ (keeping current index)")
        return False
    emb = embed_documents([f"{e['title']}\n{e['symptoms']}\n{e['error_text']}".strip() for e in entries])
    ENTRIES, EMB = entries, emb
    NORM_ERRORS = [norm(e["error_text"]) for e in ENTRIES]
    print(f"kb: {len(ENTRIES)} approved entries loaded (embedding model: {MODEL_ID})")
    return True


def search(query, k=3, min_score=None, margin=None):
    min_score = MIN_SCORE if min_score is None else min_score
    margin = REL_MARGIN if margin is None else margin
    q = embed([query], QUERY_PREFIX)[0]
    scores = EMB @ q
    nq = norm(query)
    results = []
    for i, entry in enumerate(ENTRIES):
        score = float(scores[i])
        if len(NORM_ERRORS[i]) >= 15 and NORM_ERRORS[i] in nq:
            score += 0.3                      # the ticket quotes this entry's exact error message
        results.append({**entry, "score": score})
    results.sort(key=lambda r: -r["score"])   # best match first
    if results:
        top = results[0]["score"]
        results = [r for r in results if r["score"] >= min_score and r["score"] >= top - margin]
    return results[:k]


if __name__ == "__main__":
    query = " ".join(sys.argv[1:]) or input("Ticket text: ")
    # Show the best 8 with no filtering, so you can see the real scores when tuning thresholds
    for r in search(query, k=8, min_score=0.0, margin=1.0):
        print(f"{r['score']:.2f}  {r['ticket']}  {r['title']}")
