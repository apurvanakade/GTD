"""The app's calls to Claude (the Messages API, through the `anthropic` SDK). Every one is optional: with no
ANTHROPIC_API_KEY (dev, tests), or when a call fails, ask_json() returns None and the feature does what the app did
without it. Nothing here raises into a route."""
import json
import logging
import os

log = logging.getLogger(__name__)
MODEL = os.environ.get("GTD_AI_MODEL") or "claude-haiku-5-5"
TIMEOUT = 10.0  # seconds per try; with RETRIES, the longest a page waits is twice this
RETRIES = 1
_client = None


def client():
    """The API client, or None without a key. Made once: `anthropic` is imported only then, so a server without a
    key never loads it. Tests replace this function with one returning a fake."""
    global _client
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(api_key=key, timeout=TIMEOUT, max_retries=RETRIES)
    return _client


def enabled():
    return client() is not None


def ask_json(system, user, schema, context=None, model=None, max_tokens=2000, timeout=None):
    """One question, answered as a dict matching `schema` (a JSON schema: an object, every property required,
    additionalProperties false), or None: no key, a failed or refused call, or an answer that isn't that JSON.
    `system` is the fixed instructions and `context` the lists that change rarely (project names…): both are cached,
    so what changes with every call (the date, the text) goes in `user`. `timeout`: seconds per try for a longer answer
    than TIMEOUT allows."""
    c = client()
    if c is None:
        return None
    if timeout:
        c = c.with_options(timeout=timeout)
    blocks = [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}} for text in (system, context) if text]
    try:
        r = c.messages.create(
            model=model or MODEL, max_tokens=max_tokens, system=blocks,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}})
        if r.stop_reason != "end_turn":  # refusal, max_tokens: no usable answer
            log.warning("ai: stopped with %s", r.stop_reason)
            return None
        answer = json.loads(next(b.text for b in r.content if b.type == "text"))
        return answer if isinstance(answer, dict) else None
    except Exception as e:  # the SDK's API and connection errors, a timeout, or JSON that isn't
        log.warning("ai: %s: %s", type(e).__name__, e)
        return None
