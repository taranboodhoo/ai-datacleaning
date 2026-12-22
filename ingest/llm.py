"""Optional AI assist (Claude or Azure OpenAI). Off unless credentials are available.

The AI is only asked to *suggest* things the rules cannot decide (an unknown
column header or Notes label, an unfamiliar lead-source value) and to write the
issue summary. Its answers are applied by normal code, shown in the review
screen and logged. It never rewrites cell values itself.

Privacy: only column names / labels and a few sample values are sent. A sample is sent as it is only if it
occurs 3+ times in its column (pipeline.safe_samples); one-off values such as names are sent as their shape.
Emails, phone numbers and long digit strings are masked first; values from
personal columns are never sent (see summary.py).

Models (one per job, so small jobs stay cheap and fast):
  matching  - column / Notes-label / lead-source suggestions   WEALTHAI_LLM_MODEL_MATCH    (default claude-haiku-5-5, low effort)
  summary   - the "Summarise with AI" button                   WEALTHAI_LLM_MODEL_SUMMARY  (default claude-sonnet-5-5, medium effort)
  WEALTHAI_LLM_MODEL, if set, applies to both unless a job-specific variable is also set.

Providers (WEALTHAI_LLM_PROVIDER=anthropic|azure; if unset, Anthropic when its key is set, else Azure):
  anthropic - ANTHROPIC_API_KEY (or ant auth login + WEALTHAI_LLM=on)
  azure     - AZURE_OPENAI_API_KEY, AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT, AZURE_OPENAI_API_VERSION
              (one deployment serves both jobs; WEALTHAI_LLM_MODEL_MATCH / _SUMMARY name another deployment per job)

Turn off: WEALTHAI_LLM=off
"""
from __future__ import annotations

import json
import os
import re

FALLBACK_BETA = "server-side-fallback-2026-07-01"

DEFAULT_MODELS = {"match": "claude-haiku-5-5", "summary": "claude-sonnet-5-5"}
EFFORT = {"match": "low", "summary": "medium"}
# Models that accept the server-side `fallbacks` parameter (a declined request is retried on
# another model). Claude Haiku 5.5 does not, so it must be called without it.
FALLBACK_PREFIXES = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5", "claude-mythos-5")


def _azure_configured() -> bool:
    return all(os.getenv(k) for k in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_DEPLOYMENT"))


def provider() -> str:
    """'anthropic' or 'azure'. WEALTHAI_LLM_PROVIDER wins; otherwise whichever credentials are present."""
    chosen = os.getenv("WEALTHAI_LLM_PROVIDER", "").strip().lower()
    if chosen in ("anthropic", "azure"):
        return chosen
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return "anthropic"
    return "azure" if _azure_configured() else "anthropic"


def model_for(job: str) -> str:
    """The model (Azure: deployment name) used for a job ('match' or 'summary'); environment variables override."""
    default = os.getenv("AZURE_OPENAI_DEPLOYMENT", "") if provider() == "azure" else DEFAULT_MODELS[job]
    return os.getenv(f"WEALTHAI_LLM_MODEL_{job.upper()}") or os.getenv("WEALTHAI_LLM_MODEL") or default


def supports_fallbacks(model: str) -> bool:
    return model.startswith(FALLBACK_PREFIXES)


def enabled() -> bool:
    mode = os.getenv("WEALTHAI_LLM", "").strip().lower()
    if mode == "off":
        return False
    if provider() == "azure":
        return _azure_configured()
    return mode == "on" or bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_DIGITS = re.compile(r"\d{5,}")
_PHONE = re.compile(r"\+?\d[\d\s()-]{7,}\d")


def mask(value: str) -> str:
    v = str(value)[:60]
    v = _EMAIL.sub("<email>", v)
    v = _PHONE.sub("<phone>", v)
    v = _DIGITS.sub(lambda m: "9" * len(m.group()), v)
    return v


def _call(prompt: str, schema: dict | None = None, job: str = "match") -> str | None:
    """One request. With a schema the reply is guaranteed to be JSON matching it.
    Returns None (and the engine falls back to rules) on any failure."""
    if provider() == "azure":
        return _call_azure(prompt, schema, job)
    return _call_anthropic(prompt, schema, job)


def _call_azure(prompt: str, schema: dict | None, job: str) -> str | None:
    try:
        import openai
    except ImportError:
        print("[llm] openai package not installed; continuing without AI")
        return None
    request: dict = dict(model=model_for(job), messages=[{"role": "user", "content": prompt}],
                         reasoning_effort=EFFORT[job], max_completion_tokens=16000)
    if schema:
        request["response_format"] = {"type": "json_schema",
                                      "json_schema": {"name": "answer", "strict": True, "schema": schema}}
    try:
        client = openai.AzureOpenAI(
            api_key=os.environ["AZURE_OPENAI_API_KEY"], azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
            api_version=os.getenv("AZURE_OPENAI_API_VERSION") or "2024-12-01-preview")
        resp = client.chat.completions.create(**request)
    except openai.AuthenticationError:
        print("[llm] Azure OpenAI key rejected; continuing without AI")
        return None
    except openai.RateLimitError:
        print("[llm] Azure OpenAI rate limited; continuing without AI")
        return None
    except openai.APIStatusError as exc:
        print(f"[llm] Azure OpenAI error {exc.status_code}: {getattr(exc, 'message', exc)}; continuing without AI")
        return None
    except openai.APIConnectionError:
        print("[llm] Azure OpenAI network error; continuing without AI")
        return None
    choice = resp.choices[0]
    if choice.finish_reason in ("content_filter", "length") or getattr(choice.message, "refusal", None):
        print(f"[llm] no usable answer (finish_reason={choice.finish_reason}); continuing without AI")
        return None
    return choice.message.content or None


def _call_anthropic(prompt: str, schema: dict | None, job: str) -> str | None:
    try:
        import anthropic
    except ImportError:
        print("[llm] anthropic package not installed; continuing without AI")
        return None
    model = model_for(job)
    output_config: dict = {"effort": EFFORT[job]}
    if schema:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    request = dict(model=model, max_tokens=16000, output_config=output_config,
                   messages=[{"role": "user", "content": prompt}])
    try:
        client = anthropic.Anthropic()
        if supports_fallbacks(model):
            # a safety decline is retried server-side on another model
            msg = client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **request)
        else:
            msg = client.messages.create(**request)    # e.g. Haiku 5.5: no server-side fallback
    except anthropic.AuthenticationError:
        print("[llm] not signed in / invalid key; continuing without AI")
        return None
    except anthropic.RateLimitError:
        print("[llm] rate limited; continuing without AI")
        return None
    except anthropic.APIStatusError as exc:
        print(f"[llm] API error {exc.status_code}: {exc.message}; continuing without AI")
        return None
    except anthropic.APIConnectionError:
        print("[llm] network error; continuing without AI")
        return None
    if msg.stop_reason in ("refusal", "max_tokens"):
        print(f"[llm] no usable answer (stop_reason={msg.stop_reason}); continuing without AI")
        return None
    return "".join(b.text for b in msg.content if b.type == "text") or None


def complete(prompt: str) -> str | None:
    """Free-text answer (used for the issue summary). None if AI is off or the call fails."""
    return _call(prompt, job="summary") if enabled() else None


def _json(text: str | None) -> dict:
    try:
        return json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {}


NONE = "NONE"


def suggest_column_mapping(headers: list[str], targets: list[str],
                           samples: dict[str, list[str]], meanings: dict[str, str] | None = None) -> dict:
    """{source header: {"target": template column, "confidence": 0-1, "reason": str}} for confident picks."""
    payload = {h: [mask(v) for v in (samples.get(h) or [])[:5]] for h in headers}
    schema = {
        "type": "object",
        "properties": {"mappings": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "enum": list(headers)},
                "target": {"type": "string", "enum": list(targets) + [NONE]},
                "confidence": {"type": "number"},
                "reason": {"type": "string"},
            },
            "required": ["source", "target", "confidence", "reason"],
            "additionalProperties": False,
        }}},
        "required": ["mappings"],
        "additionalProperties": False,
    }
    prompt = f"""You map columns (or labels found inside a Notes field) from a wealth-management client's
spreadsheet onto a fixed import template. Headers and values may be in English, Italian, French or Dutch
(e.g. Italian "Nome" is the first name, French "Nom" is the surname, Dutch "Vermogen" is wealth).

Unmapped source columns, each with a few masked example values:
{json.dumps(payload, ensure_ascii=False, indent=1)}

Template columns still available, with what each one holds in the WealthAI platform:
{json.dumps({t: (meanings or {}).get(t, "") for t in targets}, ensure_ascii=False, indent=1)}

For every source column choose the single template column that holds the same kind of information,
judging by both the name and the example values. Answer "{NONE}" when nothing fits: an unmatched column
is kept as an extra column, so "{NONE}" is better than a weak guess (for example, a fee amount is not a
fee percentage, and a service like "Trust" is not an investment service type).
Confidence: 0.9+ only when the meaning is clearly the same."""
    out = _json(_call(prompt, schema))
    return {m["source"]: m for m in out.get("mappings", []) if m.get("target") != NONE}


def classify_leadsources(values: list[str], allowed: list[str]) -> dict:
    """{original value: {"category", "confidence", "reason"}} for every distinct unknown lead source, in ONE call."""
    if not values:
        return {}
    shown = {mask(v): v for v in values}
    schema = {
        "type": "object",
        "properties": {"answers": {"type": "array", "items": {
            "type": "object",
            "properties": {"value": {"type": "string", "enum": list(shown)},
                           "category": {"type": "string", "enum": list(allowed)},
                           "confidence": {"type": "number"}, "reason": {"type": "string"}},
            "required": ["value", "category", "confidence", "reason"],
            "additionalProperties": False}}},
        "required": ["answers"],
        "additionalProperties": False,
    }
    prompt = f"""Classify how wealth-management prospects were sourced. The text may be in English, Italian,
French or Dutch. For each original CRM lead-source value pick the closest allowed category:
{json.dumps(allowed)}

{json.dumps(list(shown), ensure_ascii=False, indent=1)}"""
    out = _json(_call(prompt, schema))
    return {shown[a["value"]]: a for a in out.get("answers", [])
            if a.get("value") in shown and a.get("category") in allowed}
