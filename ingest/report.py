"""Write the import file plus a review workbook for the ops team."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill

FILLS = {
    "error": PatternFill("solid", fgColor="F7C1C1"),
    "warning": PatternFill("solid", fgColor="FAEEDA"),
    "changed": PatternFill("solid", fgColor="E1F5EE"),
}
HEADER_FILL = PatternFill("solid", fgColor="E6F1FB")
EXTRA_HEADER_FILL = PatternFill("solid", fgColor="EEEDFE")


def write_outputs(result, out_dir: str | Path, stem: str = "prospects") -> dict[str, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "import_csv": out_dir / f"{stem}_cleaned.csv",
        "review_xlsx": out_dir / f"{stem}_review.xlsx",
        "report_json": out_dir / f"{stem}_report.json",
    }
    result.data.to_csv(paths["import_csv"], index=False, encoding="utf-8")

    issues, changes = result.issues_df(), result.changes_df()
    mapping_rows = [dict(file=f, **m) for f, ms in result.mappings.items() for m in ms]
    summary = pd.DataFrame(
        [("Ready to import", "Yes" if result.can_import else "No - fix errors first")]
        + [(k.replace("_", " ").capitalize(), v) for k, v in result.stats.items()],
        columns=["Item", "Value"])

    with pd.ExcelWriter(paths["review_xlsx"], engine="openpyxl") as xw:
        summary.to_excel(xw, sheet_name="Summary", index=False)
        result.data.to_excel(xw, sheet_name="Cleaned data", index=False)
        issues.to_excel(xw, sheet_name="Issues", index=False)
        changes.to_excel(xw, sheet_name="Changes", index=False)
        pd.DataFrame(mapping_rows).to_excel(xw, sheet_name="Column mapping", index=False)

        wb = xw.book
        ws = wb["Cleaned data"]
        cols = list(result.data.columns)
        n_template = result.stats.get("template_columns", len(cols))
        for j, c in enumerate(ws[1], start=1):
            c.font = Font(bold=True)
            c.fill = HEADER_FILL if j <= n_template else EXTRA_HEADER_FILL
        ws.freeze_panes = "B2"

        # Colour each cell by what happened to it: green changed, amber warning, red error
        for ch in result.changes:
            if ch.column in cols:
                cell = ws.cell(row=ch.row + 1, column=cols.index(ch.column) + 1)
                cell.fill = FILLS["changed"]
        for iss in result.issues:
            if iss.row and iss.column in cols and iss.severity in ("error", "warning"):
                cell = ws.cell(row=iss.row + 1, column=cols.index(iss.column) + 1)
                cell.fill = FILLS[iss.severity]
                prev = cell.comment.text + "\n" if cell.comment else ""
                cell.comment = Comment(prev + f"{iss.severity.upper()}: {iss.message}", "WealthAI")

        for name in wb.sheetnames:
            sh = wb[name]
            for col in sh.columns:
                width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
                sh.column_dimensions[col[0].column_letter].width = min(max(width + 2, 10), 60)
            if name != "Cleaned data":
                for c in sh[1]:
                    c.font = Font(bold=True)
                    c.fill = HEADER_FILL
                sh.freeze_panes = "A2"
        for row in wb["Issues"].iter_rows(min_row=2):
            sev = row[2].value
            if sev in FILLS:
                row[2].fill = FILLS[sev]
            row[3].alignment = Alignment(wrap_text=True)

    paths["report_json"].write_text(json.dumps({
        "can_import": result.can_import,
        "stats": result.stats,
        "mappings": result.mappings,
        "ai_leadsources": getattr(result, "ai_leadsources", {}),
        "issues": issues.astype(object).where(issues.notna(), None).to_dict("records"),
        "changes": changes.astype(object).where(changes.notna(), None).to_dict("records"),   # with tier
    }, indent=2, default=str), encoding="utf-8")
    return paths
