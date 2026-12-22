"""Provider layer of the assistant: the same two calls for Anthropic and for a local model.

- ``stream_text(cfg, system, messages)``: text chunks of an answer (explanation assistant).
- ``complete_json(cfg, system, user, schema)``: one answer as a dict that follows a JSON schema
  (routine and focus suggestions).

Providers (``cfg["provider"]``):

- ``anthropic``: Claude through the official SDK, as in v2 (adaptive thinking, structured output).
- ``local``: any OpenAI-compatible endpoint (``POST {base_url}/chat/completions``): Ollama
  (``http://127.0.0.1:11434/v1``), a llama.cpp server (``http://127.0.0.1:8080/v1``) or LM Studio
  (``http://127.0.0.1:1234/v1``). Text is streamed as server-sent events. JSON output uses
  ``response_format: json_schema``, which these servers turn into a grammar, so the model can only
  produce text that parses against the schema; a server that does not know json_schema gets
  ``json_object`` (JSON mode) with the schema in the system prompt instead. Nothing leaves the
  machine that runs the model.

``cfg`` is what ``assistant.AssistantConfig.load()`` returns: provider, model, api_key and, for
``local``, base_url and optionally ``fallback`` (an Anthropic cfg: provider, model, api_key). With a
fallback, a local model that cannot be reached at all (connection refused or timed out before any
answer: laptop closed, offline, Ollama not running) is replaced by Claude for that request, and the
answer starts with a short note that says so. Errors after the connection (wrong model, cut-off answer)
never fall back. Errors never raise out of ``stream_text`` (the answer ends with a short note
instead); ``complete_json`` raises ``LLMError`` (a ``ValueError``) with a short, user-facing reason.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from typing import Any, Iterable, Iterator

PROVIDERS: dict[str, dict[str, Any]] = {
    "anthropic": {"label": "Anthropic (Claude)", "default_model": "claude-sonnet-5-5",
                  "key_env": "ANTHROPIC_API_KEY"},
    "local": {"label": "Local model (OpenAI-compatible endpoint)", "default_model": "qwen3.8:27b-mlx",
              "default_base_url": "http://127.0.0.1:11434/v1", "key_env": "CMN_LOCAL_API_KEY"},
}
DEFAULT_PROVIDER = "anthropic"

LOCAL_TIMEOUT = 600.0          # a 3B model on a laptop CPU/GPU reads a long <results> block slowly
LOCAL_MAX_TOKENS = 4000        # answers are short (K2's prompt rules); room for a thinking model
LOCAL_JSON_MAX_TOKENS = 6000


def _extra_body() -> dict[str, Any]:
    """CMN_LOCAL_EXTRA_BODY: JSON merged into every local request, e.g. {"reasoning_effort": "none"}
    to switch off a model's thinking, or {"temperature": 0.2}."""
    raw = os.environ.get("CMN_LOCAL_EXTRA_BODY", "").strip()
    if not raw:
        return {}
    try:
        out = json.loads(raw)
    except ValueError:
        raise LLMError("CMN_LOCAL_EXTRA_BODY is not valid JSON")
    return out if isinstance(out, dict) else {}


class LLMError(ValueError):
    """A short reason the model gave no usable answer (shown to the user)."""


class LocalUnreachable(LLMError):
    """The local endpoint could not be reached at all (only raised when a fallback is configured)."""


def _unreachable(e: Exception) -> bool:
    import httpx
    return isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))


def fallback_note(e: Exception) -> str:
    """Short note before an answer Claude wrote because the local model was not reachable."""
    return "(The local model was not reachable, so Claude (Anthropic) answered.)\n\n"


# ---- shared helpers ----

def system_text(system: str | Iterable[dict[str, Any]]) -> str:
    """Anthropic system blocks (with cache_control) as one plain system prompt."""
    if isinstance(system, str):
        return system
    return "\n\n".join(b["text"] for b in system if b.get("type", "text") == "text")


def parse_json(text: str) -> dict[str, Any]:
    """The JSON object in a model's answer (small models sometimes wrap it in ``` fences)."""
    text = text.strip()
    try:
        out = json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise LLMError("the assistant gave no JSON")
        try:
            out = json.loads(m.group(0))
        except ValueError:
            raise LLMError("the assistant gave invalid JSON")
    if not isinstance(out, dict):
        raise LLMError("the assistant gave no JSON object")
    return out


def public_base_url(url: str) -> str:
    """The endpoint without credentials, for the settings page."""
    return re.sub(r"//[^/@]*@", "//", url)


def check_base_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+(/\S*)?$", url) or len(url) > 300:
        raise ValueError("the endpoint must be an http(s) URL, e.g. http://127.0.0.1:11434/v1")
    return url


# ---- entry points ----

def check_local(base_url: str, model: str, api_key: str = "", client: Any = None) -> dict[str, Any]:
    """Can the portal reach the endpoint, and does it serve this model? ({ok, message, models})."""
    import httpx
    cfg = {"base_url": base_url, "model": model, "api_key": api_key}
    http = _local_client(cfg, client)
    try:
        r = http.get(f"{base_url.rstrip('/')}/models", timeout=10.0)
        r.raise_for_status()
        models = sorted(str(m.get("id")) for m in (r.json().get("data") or []) if m.get("id"))
    except httpx.HTTPError as e:
        msg = _local_error(e, cfg)
        return {"ok": False, "message": f"{msg[0].upper()}{msg[1:]}.", "models": []}
    except ValueError:
        return {"ok": False, "message": "The endpoint answered, but not like an OpenAI-compatible server.",
                "models": []}
    finally:
        if client is None:
            http.close()
    if model in models:
        return {"ok": True, "message": f"Reached the endpoint; it serves {model}.", "models": models}
    listed = ", ".join(models[:8]) or "none"
    return {"ok": False, "models": models,
            "message": f"Reached the endpoint, but it has no model \"{model}\" (available: {listed})."}


# ---- warm-up of the local model ----
# A local model on a CPU needs minutes to read the long <results> block. Ollama (and llama.cpp) keep the
# start of the last prompt in memory and reuse it when the next prompt begins the same way. warm_local()
# sends the exact system prompt of a person's page once, in the background, with a one-token answer, so
# the first real question only has to read the question itself. Nothing happens for Claude.
WARM_TTL = 25 * 60              # Ollama keeps the model (and its cache) loaded for OLLAMA_KEEP_ALIVE=30m
_warm_lock = threading.Lock()
_warm: dict[str, Any] = {"key": None, "busy": False, "at": 0.0}


def warm_key(cfg: dict[str, Any], system: str | list[dict[str, Any]]) -> str:
    raw = "\x00".join([cfg.get("base_url") or "", cfg.get("model") or "", system_text(system)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def warm_local(cfg: dict[str, Any], system: str | list[dict[str, Any]], client: Any = None,
               background: bool = True) -> str:
    """Load the model and read this system prompt now. Returns what happened: "started",
    "not_local", "already_warm" or "busy" (one warm-up at a time; a later one waits for the next page)."""
    if cfg.get("provider", DEFAULT_PROVIDER) != "local":
        return "not_local"
    key = warm_key(cfg, system)
    with _warm_lock:
        if _warm["busy"]:
            return "busy"
        if _warm["key"] == key and time.monotonic() - _warm["at"] < WARM_TTL:
            return "already_warm"
        _warm.update(key=key, busy=True)

    def run() -> None:
        ok = False
        http = None
        try:
            body = {"model": cfg["model"], "stream": False, "max_tokens": 1, "temperature": 0.3,
                    "messages": [{"role": "system", "content": system_text(system)},
                                 {"role": "user", "content": "Ready?"}]}
            body.update(_extra_body())
            http = _local_client(cfg, client)
            r = http.post(_local_url(cfg), json=body)
            ok = r.status_code < 400
        except Exception:   # a failed warm-up only means the first question is slow
            ok = False
        finally:
            if client is None and http is not None:
                http.close()
            with _warm_lock:
                _warm.update(busy=False, at=time.monotonic() if ok else 0.0, key=key if ok else None)

    if background:
        threading.Thread(target=run, name="warm-local-model", daemon=True).start()
    else:
        run()
    return "started"


def stream_text(cfg: dict[str, Any], system: str | list[dict[str, Any]], messages: list[dict[str, Any]],
                client: Any = None, fallback_client: Any = None) -> Iterator[str]:
    """Text chunks of the answer. Refusals and errors end with a short note instead of raising."""
    if cfg.get("provider", DEFAULT_PROVIDER) == "local":
        try:
            yield from _local_stream(cfg, system_text(system), messages, client)
        except LocalUnreachable as e:
            fb = cfg["fallback"]
            yield fallback_note(e)
            yield from stream_claude(fallback_client or _anthropic_client(fb), fb["model"], system, messages)
    else:
        if client is None:
            client = _anthropic_client(cfg)
        yield from stream_claude(client, cfg["model"], system, messages)


def complete_json(cfg: dict[str, Any], system: str, user: str, schema: dict[str, Any],
                  client: Any = None, fallback_client: Any = None, exact_model: bool = False,
                  meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """One answer that follows ``schema`` (raises LLMError with a short reason).

    ``exact_model``: only the configured model answers. No other Claude model, and a local model never
    falls back to Claude (so nothing leaves the machine, and a stored answer's model is the true one).
    ``meta`` (a dict) receives the model that answered and the tokens used."""
    if exact_model:
        cfg = {k: v for k, v in cfg.items() if k != "fallback"}
        if cfg.get("provider", DEFAULT_PROVIDER) == "local":
            return _local_json(cfg, system, user, schema, client, meta)
        return _claude_json(cfg, system, user, schema, client, exact_model=True, meta=meta)
    if cfg.get("provider", DEFAULT_PROVIDER) == "local":
        try:
            return _local_json(cfg, system, user, schema, client)
        except LocalUnreachable:
            return _claude_json(cfg["fallback"], system, user, schema, fallback_client)
    return _claude_json(cfg, system, user, schema, client)


# ---- Anthropic ----

def _anthropic_client(cfg: dict[str, Any]) -> Any:
    import anthropic
    return anthropic.Anthropic(api_key=cfg["api_key"]) if cfg.get("api_key") else anthropic.Anthropic()


def stream_claude(client: Any, model: str, system: str | list[dict[str, Any]],
                  messages: list[dict[str, Any]]) -> Iterator[str]:
    """Text chunks of Claude's answer. Refusals and errors end with a short note instead of raising."""
    import anthropic
    try:
        with client.beta.messages.stream(
            model=model,
            max_tokens=16000,
            system=system,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            for text in stream.text_stream:
                yield text
            final = stream.get_final_message()
        if final.stop_reason == "refusal":
            yield "\n\n(The assistant could not answer this question.)"
        elif final.stop_reason == "max_tokens":
            yield "\n\n(The answer was cut off.)"
    except anthropic.AuthenticationError:
        yield "(The assistant is not set up: no valid Anthropic credentials on the server.)"
    except anthropic.RateLimitError:
        yield "(The assistant is busy. Please try again in a minute.)"
    except anthropic.APIStatusError as e:
        yield f"(The assistant failed: {e.status_code}.)"
    except anthropic.APIConnectionError:
        yield "(The assistant could not reach the Anthropic API.)"


def _claude_json(cfg: dict[str, Any], system: str, user: str, schema: dict[str, Any],
                 client: Any = None, exact_model: bool = False,
                 meta: dict[str, Any] | None = None) -> dict[str, Any]:
    import anthropic
    if client is None:
        client = _anthropic_client(cfg)
    try:
        msg = client.beta.messages.create(
            model=cfg["model"], max_tokens=8000, system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": schema}, "effort": "low"},
            **({} if exact_model else {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}),
        )
    except anthropic.AuthenticationError:
        raise LLMError("no valid Anthropic credentials (Settings → Assistant)")
    except anthropic.RateLimitError:
        raise LLMError("the assistant is busy, try again in a minute")
    except anthropic.APIStatusError as e:
        raise LLMError(f"the assistant failed ({e.status_code})")
    except anthropic.APIConnectionError:
        raise LLMError("could not reach the Anthropic API")
    if meta is not None:
        u = getattr(msg, "usage", None)
        meta.update(model=getattr(msg, "model", None) or cfg["model"],
                    input_tokens=getattr(u, "input_tokens", 0) or 0,
                    output_tokens=getattr(u, "output_tokens", 0) or 0)
    if msg.stop_reason == "refusal":
        raise LLMError("the assistant could not answer this")
    if msg.stop_reason == "max_tokens":
        raise LLMError("the assistant's answer was cut off")
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    return parse_json(text)      # LLMError with a short reason, never a raw parser message


# ---- local, OpenAI-compatible ----

def _local_client(cfg: dict[str, Any], client: Any) -> Any:
    if client is not None:
        return client
    import httpx
    headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg.get("api_key") else {}
    return httpx.Client(timeout=httpx.Timeout(LOCAL_TIMEOUT, connect=10.0), headers=headers)


def _local_url(cfg: dict[str, Any]) -> str:
    base = (cfg.get("base_url") or PROVIDERS["local"]["default_base_url"]).rstrip("/")
    return f"{base}/chat/completions"


def _local_error(e: Exception, cfg: dict[str, Any]) -> str:
    import httpx
    where = public_base_url(cfg.get("base_url") or PROVIDERS["local"]["default_base_url"])
    if isinstance(e, httpx.TimeoutException):
        return f"the local model at {where} took too long to answer"
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code == 404:
            return f"the local endpoint has no model \"{cfg['model']}\" (status 404; pulled and spelled right?)"
        return f"the local model failed (status {code})"
    return f"could not reach the local model at {where}"


def _local_stream(cfg: dict[str, Any], system: str, messages: list[dict[str, Any]],
                  client: Any = None) -> Iterator[str]:
    import httpx
    body = {"model": cfg["model"], "stream": True, "max_tokens": LOCAL_MAX_TOKENS, "temperature": 0.3,
            "messages": [{"role": "system", "content": system}, *messages]}
    try:
        body.update(_extra_body())
    except LLMError as e:
        yield f"(The assistant failed: {e}.)"
        return
    http = _local_client(cfg, client)
    finish = None
    started = False
    try:
        with http.stream("POST", _local_url(cfg), json=body) as r:
            if r.status_code >= 400:
                r.read()
                r.raise_for_status()
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    choice = (json.loads(data).get("choices") or [{}])[0]
                except ValueError:
                    continue
                text = (choice.get("delta") or {}).get("content")
                if text:
                    started = True
                    yield text
                finish = choice.get("finish_reason") or finish
    except httpx.HTTPError as e:
        if cfg.get("fallback") and not started and _unreachable(e):
            raise LocalUnreachable(_local_error(e, cfg))
        yield f"(The assistant failed: {_local_error(e, cfg)}.)"
        return
    finally:
        if client is None:
            http.close()
    if finish == "length":
        yield "\n\n(The answer was cut off.)"


def _local_json(cfg: dict[str, Any], system: str, user: str, schema: dict[str, Any],
                client: Any = None, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    import httpx
    http = _local_client(cfg, client)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    base = {"model": cfg["model"], "stream": False, "max_tokens": LOCAL_JSON_MAX_TOKENS, "temperature": 0,
            **_extra_body()}
    strict = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
    try:
        r = http.post(_local_url(cfg), json={**base, "messages": messages, "response_format": strict})
        if r.status_code == 400:
            # a server without json_schema support: JSON mode, with the schema spelled out
            hint = ("\n\nAnswer with one JSON object only, no other text, that follows this JSON schema:\n"
                    + json.dumps(schema, ensure_ascii=False))
            messages[0] = {"role": "system", "content": system + hint}
            r = http.post(_local_url(cfg), json={**base, "messages": messages,
                                                  "response_format": {"type": "json_object"}})
        r.raise_for_status()
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        if meta is not None:
            u = data.get("usage") or {}
            meta.update(model=data.get("model") or cfg["model"], input_tokens=u.get("prompt_tokens") or 0,
                        output_tokens=u.get("completion_tokens") or 0)
    except httpx.HTTPError as e:
        if cfg.get("fallback") and _unreachable(e):
            raise LocalUnreachable(_local_error(e, cfg))
        raise LLMError(_local_error(e, cfg))
    except ValueError:
        raise LLMError("the local endpoint gave no valid response")
    finally:
        if client is None:
            http.close()
    if choice.get("finish_reason") == "length":
        raise LLMError("the local model's answer was cut off")
    return parse_json((choice.get("message") or {}).get("content") or "")
