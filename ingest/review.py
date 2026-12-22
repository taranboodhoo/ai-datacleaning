"""What a person does after the automatic clean: confirm mappings for next time, and fix values.

save_learned()  remembers confirmed column matches and lead-source answers in config/learned/<profile>.yaml,
                so the next upload maps them by rule (no AI call, no review).
apply_edits()   applies cell edits, "fill these blanks", column moves and duplicate merges to a job's cleaned
                file, then runs the cleaning rules and checks again on the result, so the issues list is always
                current.
duplicate_groups() / keep_separate()  the possible-duplicate groups of a job, and "these are different people".
"""
from __future__ import annotations

import io
import json
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

from .pipeline import DATE_CHECK, Change, Cleaner, Issue, Result, load_profile, learned_dir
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


_DUP = re.compile(r"Possible duplicate \(group (D\d+), ([^)]*)\)")
KEPT_FILE = "kept_separate.json"


def duplicate_groups(issues: list) -> dict[str, dict]:
    """{"D1": {"why": "strong: same email", "rows": [3, 7]}} from a report's issues (dicts or Issue)."""
    groups: dict[str, dict] = {}
    for i in issues:
        i = i if isinstance(i, dict) else i.__dict__
        m = _DUP.match(i.get("message") or "")
        if m and i.get("row") is not None:
            g = groups.setdefault(m.group(1), {"why": m.group(2), "rows": []})
            if int(i["row"]) not in g["rows"]:
                g["rows"].append(int(i["row"]))
    for g in groups.values():
        g["rows"].sort()
    return groups


def _row_key(data: pd.DataFrame, row: int) -> str:
    """What identifies a person's row for "keep separate": name, email and date of birth."""
    r = data.iloc[row - 1]
    return "|".join(str(r[c]).strip().casefold() if c in data.columns and not _blank(r[c]) else ""
                    for c in ("Full name", "Email", "Date of birth"))


def _kept(out_dir: Path) -> list[list[str]]:
    f = out_dir / KEPT_FILE
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def keep_separate(out_dir: str | Path, profile_id: str, rows: list[int], stem: str = "prospects") -> Result:
    """Remember that these rows are different prospects: their duplicate warning goes and does not come back
    when the checks run again (as long as their name, email and date of birth stay the same)."""
    out_dir = Path(out_dir)
    data = pd.read_csv(out_dir / f"{stem}_cleaned.csv", dtype=str, keep_default_na=False)
    keys = sorted(_row_key(data, n) for n in rows if 1 <= n <= len(data))
    if len(keys) > 1:
        kept = _kept(out_dir) + [keys]
        (out_dir / KEPT_FILE).write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
    return apply_edits(out_dir, profile_id, stem=stem)


def _drop_kept(issues: list[Issue], data: pd.DataFrame, kept: list[list[str]]) -> list[Issue]:
    """Remove duplicate warnings for groups a person said to keep separate."""
    if not kept:
        return issues
    gone: set[str] = set()
    for gid, g in duplicate_groups(issues).items():
        keys = sorted(_row_key(data, n) for n in g["rows"])
        for k in kept:
            pool = list(k)
            if all(x in pool and not pool.remove(x) for x in keys):    # every key of the group is in k
                gone.add(gid)
                break
    return [i for i in issues if not ((m := _DUP.match(i.message or "")) and m.group(1) in gone)]


def _merge(data: pd.DataFrame, rows: list[int], notes_col: str | None, changes: list[Change],
           keep_issues: list[Issue]) -> tuple[pd.DataFrame, list[str]]:
    """Merge rows (1-based) into the first: its blanks are filled from the others; where they differ the
    first row's value is kept (Notes are joined) and an info note records the other value.
    Row numbers in changes and keep_issues are shifted to match the shorter file. Returns (data, columns that
    differed)."""
    rows = sorted({n for n in rows if 1 <= n <= len(data)})
    if len(rows) < 2:
        return data, []
    keep, others = rows[0], rows[1:]
    differed: list[str] = []
    notes = []
    for col in data.columns:
        for n in others:
            mine, theirs = data.at[keep - 1, col], data.at[n - 1, col]
            if _blank(theirs):
                continue
            if _blank(mine):
                data.at[keep - 1, col] = theirs
                changes.append(Change(keep, col, None, theirs, f"merged from duplicate row {n}", "auto"))
            elif str(mine).strip().casefold() != str(theirs).strip().casefold():
                if col == notes_col:
                    joined = f"{mine} | {theirs}"
                    changes.append(Change(keep, col, mine, joined, f"merged from duplicate row {n}", "auto"))
                    data.at[keep - 1, col] = joined
                else:
                    differed.append(col)
                    notes.append(Issue(keep, col, "info", f"Merged duplicate: row {n} had a different value; "
                                                          f"this row's value was kept", str(theirs)))
    data = data.drop(index=[n - 1 for n in others]).reset_index(drop=True)

    def shift(r):
        return None if r is None else (None if r in others else r - sum(o < r for o in others))
    changes[:] = [c for c in changes if c.row not in others]
    for c in changes:
        c.row = shift(c.row)
    keep_issues[:] = [i for i in keep_issues if i.row not in others]
    for i in keep_issues:
        i.row = shift(i.row)
    keep_issues += notes
    return data, list(dict.fromkeys(differed))


def apply_edits(out_dir: str | Path, profile_id: str, edits: list[dict] | None = None,
                moves: dict[str, str] | None = None, stem: str = "prospects",
                merge: list[int] | None = None) -> Result:
    """edits: [{"row": 1-based row, "column": name, "value": new value}]
    moves: {extra column: template column} - its values fill that column's blanks and the extra column goes.
    merge: 1-based rows of one duplicate group, merged into the first of them.
    Rewrites the job's outputs and returns the new Result (result.merge_differed: columns that differed in
    a merge)."""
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
    # Notes kept from the earlier checks: merge/mapping notes, and "please check this date" warnings (the
    # converted date reads as plain ISO now, so the re-check would not raise them again)
    edited = {(int(ed["row"]), ed["column"]) for ed in edits or []}
    carried = [Issue(**i) for i in report.get("issues", []) if i["severity"] == "info"
               or ((i.get("message") or "").startswith(DATE_CHECK) and (i["row"], i["column"]) not in edited)]
    differed: list[str] = []
    if merge:
        notes_col = (load_profile(profile_id).get("notes") or {}).get("column")
        data, differed = _merge(data, merge, notes_col, changes, carried)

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

    fresh = _drop_kept([i for i in again.issues if i.severity != "info"], again.data.fillna(""), _kept(out_dir))
    issues = carried + fresh
    sev_rank = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda x: (sev_rank.get(x.severity, 3), x.row or 0))
    changes += [c for c in again.changes]
    st = dict(report.get("stats", {}))
    st.update(rows_out=len(again.data), cells_changed=len(changes),
              possible_duplicates=sum(len(g["rows"]) for g in duplicate_groups(issues).values()),
              errors=sum(i.severity == "error" for i in issues), warnings=sum(i.severity == "warning" for i in issues),
              extra_columns=len(again.data.columns) - len(template))
    result = Result(again.data, issues, changes, mappings, st, report.get("ai_leadsources", {}))
    write_outputs(result, out_dir, stem)
    result.merge_differed = differed          # columns that differed in a merge, for the caller's message
    return result
