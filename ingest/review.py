"""What a person does after the automatic clean: confirm mappings for next time, and fix values.

save_learned()  remembers confirmed column matches and lead-source answers in config/learned/<profile>.yaml,
                so the next upload maps them by rule (no AI call, no review).
apply_edits()   applies cell edits, "fill these blanks" and column moves to a job's cleaned file, then runs the
                cleaning rules and checks again on the result, so the issues list is always current.
"""
from __future__ import annotations

import io
import json
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

from .pipeline import Change, Cleaner, Issue, Result, load_profile, learned_dir
from .tiers import tier_for
from .report import write_outputs


def save_learned(profile_id: str, aliases: dict[str, str] | None = None,
                 leadsources: dict[str, str] | None = None, user: str = "") -> dict:
    """Store confirmed header -> template column and lead source -> category answers. Returns what was saved."""
    p = load_profile(profile_id)
    template = set(p["_template_columns"])
    allowed = set((p.get("leadsource") or {}).get("allowed", []))
    good_alias = {str(k).strip(): v for k, v in (aliases or {}).items() if str(k).strip() and v in template}
    good_ls = {str(k).strip(): v for k, v in (leadsources or {}).items() if str(k).strip() and v in allowed}
    if not good_alias and not good_ls:
        return {"column_aliases": {}, "leadsource_map": {}}
    d = learned_dir()
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{profile_id}.yaml"
    data = (yaml.safe_load(f.read_text(encoding="utf-8")) if f.exists() else None) or {}
    data.setdefault("column_aliases", {}).update(good_alias)
    data.setdefault("leadsource_map", {}).update(good_ls)
    head = ("# Mappings confirmed by people in the portal. Used for every future upload with this profile.\n"
            "# Safe to edit or delete lines. The profile's own rules win if both say something.\n"
            f"# Last updated {datetime.now():%Y-%m-%d %H:%M}{' by ' + user if user else ''}.\n")
    tmp = f.with_suffix(".tmp")
    tmp.write_text(head + yaml.safe_dump(data, sort_keys=True, allow_unicode=True), encoding="utf-8")
    tmp.replace(f)
    return {"column_aliases": good_alias, "leadsource_map": good_ls}


def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == ""


def apply_edits(out_dir: str | Path, profile_id: str, edits: list[dict] | None = None,
                moves: dict[str, str] | None = None, stem: str = "prospects") -> Result:
    """edits: [{"row": 1-based row, "column": name, "value": new value}]
    moves: {extra column: template column} - its values fill that column's blanks and the extra column goes.
    Rewrites the job's outputs and returns the new Result."""
    out_dir = Path(out_dir)
    data = pd.read_csv(out_dir / f"{stem}_cleaned.csv", dtype=str, keep_default_na=False).astype(object)
    data = data.where(data != "", None)
    report = json.loads((out_dir / f"{stem}_report.json").read_text(encoding="utf-8"))
    old = pd.read_excel(out_dir / f"{stem}_review.xlsx", sheet_name="Changes", dtype=str)
    changes = [Change(int(float(r["row"])), r["column"], None if pd.isna(r["before"]) else r["before"],
                      None if pd.isna(r["after"]) else r["after"], r["rule"],
                      r["tier"] if "tier" in r and not pd.isna(r["tier"]) else tier_for(r["rule"]))
               for _, r in old.iterrows()]
    template = load_profile(profile_id)["_template_columns"]

    for ed in edits or []:
        row, col = int(ed["row"]), ed["column"]
        if col not in data.columns or not 1 <= row <= len(data):
            continue
        new = None if _blank(ed.get("value")) else str(ed["value"]).strip()
        before = data.at[row - 1, col]
        if (before or None) != new:
            data.at[row - 1, col] = new
            rule = ed.get("rule") or "edited in portal"
            changes.append(Change(row, col, before, new, rule, tier_for(rule)))

    mappings = report.get("mappings", {})
    for extra, target in (moves or {}).items():
        if extra not in data.columns or target not in template or extra in template:
            continue
        for i in data.index:
            if not _blank(data.at[i, extra]) and _blank(data.at[i, target]):
                rule = f"moved from column '{extra}'"
                changes.append(Change(i + 1, target, None, data.at[i, extra], rule, tier_for(rule)))
                data.at[i, target] = data.at[i, extra]
        data = data.drop(columns=[extra])
        for ms in mappings.values():
            for m in ms:
                if m["source"] == extra and m["method"] == "extra":
                    m.update(target=target, method="manual", confidence=1.0)

    # Run the rules and checks again on the edited file. The lead source is already standardised, so its
    # "original value" column is carried over as it is rather than rebuilt.
    profile = load_profile(profile_id)
    if profile.get("leadsource"):
        profile["leadsource"] = {**profile["leadsource"], "original_column": None}
    buf = io.StringIO()
    data.to_csv(buf, index=False)
    again = Cleaner(profile).run([("edited.csv", buf.getvalue().encode("utf-8"))])

    issues = [Issue(**i) for i in report.get("issues", []) if i["severity"] == "info"]   # merge notes, mapping notes
    issues += [i for i in again.issues if i.severity != "info"]
    sev_rank = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda x: (sev_rank.get(x.severity, 3), x.row or 0))
    changes += [c for c in again.changes]
    st = dict(report.get("stats", {}))
    st.update(rows_out=len(again.data), cells_changed=len(changes),
              possible_duplicates=again.stats.get("possible_duplicates", 0),
              errors=sum(i.severity == "error" for i in issues), warnings=sum(i.severity == "warning" for i in issues),
              extra_columns=len(again.data.columns) - len(template))
    result = Result(again.data, issues, changes, mappings, st, report.get("ai_leadsources", {}))
    write_outputs(result, out_dir, stem)
    return result
