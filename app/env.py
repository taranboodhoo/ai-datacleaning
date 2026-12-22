"""Load the portal's local settings (.env) and make sure the AI is on.

Runs when the portal starts, however it is started (uvicorn, run.sh, an IDE button). Settings already in
the shell win over the file. The AI cannot be left off by accident: a stray WEALTHAI_LLM=off is ignored, and
the portal refuses to start if no AI provider is configured. Tests skip all of this (WEALTHAI_NO_DOTENV=1).
"""
from __future__ import annotations

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load() -> None:
    if os.getenv("WEALTHAI_NO_DOTENV"):
        return
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    if os.getenv("WEALTHAI_LLM", "").strip().lower() == "off":
        del os.environ["WEALTHAI_LLM"]            # the portal always runs with AI
    from ingest import llm
    if not llm.enabled():
        raise RuntimeError(
            "AI is not configured, so the portal will not start. Put AZURE_OPENAI_API_KEY, AZURE_OPENAI_ENDPOINT "
            f"and AZURE_OPENAI_DEPLOYMENT (or ANTHROPIC_API_KEY) in {ENV_FILE}.")
