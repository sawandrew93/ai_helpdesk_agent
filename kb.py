import os, re, glob
import numpy as np
from sentence_transformers import SentenceTransformer

KB_DIR = "kb"
_model = SentenceTransformer("all-MiniLM-L6-v2")   # English. For other languages: paraphrase-multilingual-MiniLM-L12-v2

def load_chunks():
    chunks = []
    paths = glob.glob(os.path.join(KB_DIR, "*.md")) + glob.glob(os.path.join(KB_DIR, "*.txt"))
    for path in paths:
        name = os.path.basename(path)
        text = open(path, encoding="utf-8").read().strip()
        if not text:
            continue
        title = text.splitlines()[0].lstrip("# ").strip()
        buf = ""
        for para in re.split(r"\n\s*\n", text):
            para = para.strip()
            if not para:
                continue
            if len(buf) + len(para) < 800:
                buf = f"{buf}\n\n{para}" if buf else para
            else:
                chunks.append({"source": name, "title": title, "text": buf})
                buf = para
        if buf:
            chunks.append({"source": name, "title": title, "text": buf})
    return chunks

CHUNKS = load_chunks()
if not CHUNKS:
    raise SystemExit("No articles found in the kb/ folder.")
EMB = _model.encode([f"{c['title']}\n{c['text']}" for c in CHUNKS], normalize_embeddings=True)

def search(query, k=4, min_score=0.25):
    q = _model.encode([query], normalize_embeddings=True)[0]
    scores = EMB @ q
    order = np.argsort(-scores)[:k]
    return [{**CHUNKS[i], "score": float(scores[i])} for i in order if scores[i] >= min_score]