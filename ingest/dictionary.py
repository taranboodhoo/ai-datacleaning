"""Data dictionary for the 70 WealthAI prospect import columns.

Facts that the engine enforces (type, required, allowed values, format, aliases, default) are read from the
profile. Meanings, the platform database field and its limits are read from config/data_model/prospect_import.yaml
(built from the data model workbook). A row marked "To confirm" is one the workbook does not settle.
"""
from __future__ import annotations

import csv

import yaml
from collections import defaultdict
from pathlib import Path

from .pipeline import CONFIG_DIR, DEFAULT_PROFILE, load_profile

DATA_MODEL = CONFIG_DIR / "data_model" / "prospect_import.yaml"


def load_data_model() -> dict:
    """{template column: {meaning, platform_field, db_type, limits..., confirm?, note?}}"""
    return yaml.safe_load(DATA_MODEL.read_text(encoding="utf-8"))["columns"]


FIELDS = ["Column", "Meaning", "Type", "Required", "Allowed values / format", "Default if empty", "Example",
          "Platform field", "Database type", "Common client headers (aliases)", "Sensitive", "To confirm"]
SENSITIVE = {"Full name", "Email", "Phone", "Preferred address", "Postcode", "Date of birth",
             "Tax identification number"}


def _type_and_rule(col: str, p: dict) -> tuple[str, str]:
    if col in p.get("date_columns", []):
        order = {"dmy": "read day first", "mdy": "read month first"}.get(
            p.get("date_order", "infer"),
            "read in the order the column's other dates show, else day first, with a warning to check")
        return "Date", (f"YYYY-MM-DD. Any full date is converted. Dates such as 04/05/2025 are {order}; partial "
                        "dates (year only, month and year) and impossible days are flagged, never guessed")
    if col in p["booleans"]["columns"]:
        return "Yes/No", "true or false (yes, y, 1, opted in … are converted)"
    if col in p["percent_columns"]:
        return "Percent", "A number, written without the % sign"
    if col in p["numeric_columns"]:
        extra = "; 0 is treated as blank" if col in p.get("zero_means_blank", []) else ""
        return "Number", ("Digits only, no currency symbols or commas. 1,250 or 1.250 is read from the column's "
                          "other numbers, else flagged") + extra
    if col in p["allowed_values"]:
        vals = p["allowed_values"][col]
        return "Choice", ", ".join(vals) if len(vals) <= 6 else f"3-letter currency code, e.g. {', '.join(vals[:5])} …"
    if col in p["value_maps"]:
        return "Choice", ", ".join(sorted(set(p["value_maps"][col].values())))
    if col == "Leadsource":
        return "Choice", ", ".join(p["leadsource"]["allowed"])
    if col in p["phone"]["columns"]:
        return "Phone", ("International, e.g. +44 7700 900123. The country comes from the number's own +prefix, "
                         "else from the row's Country; numbers with no country, the wrong length or two numbers "
                         "in one cell are left as they are and flagged")
    if col == "Email":
        return "Email", "name@domain, lower-case, spaces removed"
    if col in p["country_columns"]:
        return "Country", "Full country name (GB, UK, U.S.A. … are converted)"
    return "Text", ""


def build(profile: str = DEFAULT_PROFILE) -> list[dict]:
    p = load_profile(profile)
    tmpl = list(csv.reader(open(CONFIG_DIR / p["template"], encoding="utf-8-sig")))
    example = dict(zip(tmpl[0], tmpl[1]))
    aliases = defaultdict(list)
    for a, t in p["column_aliases"].items():
        aliases[t].append(a)
    dm = load_data_model()
    rows = []
    for col in p["_template_columns"]:
        d = dm.get(col, {})
        meaning, confirm = d.get("meaning", ""), d.get("confirm") or d.get("note") or ("" if d else "Not in data model file")
        typ, rule = _type_and_rule(col, p)
        req = ("Required" if col in p["required_columns"] else
               "Recommended" if col in p.get("recommended_columns", []) else "Optional")
        rows.append({
            "Column": col, "Meaning": meaning, "Type": typ, "Required": req,
            "Allowed values / format": rule,
            "Default if empty": p["default_values"].get(col, ""),
            "Example": example.get(col, "").lstrip("'"),
            "Platform field": d.get("platform_field", ""), "Database type": d.get("db_type", ""),
            "Common client headers (aliases)": "; ".join(aliases.get(col, [])[:8]),
            "Sensitive": "Yes" if col in SENSITIVE else "",
            "To confirm": confirm,
        })
    return rows


def write(out_dir: Path) -> tuple[Path, Path]:
    rows = build()
    out_dir.mkdir(parents=True, exist_ok=True)
    c = out_dir / "data_dictionary.csv"
    with c.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    m = out_dir / "data_dictionary.md"
    esc = lambda s: str(s).replace("|", "\\|")
    lines = ["# WealthAI prospect import: data dictionary", "",
             "Generated by `python -m ingest.dictionary` from the template, `client_prospects.yaml` and "
             "`config/data_model/prospect_import.yaml` (built from the data model workbook). "
             "**To confirm** shows points the data model does not settle.", "",
             "| # | " + " | ".join(FIELDS) + " |", "|---|" + "---|" * len(FIELDS)]
    for i, r in enumerate(rows, 1):
        lines.append(f"| {i} | " + " | ".join(esc(r[k]) for k in FIELDS) + " |")
    m.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return c, m


if __name__ == "__main__":
    for path in write(Path(__file__).resolve().parent.parent / "docs"):
        print("wrote", path)
