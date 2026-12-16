"""Free LLM backends: local Ollama, Gemini free tier, or any CLI command."""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request


class LLMError(Exception):
    pass


def http_post(url: str, payload: dict, headers: dict | None = None, timeout: int = 300) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def complete(cfg: dict, prompt: str, post=http_post) -> str:
    prov = cfg.get("provider", "ollama")
    try:
        if prov == "ollama":
            r = post(cfg.get("url", "http://localhost:11434").rstrip("/") + "/api/generate",
                     {"model": cfg["model"], "prompt": prompt, "stream": False, "format": "json",
                      "options": {"temperature": 0.7}})
            return r["response"]
        if prov == "gemini":
            key = os.environ.get(cfg.get("key_env", "GEMINI_API_KEY"), "")
            if not key:
                raise LLMError("GEMINI_API_KEY is not set")
            r = post(f"https://generativelanguage.googleapis.com/v1beta/models/{cfg['model']}:generateContent",
                     {"contents": [{"parts": [{"text": prompt}]}],
                      "generationConfig": {"responseMimeType": "application/json", "temperature": 0.7}},
                     {"x-goog-api-key": key})
            return r["candidates"][0]["content"]["parts"][0]["text"]
        if prov == "command":
            r = subprocess.run(cfg["command"], input=prompt, capture_output=True, text=True, timeout=600)
            if r.returncode:
                raise LLMError(r.stderr[-300:])
            return r.stdout
    except LLMError:
        raise
    except Exception as e:
        raise LLMError(f"{prov} failed: {type(e).__name__}: {e}") from e
    raise LLMError(f"unknown llm provider {prov}")


def parse_json(text: str):
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("\n") + 1:] if "\n" in t else t
    start, end = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1), max(t.rfind("}"), t.rfind("]"))
    if start < 0 or end < 0:
        raise LLMError("no JSON in model output")
    return json.loads(t[start:end + 1])
