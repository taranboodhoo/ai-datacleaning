#!/bin/sh
# Start the portal with AI always on. Refuses to start if the AI settings are missing.
cd "$(dirname "$0")" || exit 1
[ -f .env ] || { echo "Missing .env (Azure settings). The portal needs AI, so it will not start without it."; exit 1; }
set -a; . ./.env; set +a
unset WEALTHAI_LLM
for v in AZURE_OPENAI_API_KEY AZURE_OPENAI_ENDPOINT AZURE_OPENAI_DEPLOYMENT; do
  eval "[ -n \"\$$v\" ]" || { echo "$v is empty in .env. The portal will not start without AI."; exit 1; }
done
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8000}"
