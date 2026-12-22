"""WealthAI data onboarding portal (prototype).

    uvicorn app.main:app --reload        # then open http://localhost:8000

Flow: client uploads raw files -> engine cleans them -> client/ops see issues
and a preview -> ops approve -> cleaned file is pushed to the WealthAI import.
"""
from __future__ import annotations

import html
import json
import os
import secrets
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

import pandas as pd
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import env as _env  # noqa: E402
_env.load()                  # reads .env and makes sure the AI is on, before anything else is set up
from ingest import clean_files, list_profiles, llm, load_profile, write_outputs  # noqa: E402
from ingest.pipeline import UploadProblem  # noqa: E402
from ingest.review import apply_edits, duplicate_groups, keep_separate, save_learned  # noqa: E402
from ingest.dictionary import FIELDS as DICT_FIELDS, build as build_dictionary  # noqa: E402
from ingest.summary import summarise  # noqa: E402

from . import importer  # noqa: E402
from .theme import CSS, FONTS  # noqa: E402

JOBS = Path(os.getenv("WEALTHAI_JOBS_DIR", Path(__file__).resolve().parent.parent / "jobs"))
JOBS.mkdir(parents=True, exist_ok=True)
MAX_BYTES = 25 * 1024 * 1024
# Starlette spools uploads larger than 1 MB to a temporary file on disk. Raise that limit above our own
# upload limit so uploaded files stay in memory only.
from starlette.formparsers import MultiPartParser  # noqa: E402
MultiPartParser.spool_max_size = MAX_BYTES + 1024 * 1024
PREVIEW_MAX_ROWS = 5000
ALLOWED_EXT = {".csv", ".xlsx", ".xls", ".xlsm", ".txt", ".tsv"}

app = FastAPI(title="WealthAI data onboarding")
security = HTTPBasic(auto_error=False)


def auth(creds: HTTPBasicCredentials | None = Depends(security)):
    """Optional basic auth for the prototype. Replace with WealthAI SSO in production."""
    user, pw = os.getenv("PORTAL_USER"), os.getenv("PORTAL_PASSWORD")
    if not user:
        return "anonymous"
    if not creds or not (secrets.compare_digest(creds.username, user)
                         and secrets.compare_digest(creds.password, pw or "")):
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})
    return creds.username


# ------------------------------------------------------------------ helpers
e = lambda v: "" if v is None or (isinstance(v, float) and pd.isna(v)) else html.escape(str(v))  # noqa: E731


def _job_dir(job_id: str) -> Path:
    try:
        uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(404)
    d = JOBS / job_id
    if not d.exists():
        raise HTTPException(404)
    return d


def _meta(d: Path) -> dict:
    return json.loads((d / "meta.json").read_text())


def _save_meta(d: Path, meta: dict):
    (d / "meta.json").write_text(json.dumps(meta, indent=2, default=str))


STATUS = {
    "needs_review": ("Needs review", "amber"),
    "blocked": ("Errors to fix", "red"),
    "imported": ("Imported", "green"),
    "import_failed": ("Import failed", "red"),
    "processing": ("Cleaning…", "grey"),
    "failed": ("Could not read files", "red"),
}



STATIC = Path(__file__).resolve().parent / "static"
LOGO = STATIC / "wealthii_logo_indigo_iris.svg"
if STATIC.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

# Sidebar: the portal's own pages. Job pages belong to "Data Cleaning".
_ICON = {
    "upload": '<path d="M12 16V4m0 0-4 4m4-4 4 4"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/>',
    "book": '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2z"/><path d="M4 19V5"/><path d="M8 7h7"/>',
}
NAV = [("/", "Data Cleaning", "upload"), ("/data-dictionary", "Data dictionary", "book")]


def _sidebar(active: str) -> str:
    brand = (f'<img src="/static/{LOGO.name}" alt="WealthAI">' if LOGO.exists()
             else '<span class="wordmark">WealthAI</span>')
    links = "".join(
        f'<a href="{href}"{" class=active aria-current=page" if href == active else ""}>'
        f'<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true">{_ICON[icon]}</svg>{label}</a>' for href, label, icon in NAV)
    return (f'<aside class="sidebar"><a class="brand" href="/">{brand}</a>'
            f'<div class="section">Data onboarding</div><nav>{links}</nav>'
            f'<div class="foot">Prototype</div></aside>')


def head(title: str, subtitle: str = "", actions: str = "", badge: str = "") -> str:
    """Page header: h1 title (already escaped), optional badge and muted subtitle, actions on the right."""
    sub = f'<p class="subtitle">{subtitle}</p>' if subtitle else ""
    act = f'<div class="actions">{actions}</div>' if actions else ""
    return f'<div class="page-head"><div><div class="title"><h1>{title}</h1>{badge}</div>{sub}</div>{act}</div>'


def page(title: str, body: str, active: str = "/") -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(title)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">{FONTS}<style>{CSS}</style></head>
<body><div class="shell">{_sidebar(active)}<div class="content"><main>{body}</main></div></div></body></html>""")


# Data types offered in the upload form. Only types with a profile can be uploaded;
# the others show as "coming soon".
DATA_TYPES = [
    {"id": "client", "label": "Client", "profile": None},
    {"id": "prospect", "label": "Prospect", "profile": "client_prospects"},
    {"id": "portfolio", "label": "Portfolio", "profile": None},
]
PROFILE_LABEL = {t["profile"]: t["label"] for t in DATA_TYPES if t["profile"]}

METHOD_LABEL = {
    "exact": "Same name as the template",
    "alias": "Known alternative name",
    "combined": "Combined into one column",
    "fuzzy": "Similar spelling",
    "llm": "AI suggestion",
    "manual": "Chosen by a person",
    "extra": "Not in the template: kept as extra column",
}

# ------------------------------------------------------------------ routes
@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    """Browser form posts get a page with the message and a way back; API calls and fetch() get JSON."""
    if (exc.status_code in (401, 404) or request.url.path.startswith("/api/")
            or "text/html" not in request.headers.get("accept", "")):
        return await http_exception_handler(request, exc)
    resp = page("Something needs fixing", f"""{head("Something needs fixing", actions='<a class="btn" href="/">Back to upload</a>')}
<div class="card" role="alert"><p style="margin:0"><b>{e(str(exc.detail))}</b></p></div>""")
    resp.status_code = exc.status_code
    return resp


@app.get("/", response_class=HTMLResponse)
def home(user=Depends(auth)):
    profiles = "".join(
        f'<option value="{e(t["profile"])}" selected>{e(t["label"])}</option>' if t["profile"] else
        f'<option value="{e(t["id"])}" disabled>{e(t["label"])} (coming soon)</option>'
        for t in DATA_TYPES)
    jobs = sorted((p for p in JOBS.iterdir() if (p / "meta.json").exists()),
                  key=lambda p: p.stat().st_mtime, reverse=True)[:15]
    rows = ""
    for d in jobs:
        m = _meta(d)
        label, colour = STATUS.get(m["status"], (m["status"], "grey"))
        rows += (f'<tr><td><a href="/jobs/{d.name}">{e(m["client"])}</a></td><td>{e(m["created"][:16])}</td>'
                 f'<td class="mono">{e(", ".join(m["files"]))}</td><td>{m.get("stats", {}).get("rows_out", "")}</td>'
                 f'<td><span class="pill {colour}">{label}</span></td></tr>')
    recent = (f'<h2>Recent uploads</h2><div class="scroll"><table><tr><th>Client</th><th>Uploaded</th>'
              f'<th>Files</th><th>Rows</th><th>Status</th></tr>{rows}</table></div>') if rows else ""
    return page("Data Cleaning", f"""
{head("Data Cleaning")}
<form class="card" method="post" action="/upload" enctype="multipart/form-data">
<label>Client</label><input type="text" name="client" required>
<label>Data type</label><select name="profile">{profiles}</select>
<label>Files</label><div class="drop"><input type="file" name="files" multiple required
accept=".csv,.xlsx,.xls,.xlsm,.tsv,.txt"><div style="margin-top:8px">You can select several files; duplicates across files are merged.</div></div>
<div style="margin-top:20px"><button type="submit">Upload</button></div></form>{recent}
<p class="muted" style="margin-top:24px"><a href="/data-dictionary">Data dictionary</a>: what each of the 70 import columns means.</p>
<script>const dz=document.querySelector('.drop');['dragenter','dragover'].forEach(t=>dz.addEventListener(t,()=>dz.classList.add('dragover')));
['dragleave','drop'].forEach(t=>dz.addEventListener(t,()=>dz.classList.remove('dragover')));</script>""")


@app.get("/data-dictionary", response_class=HTMLResponse)
def data_dictionary(user=Depends(auth)):
    rows = build_dictionary()
    cols = "".join(f"<th>{e(f)}</th>" for f in DICT_FIELDS)
    body = "".join("<tr>" + "".join(f"<td>{e(r[f])}</td>" for f in DICT_FIELDS) + "</tr>" for r in rows)
    n_conf = sum(1 for r in rows if r["To confirm"])
    subtitle = (f"The {len(rows)} columns of the WealthAI prospect import file. Type, required, allowed values and "
                f"aliases come straight from the cleaning rules. {n_conf} meanings were inferred from the column name "
                'and are marked "To confirm".')
    return page("Data dictionary", f"""
{head("Data dictionary", subtitle, '<a class="btn ghost" href="/">Back</a>')}
<div class="scroll" style="max-height:75vh"><table><tr>{cols}</tr>{body}</table></div>""", active="/data-dictionary")


@app.post("/upload")
async def upload(background: BackgroundTasks, client: str = Form(...), profile: str = Form(...),
                 files: list[UploadFile] = File(...), user=Depends(auth)):
    if any(t["id"] == profile and not t["profile"] for t in DATA_TYPES):
        raise HTTPException(400, f"{profile.capitalize()} uploads are coming soon")
    if profile not in {p["id"] for p in list_profiles()}:
        raise HTTPException(400, "Unknown profile")
    # Uploaded files are read into memory, cleaned and then dropped: the originals are never written to disk.
    saved, names = [], []
    for i, f in enumerate(files):
        name = Path(f.filename or f"file{i}").name
        if Path(name).suffix.lower() not in ALLOWED_EXT:
            raise HTTPException(400, f"{name}: only CSV or Excel files are accepted")
        data = await f.read()
        await f.close()
        if len(data) > MAX_BYTES:
            raise HTTPException(400, f"{name}: file is larger than 25 MB")
        saved.append((name, data))
        names.append(name)
    job_id = str(uuid.uuid4())
    d = JOBS / job_id
    d.mkdir(parents=True)
    _save_meta(d, {"client": client, "profile": profile, "uploaded_by": user, "files": names,
                   "created": datetime.now().isoformat(), "stats": {}, "status": "processing"})
    # Cleaning (and any AI calls) runs after the response, in a worker thread: the browser is not kept waiting
    # and other people's pages keep working.
    background.add_task(_process, d, saved, profile)
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


def _process(d: Path, saved: list, profile: str):
    m = _meta(d)
    try:
        result = clean_files(saved, profile)
        write_outputs(result, d / "out", "prospects")
    except UploadProblem as exc:    # empty file, headers only, blank rows only: say exactly that
        shutil.rmtree(d / "out", ignore_errors=True)
        m.update(status="failed", error=str(exc), error_title="Nothing to clean")
        _save_meta(d, m)
        return
    except Exception as exc:    # a file we could not read gives a message, not a server error
        shutil.rmtree(d / "out", ignore_errors=True)
        print(f"[upload] could not process {m['files']}: {type(exc).__name__}: {exc}")
        kind = type(exc).__name__
        why = ("an Excel file is damaged, password-protected or not really an Excel file" if kind in ("BadZipFile", "XLRDError")
               else "a file is not a CSV or Excel table the engine can read")
        m.update(status="failed", error=f"Could not read these files: {why}. Open it in Excel, save it again as "
                                        f"CSV or .xlsx and upload it again ({kind}).")
        _save_meta(d, m)
        return
    finally:
        saved.clear()           # drop the uploaded bytes; only the cleaned results are kept
    m.update(stats=result.stats, status="needs_review" if result.can_import else "blocked")
    _save_meta(d, m)


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job(job_id: str, user=Depends(auth)):
    d = _job_dir(job_id)
    m = _meta(d)
    if m["status"] == "processing":
        return HTMLResponse(page(f"{m['client']} upload", f"""<meta http-equiv="refresh" content="2">
{head(e(m['client']), badge='<span class="pill grey">Cleaning…</span>')}
<div class="loading"><div class="spinner" role="status" aria-label="Cleaning"></div>
<div><b style="font-size:17px">Cleaning…</b><div class="muted" style="margin-top:4px">Reading and cleaning {len(m['files'])} file(s). This page refreshes by itself.</div></div></div>""").body)
    if m["status"] != "failed" and not (d / "out" / "prospects_report.json").exists():
        m.update(status="failed", error="The cleaned files for this upload are missing. Please upload it again.")
    if m["status"] == "failed":
        return page(f"{m['client']} upload", f"""{head(e(m['client']), actions='<a class="btn" href="/">Upload again</a>',
            badge=f'<span class="pill red">{e(m.get("error_title", "Could not read files"))}</span>')}
<div class="card" role="alert"><p style="margin:0 0 8px"><b>{e(m.get('error', ''))}</b></p>
<p class="muted" style="margin:0 0 4px">Files: <span class="mono">{e(', '.join(m['files']))}</span></p>
<p class="muted" style="margin:0">Fix the file and upload it again. Rows with extra or missing cells and blank rows
are fine; the file needs a header row and at least one row of data.</p></div>""")
    rep = json.loads((d / "out" / "prospects_report.json").read_text())
    data = pd.read_csv(d / "out" / "prospects_cleaned.csv", dtype=str, keep_default_na=False)
    s = {"rows_in": 0, "rows_out": 0, "cells_changed": 0, "errors": 0, "warnings": 0, "extra_columns": 0,
         "template_columns": len(data.columns), **m["stats"]}
    label, colour = STATUS.get(m["status"], (m["status"], "grey"))

    cards = "".join(f'<div class="stat {cls}"><div>{k}</div><b>{v}</b></div>' for k, v, cls in [
        ("Rows received", s["rows_in"], ""), ("Rows to import", s["rows_out"], ""),
        ("Possible duplicates", s.get("possible_duplicates", 0), ""), ("Cells cleaned", s["cells_changed"], "s-green"),
        ("Errors", s["errors"], "s-red"), ("Warnings", s["warnings"], "s-amber"),
        ("Extra columns kept", s["extra_columns"], "")])

    editable = m["status"] in ("needs_review", "blocked")
    prof = load_profile(m["profile"])
    choices = dict(prof.get("allowed_values") or {})
    if prof.get("leadsource"):
        choices[prof["leadsource"]["column"]] = prof["leadsource"].get("allowed", [])
    date_cols = set(prof.get("date_columns", []))

    def fill_input(col: str, name: str = "value", required: bool = True) -> str:
        req = " required" if required else ""
        if col in choices:
            return (f'<select name="{e(name)}"{req}><option value=""></option>'
                    + "".join(f"<option>{e(v)}</option>" for v in choices[col]) + "</select>")
        return f'<input name="{e(name)}"{req} type="{"date" if col in date_cols else "text"}" placeholder="value">'

    def who(n: int) -> str:
        """A few words to recognise row n by (name, else email, else company)."""
        if not 1 <= n <= len(data):
            return ""
        r = data.iloc[n - 1]
        for c in ("Full name", "Email", "Company name"):
            if c in data.columns and r[c]:
                return str(r[c])
        return ""

    def row_link(n: int, col: str) -> str:
        return f'<a class="rowlink" onclick="goRow({n},{e(json.dumps(col))})">{n}</a>'

    # Possible duplicates: one card per group, with Merge and Keep separate
    dups = duplicate_groups(rep["issues"])
    show_cols = [c for c in ("Full name", "Email", "Phone", "Date of birth", "Company name", "Postcode")
                 if c in data.columns]
    dup_html = ""
    for gid, g in dups.items():
        rws = [n for n in g["rows"] if 1 <= n <= len(data)]
        cols_g = [c for c in show_cols if any(data.iloc[n - 1][c] for n in rws)]
        trs = ""
        for n in rws:
            r = data.iloc[n - 1]
            tds = "".join(f'<td class="{"diff" if len({str(data.iloc[k - 1][c]).casefold() for k in rws}) > 1 else ""}">'
                          f'{e(r[c])}</td>' for c in cols_g)
            trs += f"<tr><td>{row_link(n, cols_g[0] if cols_g else '')}</td>{tds}</tr>"
        strength = g["why"].split(":")[0]
        acts = ""
        if editable and len(rws) > 1:
            hidden = (f'<input type="hidden" name="group" value="{e(gid)}">'
                      f'<input type="hidden" name="rows" value="{",".join(map(str, rws))}">')
            acts = (f'<div class="acts"><form method="post" action="/jobs/{job_id}/duplicates">{hidden}'
                    f'<input type="hidden" name="action" value="merge"><button class="small">Merge into row {rws[0]}</button></form>'
                    f'<form method="post" action="/jobs/{job_id}/duplicates">{hidden}'
                    f'<input type="hidden" name="action" value="keep"><button class="btn ghost small">Keep separate</button></form></div>')
        dup_html += (f'<div class="card dup"><div class="dhead"><b>{e(gid)}</b>'
                     f'<span class="pill {"red" if strength == "strong" else "amber" if strength == "medium" else "grey"}">{e(g["why"])}</span>'
                     f'<span class="muted" style="font-size:13px">{len(rws)} rows</span>{acts}</div>'
                     f'<div class="scroll"><table><tr><th>Row</th>{"".join(f"<th>{e(c)}</th>" for c in cols_g)}</tr>{trs}</table></div></div>')
    if dup_html:
        dup_html = (f'<details class="collapse" open><summary><h2>Possible duplicates ({len(dups)} group{"s" if len(dups) != 1 else ""})</h2></summary>'
                    '<p class="muted" style="margin-top:0">These rows may be the same prospect. Nothing has been merged. '
                    '<b>Merge</b> keeps the first row, fills its blank cells from the others and removes the others '
                    '(where values differ, the first row\'s value is kept and the other is noted). <b>Keep separate</b> '
                    'removes the warning. Highlighted cells differ between the rows.</p>' + dup_html + '</details>')

    # Things to check, grouped: one line per kind of problem, with the rows it affects
    groups: dict[tuple, dict] = {}
    for i in rep["issues"]:
        g = groups.setdefault((i["severity"], i["column"], i["message"]), {"rows": [], "values": []})
        if i["row"] is not None:
            g["rows"].append(int(i["row"]))
        if i["value"] not in (None, "") and i["value"] not in g["values"]:
            g["values"].append(i["value"])
    group_rows = ""
    for (sev, col, msg), g in groups.items():
        c = {"error": "red", "warning": "amber"}.get(sev, "grey")
        rows = g["rows"]
        shown_rows = ", ".join(row_link(n, col) for n in rows[:15])
        if len(rows) > 15:
            shown_rows += (f' <details style="display:inline"><summary class="muted" style="display:inline;cursor:pointer">'
                           f'+{len(rows) - 15} more</summary>{", ".join(row_link(n, col) for n in rows[15:])}</details>')
        vals = ", ".join(map(str, g["values"][:3])) + (" …" if len(g["values"]) > 3 else "")
        fill = ""
        if editable and col and rows and "missing" in msg.lower() and col in data.columns:
            fill = (f'<form class="fill" method="post" action="/jobs/{job_id}/fill">'
                    f'<input type="hidden" name="column" value="{e(col)}">'
                    f'<input type="hidden" name="rows" value="{",".join(map(str, rows))}">{fill_input(col)}'
                    f'<button>Fill {len(rows)} cell{"s" if len(rows) > 1 else ""}</button></form>')
            if len(rows) > 1:
                each = "".join(f'<tr><td>{row_link(n, col)}</td><td class="muted">{e(who(n))}</td>'
                               f'<td>{fill_input(col, f"v::{n}", required=False)}</td></tr>' for n in rows)
                fill += (f'<details class="each"><summary>Or fill each row separately</summary>'
                         f'<form method="post" action="/jobs/{job_id}/fill-each">'
                         f'<input type="hidden" name="column" value="{e(col)}">'
                         f'<table><tr><th>Row</th><th>Who</th><th>{e(col)}</th></tr>{each}</table>'
                         f'<button class="small" style="margin-top:6px">Save these values</button>'
                         f'<span class="muted" style="font-size:12px;margin-left:6px">Rows left blank stay as they are.</span>'
                         f'</form></details>')
        group_rows += (f'<tr data-sev="{sev}"><td><span class="pill {c}">{sev}</span></td>'
                       f'<td><b>{len(rows) or ""}</b></td><td>{e(col)}</td><td>{e(msg)}{fill}</td>'
                       f'<td class="muted">{shown_rows}</td><td class="mono">{e(vals)}</td></tr>')

    issue_rows = ""
    for i in rep["issues"]:
        sev = i["severity"]
        c = {"error": "red", "warning": "amber"}.get(sev, "grey")
        row = "" if i["row"] is None else row_link(int(i["row"]), i["column"] or "")
        issue_rows += (f'<tr data-sev="{sev}"><td><span class="pill {c}">{sev}</span></td><td>{row}</td>'
                       f'<td>{e(i["column"])}</td><td>{e(i["message"])}</td><td class="mono">{e(i["value"])}</td></tr>')

    # Preview with cell highlights
    changes = pd.read_excel(d / "out" / "prospects_review.xlsx", sheet_name="Changes", dtype=str)
    marks: dict[tuple, str] = {}
    for _, ch in changes.iterrows():
        marks[(int(float(ch["row"])), ch["column"])] = "changed"
    for i in rep["issues"]:
        if i["row"] is not None and i["column"] and i["severity"] in ("warning", "error"):
            key = (int(i["row"]), i["column"])
            if marks.get(key) != "error":
                marks[key] = i["severity"]
    cols = list(data.columns)                      # every column, in import-file order
    empty = {c for c in cols if not (data[c] != "").any()}
    n_tmpl = s["template_columns"]
    tmpl_cols = set(data.columns[:n_tmpl])
    head_cells = "".join(f'<th class="{"" if c in tmpl_cols else "extra"}{" empty" if c in empty else ""}">{e(c)}</th>'
                   for c in cols)
    body = ""
    shown = data.head(PREVIEW_MAX_ROWS)
    for r_i, r in shown.iterrows():
        ce = " contenteditable" if editable else ""
        tds = "".join(f'<td class="{marks.get((r_i + 1, c), "")}{" empty" if c in empty else ""}"{ce}>{e(r[c])}</td>'
                      for c in cols)
        body += f"<tr data-r='{r_i + 1}'><td class='muted'>{r_i + 1}</td>{tds}</tr>"
    preview_note = (f"All {len(data)} rows and {len(cols)} columns ({n_tmpl} template + {len(cols) - n_tmpl} extra), "
                    "exactly as they will be imported." if len(data) <= PREVIEW_MAX_ROWS else
                    f"First {PREVIEW_MAX_ROWS} of {len(data)} rows (download the CSV for the rest), all {len(cols)} columns.")

    order = {k: i for i, k in enumerate(METHOD_LABEL)}
    rows_m = sorted(((f, x) for f, xs in rep["mappings"].items() for x in xs),
                    key=lambda fx: (fx[0], order.get(fx[1]["method"], 9)))
    free_targets = [c for c in data.columns[:s["template_columns"]] if not (data[c] != "").any()]

    def choice(x: dict) -> str:
        """What a person can do with this match: remember a guessed match, or move an extra column."""
        if x["method"] in ("fuzzy", "llm"):
            return (f'<label style="margin:0;font-weight:400"><input type="checkbox" name="remember" checked '
                    f'value="{e(x["source"])}||{e(x["target"])}"> remember</label>')
        if x["method"] == "extra" and editable:
            opts = "".join(f"<option>{e(t)}</option>" for t in free_targets)
            return (f'<select name="move::{e(x["source"])}" style="font-size:12px;padding:3px">'
                    f'<option value="">keep as extra column</option>{opts}</select>')
        return ""
    mapping = "".join(
        f'<tr><td class="mono">{e(f)}</td><td class="mono">{e(x["source"])}</td>'
        f'<td>{e(x["source"]) + " (new column)" if x["method"] == "extra" else e(x["target"])}</td>'
        f'<td><span class="pill {"grey" if x["method"] in ("exact", "alias", "combined", "manual") else "amber" if x["method"] in ("fuzzy", "llm") else "purple" if x["method"] == "extra" else ""}">'
        f'{e(METHOD_LABEL.get(x["method"], x["method"]))}</span></td>'
        f'<td>{"" if x["method"] == "extra" else format(x["confidence"], ".0%")}</td><td>{choice(x)}</td></tr>'
        for f, x in rows_m)
    ai_ls = rep.get("ai_leadsources") or {}
    ls_rows = "".join(
        f'<tr><td>{e(raw)}</td><td>{e(cat)}</td><td><label style="margin:0;font-weight:400"><input type="checkbox" '
        f'name="ls::{e(raw)}" value="{e(cat)}" checked> remember</label></td></tr>' for raw, cat in ai_ls.items())
    ls_html = (f'<h3 style="font-size:14px;margin:14px 0 6px">Lead sources suggested by AI</h3><div class="scroll">'
               f'<table><tr><th>Value in the file</th><th>AI chose</th><th></th></tr>{ls_rows}</table></div>') if ls_rows else ""
    filled = sum(1 for c in data.columns[:s["template_columns"]] if (data[c] != "").any())
    mapping_html = f"""<p class="muted" style="margin-top:0">Each row is one column from the uploaded file (or one label found
inside its Notes) and where it went in the WealthAI import file. {filled} of {s['template_columns']} template columns received data.</p>
<details style="margin-bottom:10px"><summary style="cursor:pointer">What do these columns mean?</summary>
<table style="margin-top:8px"><tr><th>Column</th><th>Meaning</th></tr>
<tr><td>File</td><td>The uploaded file the column came from. "Notes field" means labels found inside the Notes text
(e.g. <i>Occupation: Surgeon | Hobby: Polo</i>), each turned into its own column.</td></tr>
<tr><td>Source column</td><td>The column header (or Notes label) exactly as the client wrote it.</td></tr>
<tr><td>Mapped to</td><td>The WealthAI template column that now holds this data, or "(new column)" when nothing in the
template fits and the data is kept as an extra column after the 70 template columns.</td></tr>
<tr><td>How</td><td><b>Same name</b>: identical to a template column (ignoring case and punctuation).
<b>Known alternative name</b>: listed as an alias in the profile (e.g. DOB → Date of birth).
<b>Combined</b>: First name + Surname joined into Full name.
<b>Similar spelling</b>: a near-identical header (e.g. Postcde → Postcode); worth a glance.
<b>AI suggestion</b>: chosen by AI from the header and a few masked example values; worth a glance.
<b>Not in the template</b>: kept as an extra column so no information is lost.</td></tr>
<tr><td>Confidence</td><td>How sure the match is: 100% for same name, alias and combined; the similarity score for
similar spelling; the AI's own score for AI suggestions (only used at 80% or more).</td></tr></table>
<p class="muted">Wrong match or a column you want somewhere else? Use "Your choice" below, then "Save my choices".</p></details>
<form method="post" action="/jobs/{job_id}/learn">
<div class="scroll" style="max-height:420px"><table><tr><th>File</th><th>Source column</th><th>Mapped to</th>
<th>How</th><th>Confidence</th><th>Your choice</th></tr>{mapping}</table></div>{ls_html}
<div class="row" style="margin-top:10px"><button>Save my choices</button><span class="muted" style="font-size:13px">
Remembered matches are used by rule for every future upload (no AI, no review). Moving an extra column puts its
values into the chosen column in this upload too.</span></div></form>"""

    can_import = m["status"] == "needs_review"
    ai_note = ("Short plain-English summary of the issues. Client data are never sent." if llm.enabled()
               else "AI is not switched on, so this gives a rule-based summary.")
    import_note = m.get("import_message", "")
    return page(f"{m['client']} upload", f"""
{head(e(m['client']), badge=f'<span class="pill {colour}">{label}</span>', actions=f"""
 <a class="btn ghost" href="/jobs/{job_id}/files/import_csv">Download cleaned CSV</a>
 <a class="btn ghost" href="/jobs/{job_id}/files/review_xlsx">Download review workbook</a>
 <a class="btn ghost" href="/">New upload</a>
 <button disabled title="Coming soon">Approve and import to WealthAI<span class="soon">Coming soon</span></button>""")}
<ul class="files">{''.join(f'<li>{e(n)}</li>' for n in m['files'])}
<li class="chosen"><span><b>Client:</b> {e(m['client'])}</span><span><b>Data type:</b> {e(PROFILE_LABEL.get(m['profile'], m['profile']))}</span>
<span><b>Uploaded:</b> {e(m['created'][:16].replace('T', ' '))}</span></li></ul>
<div class="grid">{cards}</div>
{f'<p class="muted" style="margin-top:16px">{e(import_note)}</p>' if import_note else ''}
{'' if can_import or m['status'] != 'blocked' else '<p class="pill red" style="margin-top:12px">Fix the errors below in your file and upload it again.</p>'}

{dup_html}
<h2>Things to check ({len(groups)} kinds, {len(rep['issues'])} in total)</h2>
{f'<p class="pill green">{e(m["review_message"])}</p>' if m.get("review_message") else ''}
<div class="row" style="margin-bottom:10px">
 <button id="sumbtn" onclick="summarise()">Summarise with AI</button>
 <span class="muted" style="font-size:13px">{ai_note}</span></div>
<div id="sumwrap" class="card" style="display:none;margin-bottom:12px;position:relative;padding-bottom:48px">
<div id="summary"></div>
<button id="copybtn" class="btn ghost small" onclick="copySummary()" style="position:absolute;right:12px;bottom:12px">Copy</button></div>
<div class="row filters" style="margin-bottom:8px">
 <button class="on" onclick="f('all',this)">All</button><button onclick="f('error',this)">Errors</button>
 <button onclick="f('warning',this)">Warnings</button><button onclick="f('info',this)">Info</button></div>
<div class="scroll" style="max-height:420px"><table><tr><th>Level</th><th>Rows</th><th>Column</th><th>What we found</th>
<th>Which rows</th><th>Values</th></tr>{group_rows}</table></div>
<details style="margin-top:8px"><summary style="cursor:pointer" class="muted">Show every row separately ({len(rep['issues'])})</summary>
<div class="scroll" style="max-height:340px;margin-top:6px"><table><tr><th>Level</th><th>Row</th><th>Column</th><th>What we found</th><th>Value</th></tr>{issue_rows}</table></div></details>

<h2>Preview of cleaned data</h2>
<p class="legend"><span><span class="pill green">cleaned</span> changed by a rule</span><span><span class="pill amber">check</span> warning</span>
<span><span class="pill red">fix</span> error</span><span><span class="pill purple">extra</span> column kept beyond the template</span>
</p>
<div id="pvwrap">
<div class="row" style="margin-bottom:8px"><span class="muted">{e(preview_note)}</span>
 <label style="margin:0;font-weight:400;font-size:13px"><input type="checkbox" id="hideempty" onchange="toggleEmpty(this.checked)">
 Hide the {len(empty)} empty columns</label>
 <button id="fsbtn" class="btn ghost small" style="margin-left:auto" onclick="fullScreen()">Full screen</button></div>
{'<p class="muted" style="font-size:13px;margin:0 0 6px">Click any cell to correct it, then save. The checks run again on the saved file.</p>' if editable else ''}
<div class="row" id="savebar" style="display:none;margin-bottom:8px"><button onclick="saveEdits()">Save <span id="nedits">0</span> change(s)</button>
<button class="btn ghost" onclick="location.reload()">Discard</button></div>
<div class="scroll" id="pvbox" style="max-height:640px"><table class="preview"><tr><th>#</th>{head_cells}</tr>{body}</table></div>
</div>

<h2>Column mapping</h2>{mapping_html}
<script>const COLS={json.dumps(cols)};const EDITS={{}};
document.querySelectorAll('.preview td[contenteditable]').forEach(td=>{{td.dataset.o=td.textContent;
 td.addEventListener('blur',()=>{{const r=td.parentElement.dataset.r,c=COLS[td.cellIndex-1],k=r+'\u0001'+c;
  if(td.textContent!==td.dataset.o){{EDITS[k]={{row:+r,column:c,value:td.textContent}};td.classList.add('edited')}}
  else{{delete EDITS[k];td.classList.remove('edited')}}
  const n=Object.keys(EDITS).length;document.getElementById('nedits').textContent=n;
  document.getElementById('savebar').style.display=n?'flex':'none'}});
 td.addEventListener('keydown',ev=>{{if(ev.key==='Enter'){{ev.preventDefault();td.blur()}}}})}});
async function saveEdits(){{const r=await fetch('/jobs/{job_id}/edit',{{method:'POST',headers:{{'Content-Type':'application/json'}},
 body:JSON.stringify({{edits:Object.values(EDITS)}})}});if(r.ok)location.reload();else alert('Could not save ('+r.status+')')}}
function goRow(n,col){{const tr=document.querySelector('.preview tr[data-r="'+n+'"]');
 if(!tr){{alert('Row '+n+' is beyond the preview; download the CSV to see it.');return}}
 document.querySelectorAll('.preview .hl,.preview .hlcell').forEach(x=>x.classList.remove('hl','hlcell'));
 tr.classList.add('hl');const box=document.getElementById('pvbox');
 box.scrollIntoView({{behavior:'smooth',block:'start'}});
 box.scrollTop=tr.offsetTop-box.querySelector('tr').offsetHeight-8;
 const i=COLS.indexOf(col);if(i>=0){{const td=tr.cells[i+1];td.classList.add('hlcell');
  if(td.style.display==='none'){{document.getElementById('hideempty').checked=false;toggleEmpty(false)}}
  box.scrollLeft=Math.max(0,td.offsetLeft-box.clientWidth/3)}}}}
function fullScreen(){{const w=document.getElementById('pvwrap');
 if(document.fullscreenElement||document.webkitFullscreenElement){{(document.exitFullscreen||document.webkitExitFullscreen).call(document)}}
 else{{(w.requestFullscreen||w.webkitRequestFullscreen).call(w)}}}}
['fullscreenchange','webkitfullscreenchange'].forEach(ev=>document.addEventListener(ev,()=>{{
 document.getElementById('fsbtn').textContent=(document.fullscreenElement||document.webkitFullscreenElement)?'Exit full screen':'Full screen'}}));
function toggleEmpty(h){{document.querySelectorAll('.preview .empty').forEach(c=>c.style.display=h?'none':'')}}
function f(s,b){{document.querySelectorAll('.filters button').forEach(x=>x.classList.remove('on'));b.classList.add('on');
document.querySelectorAll('tr[data-sev]').forEach(r=>r.style.display=(s==='all'||r.dataset.sev===s)?'':'none')}}
async function copySummary(){{const t=document.getElementById('summary').innerText.trim(),cp=document.getElementById('copybtn');
 try{{await navigator.clipboard.writeText(t)}}catch(e){{const a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove()}}
 cp.textContent='Copied';setTimeout(()=>cp.textContent='Copy',1500)}}
async function summarise(){{const b=document.getElementById('sumbtn'),box=document.getElementById('summary'),wrap=document.getElementById('sumwrap'),cp=document.getElementById('copybtn');
b.disabled=true;b.textContent='Summarising…';
try{{const r=await fetch('/jobs/{job_id}/summary',{{method:'POST'}});if(!r.ok)throw new Error(r.status);
const j=await r.json();box.innerHTML=j.html;wrap.style.display='block';cp.style.display='';b.textContent='Summarise again'}}
catch(err){{box.innerHTML='<p class="pill red">Could not create the summary ('+err.message+')</p>';wrap.style.display='block';cp.style.display='none';b.textContent='Summarise with AI'}}
b.disabled=false}}</script>
""")


@app.get("/jobs/{job_id}/files/{kind}")
def download(job_id: str, kind: str, user=Depends(auth)):
    d = _job_dir(job_id)
    files = {"import_csv": "prospects_cleaned.csv", "review_xlsx": "prospects_review.xlsx",
             "report_json": "prospects_report.json"}
    if kind not in files:
        raise HTTPException(404)
    client = "".join(ch for ch in _meta(d)["client"] if ch.isalnum() or ch in " _-").strip() or "client"
    return FileResponse(d / "out" / files[kind], filename=f"{client} {files[kind]}")


def _summary_html(text: str, source: str) -> str:
    """Turn the summary text (a lead sentence plus '- ' bullets) into safe HTML."""
    paras, bullets = [], []
    for line in text.replace("**", "").splitlines():
        line = line.strip()
        if line.startswith(("- ", "• ", "* ")):
            bullets.append(f"<li>{e(line[2:])}</li>")
        elif line:
            paras.append(f"<p style='margin:0 0 8px'>{e(line)}</p>")
    label = ("Summary by AI: check against the table below before acting." if source == "ai"
             else "Rule-based summary (AI not configured or unavailable).")
    return (f"{''.join(paras)}{'<ul style=margin:0;padding-left:20px>' + ''.join(bullets) + '</ul>' if bullets else ''}"
            f"<p class='muted' style='font-size:12px;margin:10px 0 0'>{label}</p>")


@app.post("/jobs/{job_id}/summary")
def summary(job_id: str, user=Depends(auth)):
    """Summarise the job's 'Things to check'. AI summaries are cached per job (the issues never change)."""
    d = _job_dir(job_id)
    cache = d / "out" / "summary.json"
    if cache.exists():
        c = json.loads(cache.read_text())
        return JSONResponse({**c, "html": _summary_html(c["text"], c["source"])})
    rep = json.loads((d / "out" / "prospects_report.json").read_text())
    text, source = summarise(rep["issues"], _meta(d)["stats"])
    if source == "ai":
        cache.write_text(json.dumps({"text": text, "source": source}))
    return JSONResponse({"text": text, "source": source, "html": _summary_html(text, source)})


@app.post("/jobs/{job_id}/approve")
def approve(job_id: str, user=Depends(auth)):
    d = _job_dir(job_id)
    m = _meta(d)
    if m["status"] != "needs_review":
        raise HTTPException(409, "This upload cannot be imported in its current state")
    ok, message = importer.push(d / "out" / "prospects_cleaned.csv", m)
    m.update(status="imported" if ok else "import_failed", import_message=message,
             approved_by=user, approved_at=datetime.now().isoformat())
    _save_meta(d, m)
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


def _editable_job(job_id: str) -> tuple[Path, dict]:
    d = _job_dir(job_id)
    m = _meta(d)
    if m["status"] not in ("needs_review", "blocked"):
        raise HTTPException(409, "This upload can no longer be changed")
    return d, m


def _after_review(d: Path, m: dict, result, message: str):
    """Store the rechecked result's state and drop the cached summary (the issues changed)."""
    m.update(stats=result.stats, status="needs_review" if result.can_import else "blocked",
             review_message=message, reviewed_at=datetime.now().isoformat())
    (d / "out" / "summary.json").unlink(missing_ok=True)
    _save_meta(d, m)


@app.post("/jobs/{job_id}/edit")
async def edit_cells(job_id: str, request: Request, user=Depends(auth)):
    """Cell corrections typed into the preview: [{row, column, value}]."""
    d, m = _editable_job(job_id)
    edits = (await request.json()).get("edits") or []
    result = await run_in_threadpool(apply_edits, d / "out", m["profile"], edits)
    _after_review(d, m, result, f"Saved {len(edits)} change(s) by {user}; checks run again.")
    return JSONResponse({"ok": True, "status": m["status"]})


@app.post("/jobs/{job_id}/fill")
def fill_cells(job_id: str, column: str = Form(...), rows: str = Form(...), value: str = Form(...),
               user=Depends(auth)):
    """Fill the same value into every row of one 'missing' issue (e.g. lead source for an event list)."""
    d, m = _editable_job(job_id)
    nums = [int(x) for x in rows.split(",") if x.strip().isdigit()]
    edits = [{"row": n, "column": column, "value": value, "rule": "filled in portal"} for n in nums]
    result = apply_edits(d / "out", m["profile"], edits)
    _after_review(d, m, result, f"Filled {column} = {value} in {len(nums)} row(s); checks run again.")
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@app.post("/jobs/{job_id}/fill-each")
async def fill_each(job_id: str, request: Request, user=Depends(auth)):
    """A different value per row for one column: form fields column and v::<row>. Blank rows are skipped."""
    d, m = _editable_job(job_id)
    form = await request.form()
    column = str(form.get("column", ""))
    edits = [{"row": int(k[3:]), "column": column, "value": str(v).strip(), "rule": "filled in portal"}
             for k, v in form.multi_items() if k.startswith("v::") and k[3:].isdigit() and str(v).strip()]
    if edits:
        result = await run_in_threadpool(apply_edits, d / "out", m["profile"], edits)
        _after_review(d, m, result, f"Filled {column} in {len(edits)} row(s) one by one; checks run again.")
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@app.post("/jobs/{job_id}/duplicates")
def duplicates(job_id: str, rows: str = Form(...), action: str = Form(...), group: str = Form(""),
               user=Depends(auth)):
    """One possible-duplicate group: merge its rows into the first, or keep them as separate prospects."""
    d, m = _editable_job(job_id)
    nums = sorted({int(x) for x in rows.split(",") if x.strip().isdigit()})
    if len(nums) < 2 or action not in ("merge", "keep"):
        raise HTTPException(400, "Choose a duplicate group to merge or keep separate")
    label = f"Group {group} " if group else ""
    if action == "merge":
        result = apply_edits(d / "out", m["profile"], merge=nums)
        differed = getattr(result, "merge_differed", [])
        msg = (f"{label}merged rows {', '.join(map(str, nums))} into row {nums[0]}"
               + (f"; kept row {nums[0]}'s value where they differed ({', '.join(differed)})" if differed else "")
               + ". Row numbers below have moved up; checks run again.")
    else:
        result = keep_separate(d / "out", m["profile"], nums)
        msg = f"{label}kept separate (rows {', '.join(map(str, nums))}); checks run again."
    _after_review(d, m, result, msg[0].upper() + msg[1:])
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@app.post("/jobs/{job_id}/learn")
async def learn(job_id: str, request: Request, user=Depends(auth)):
    """Remember confirmed matches for future uploads; move extra columns in this upload."""
    d = _job_dir(job_id)
    m = _meta(d)
    form = await request.form()
    aliases, moves, leadsources = {}, {}, {}
    for v in form.getlist("remember"):
        src, _, tgt = str(v).partition("||")
        aliases[src] = tgt
    for k, v in form.items():
        if k.startswith("move::") and v:
            moves[k[6:]] = str(v)
        elif k.startswith("ls::") and v:
            leadsources[k[4:]] = str(v)
    saved = save_learned(m["profile"], {**aliases, **moves}, leadsources, user)
    parts = []
    if saved["column_aliases"]:
        parts.append(f"{len(saved['column_aliases'])} column match(es)")
    if saved["leadsource_map"]:
        parts.append(f"{len(saved['leadsource_map'])} lead source(s)")
    message = ("Remembered " + " and ".join(parts) + " for future uploads.") if parts else "Nothing to save."
    if moves and m["status"] in ("needs_review", "blocked"):
        result = await run_in_threadpool(apply_edits, d / "out", m["profile"], None, moves)
        _after_review(d, m, result, message + f" Moved {len(moves)} column(s) in this upload; checks run again.")
    else:
        m["review_message"] = message
        _save_meta(d, m)
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


# ------------------------------------------------------------------ JSON API
@app.post("/api/clean")
async def api_clean(profile: str = Form("client_prospects"), files: list[UploadFile] = File(...),
                    user=Depends(auth)):
    """For integrations: send files, get the cleaned rows and issues back as JSON."""
    saved = [(Path(f.filename or "file").name, await f.read()) for f in files]
    try:
        r = await run_in_threadpool(clean_files, saved, profile)     # keep the server responsive meanwhile
    except UploadProblem as exc:
        raise HTTPException(400, str(exc))
    return JSONResponse({
        "can_import": r.can_import, "stats": r.stats,
        "issues": r.issues_df().astype(object).where(r.issues_df().notna(), None).to_dict("records"),
        "rows": r.data.astype(object).where(r.data.notna(), None).to_dict("records"),
    })
