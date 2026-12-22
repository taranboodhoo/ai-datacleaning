"""Plain-English summary of the "Things to check" list.

group_issues() collapses hundreds of issue rows into a few groups (same level,
column and kind of message). summarise() asks the AI to explain those groups for
ops; without an API key it returns a rule-based summary of the same groups.

Privacy: the AI sees only the grouped messages, counts, row numbers and masked
example values. Values from personal columns (name, email, phone, address, DOB,
tax ID) are never sent, and quoted values inside messages are removed.
"""
from __future__ import annotations

import json
import re

from . import llm

PII_COLUMNS = {"Full name", "Email", "Phone", "Preferred address", "Postcode", "Date of birth",
               "Tax identification number", "Joint with", "Relationship manager email"}
SEV_ORDER = {"error": 0, "warning": 1, "info": 2}


def _generic(msg: str) -> str:
    msg = re.sub(r"'[^']*'", "'…'", msg)                       # quoted values
    msg = re.sub(r"\brows? [\d, ]+(and \d+)?", "rows …", msg)   # row lists
    msg = re.sub(r"\(\d{4}-\d{2}-\d{2}\)", "(date)", msg)
    return msg.strip()


def group_issues(issues: list[dict]) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for i in issues:
        col = i.get("column") or ""
        key = (i["severity"], col, _generic(i["message"]))
        g = groups.setdefault(key, {"severity": key[0], "column": col or None, "message": key[2],
                                    "count": 0, "rows": [], "examples": []})
        g["count"] += 1
        if i.get("row") is not None and len(g["rows"]) < 12:
            g["rows"].append(int(i["row"]))
        v = i.get("value")
        if v and col not in PII_COLUMNS and len(g["examples"]) < 3:
            m = llm.mask(v)
            if m not in g["examples"]:
                g["examples"].append(m)
    return sorted(groups.values(), key=lambda g: (SEV_ORDER.get(g["severity"], 3), -g["count"]))


def rule_summary(groups: list[dict], stats: dict) -> str:
    n_err = sum(g["count"] for g in groups if g["severity"] == "error")
    n_warn = sum(g["count"] for g in groups if g["severity"] == "warning")
    lines = [f"{stats.get('rows_out', '?')} rows ready. "
             + (f"{n_err} error(s) block the import. " if n_err else "Nothing blocks the import. ")
             + (f"{n_warn} warning(s) to review." if n_warn else "No warnings.")]
    for g in groups:
        if g["severity"] == "info":
            continue
        more = "…" if g["count"] > len(g["rows"]) else ""
        where = (f"row{'s' if len(g['rows']) > 1 else ''} {', '.join(map(str, g['rows']))}{more}"
                 if g["rows"] else "whole file")
        eg = f" (e.g. {', '.join(g['examples'])})" if g["examples"] else ""
        col = f"{g['column']}: " if g["column"] else ""
        lines.append(f"- {g['severity'].capitalize()}, {col}{g['message']}: {g['count']} × {where}{eg}")
    info = sum(g["count"] for g in groups if g["severity"] == "info")
    if info:
        lines.append(f"- {info} information note(s): column matches and extra columns kept.")
    return "\n".join(lines)


def summarise(issues: list[dict], stats: dict) -> tuple[str, str]:
    """Return (summary text, source) where source is 'ai' or 'rules'."""
    groups = group_issues(issues)
    if not any(g["severity"] in ("error", "warning") for g in groups):
        return f"{stats.get('rows_out', '?')} rows ready. Nothing to check: no errors or warnings.", "rules"
    if llm.enabled():
        payload = {"stats": {k: stats.get(k) for k in ("rows_in", "rows_out", "possible_duplicates",
                                                       "errors", "warnings", "extra_columns")},
                   "issue_groups": groups}
        prompt = f"""You help an operations team at a wealth manager review a client data file before it is imported.
Below is a grouped list of the problems an automatic cleaner found (errors block the import; warnings need a look;
info notes are just for awareness). Personal values have been removed.

{json.dumps(payload, ensure_ascii=False, indent=1)}

Write a short summary for the ops person, in plain British English:
- first line: one sentence saying whether the file can be imported and the overall picture;
- then up to 8 bullet lines starting with "- ", most important first, each saying what the problem is,
  which rows, and what the person should do about it (e.g. ask the client, fix in the file, add a mapping);
- group similar items; skip info notes unless they matter; no headings, no bold, no preamble.
Do not invent problems that are not in the list."""
        text = llm.complete(prompt)
        if text:
            return text.strip(), "ai"
    return rule_summary(groups, stats), "rules"
