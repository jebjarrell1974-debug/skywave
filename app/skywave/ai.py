"""Shared Claude client."""
import logging

import anthropic

from . import config

log = logging.getLogger("skywave.ai")
_client: anthropic.Anthropic | None = None


def available() -> bool:
    return bool(config.ANTHROPIC_API_KEY)


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        kw = {"api_key": config.ANTHROPIC_API_KEY}
        if config.ANTHROPIC_BASE_URL:
            kw["base_url"] = config.ANTHROPIC_BASE_URL
        _client = anthropic.Anthropic(**kw)
    return _client


def ask_json(system: str, prompt: str, schema: dict, effort: str = "low", max_tokens: int = 8000) -> dict | None:
    """One Claude call that must return JSON matching `schema`. Returns None on any failure."""
    import json

    try:
        resp = client().beta.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.RateLimitError:
        log.warning("Claude rate limited")
        return None
    except anthropic.APIStatusError as e:
        log.warning("Claude API error %s: %s", e.status_code, e.message)
        return None
    except anthropic.APIConnectionError:
        log.warning("Claude unreachable")
        return None
    if resp.stop_reason == "refusal":
        log.warning("Claude declined the request")
        return None
    text = "".join(b.text for b in resp.content if b.type == "text")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        log.warning("Claude returned invalid JSON")
        return None
