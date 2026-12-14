"""The one place that talks to the chat model. Works with any OpenAI-compatible server
(LM Studio, Ollama, Groq, OpenAI, OpenRouter, ...). Switch provider by editing .env.

  python3 llm.py        # quick connection test
"""
import json
import os
import re
import time

import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:1234/v1").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_JSON_MODE = os.getenv("LLM_JSON_MODE", "auto")      # auto | json_schema | json_object | none
LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT", "600"))      # seconds; local models on a CPU can be slow
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "0"))  # 0 = server default

URL = f"{LLM_BASE_URL}/chat/completions"
HEADERS = {"Content-Type": "application/json"}
if LLM_API_KEY:
    HEADERS["Authorization"] = f"Bearer {LLM_API_KEY}"

_model_cache = None
_preferred_mode = None      # remembers which JSON mode the server accepted


def _model():
    global _model_cache
    if LLM_MODEL:
        return LLM_MODEL
    if _model_cache:
        return _model_cache
    try:
        data = requests.get(f"{LLM_BASE_URL}/models", headers=HEADERS, timeout=15).json().get("data", [])
    except requests.exceptions.RequestException:
        raise RuntimeError(f"Cannot reach the AI server at {LLM_BASE_URL}. Is it running?")
    ids = [m["id"] for m in data if "embed" not in m["id"].lower()]
    if len(ids) == 1:
        _model_cache = ids[0]
        return _model_cache
    raise RuntimeError(f"Set LLM_MODEL in .env. Models found on the server: {ids}")


def _extract_json(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()
    text = re.sub(r"^```(?:json)?|```$", "", text).strip()
    if not text.startswith("{"):
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if match:
            text = match.group(0)
    return json.loads(text)


def _payload(messages, mode, schema, temperature):
    p = {"model": _model(), "messages": messages, "temperature": temperature, "stream": False}
    if LLM_MAX_TOKENS:
        p["max_tokens"] = LLM_MAX_TOKENS
    if mode == "json_schema" and schema:
        p["response_format"] = {"type": "json_schema",
                                "json_schema": {"name": "answer", "strict": True, "schema": schema}}
    elif mode == "json_object":
        p["response_format"] = {"type": "json_object"}
    return p


def chat_json(messages, schema=None, temperature=0.2):
    """Ask the model for a JSON answer and return it as a dict. Raises RuntimeError on failure.

    Servers differ in how they enforce JSON (LM Studio wants a schema, Groq prefers json_object),
    so in 'auto' mode this tries the options in turn and remembers the one that works."""
    global _preferred_mode
    modes = [LLM_JSON_MODE] if LLM_JSON_MODE != "auto" else ["json_schema", "json_object", "none"]
    if schema is None:
        modes = [m for m in modes if m != "json_schema"] or ["none"]
    if _preferred_mode in modes:
        modes = [_preferred_mode] + [m for m in modes if m != _preferred_mode]

    last_error = "unknown error"
    for mode in modes:
        for _ in range(3):
            try:
                r = requests.post(URL, json=_payload(messages, mode, schema, temperature),
                                  headers=HEADERS, timeout=LLM_TIMEOUT)
            except requests.exceptions.ConnectionError:
                raise RuntimeError(f"Cannot reach the AI server at {LLM_BASE_URL}. Is it running?")
            except requests.exceptions.ReadTimeout:
                last_error = "timeout (raise LLM_TIMEOUT or use a smaller model)"
                continue
            if r.status_code == 429:                 # rate limit (hosted free tiers)
                time.sleep(10)
                last_error = "rate limited"
                continue
            if r.status_code == 400 and mode != "none":
                last_error = f"server rejected mode '{mode}': {r.text[:200]}"
                break                                # try the next mode
            if not r.ok:
                raise RuntimeError(f"AI server error {r.status_code}: {r.text[:300]}")
            try:
                result = _extract_json(r.json()["choices"][0]["message"].get("content"))
            except (ValueError, KeyError, IndexError):
                last_error = f"invalid JSON in mode '{mode}'"
                break
            _preferred_mode = mode
            return result
    raise RuntimeError(last_error)


if __name__ == "__main__":
    print(f"Server: {LLM_BASE_URL} | model: {_model()}")
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}, "say": {"type": "string"}},
              "required": ["ok", "say"], "additionalProperties": False}
    print(chat_json([{"role": "user", "content": 'Reply with JSON only: {"ok": true, "say": "hello"}'}],
                    schema, temperature=0))
    print("JSON mode that worked:", _preferred_mode)
