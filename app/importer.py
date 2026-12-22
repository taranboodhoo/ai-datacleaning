"""Push an approved, cleaned file into WealthAI.

Set WEALTHAI_IMPORT_URL (and WEALTHAI_API_TOKEN) to post the file to the
platform's existing import endpoint. Without them, the file is copied to the
local imports/ folder (or WEALTHAI_IMPORTS_DIR) so the whole flow can be tested end to end.
"""
from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path


def push(csv_path: Path, meta: dict) -> tuple[bool, str]:
    url = os.getenv("WEALTHAI_IMPORT_URL")
    if url:
        try:
            import httpx
            headers = {}
            if os.getenv("WEALTHAI_API_TOKEN"):
                headers["Authorization"] = f"Bearer {os.environ['WEALTHAI_API_TOKEN']}"
            with open(csv_path, "rb") as fh:
                r = httpx.post(url, headers=headers, timeout=120,
                               data={"client": meta["client"], "type": meta["profile"]},
                               files={"file": (csv_path.name, fh, "text/csv")})
            if r.status_code < 300:
                return True, f"Imported to WealthAI ({r.status_code})."
            return False, f"WealthAI import returned {r.status_code}: {r.text[:300]}"
        except Exception as exc:
            return False, f"Could not reach WealthAI import: {exc}"

    out = Path(os.getenv("WEALTHAI_IMPORTS_DIR") or Path(__file__).resolve().parent.parent / "imports")
    out.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    client = "".join(ch for ch in meta["client"] if ch.isalnum() or ch in "_-") or "client"
    dest = out / f"{stamp}_{client}_{csv_path.name}"
    shutil.copy(csv_path, dest)
    return True, f"Demo mode: no WEALTHAI_IMPORT_URL set, so the file was saved to imports/{dest.name}."
