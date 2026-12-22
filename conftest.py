# Lets `pytest -q` import app/ and ingest/ from the repo root.
# Tests never call a real AI service and never read the local .env.
import os

os.environ["WEALTHAI_NO_DOTENV"] = "1"
os.environ["WEALTHAI_LLM"] = "off"
