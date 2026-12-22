"""The efficiency features: AI asked once, mappings remembered, upload-wide values, grouped issues,
fixing values in the portal, background processing."""
import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import app.main as portal
from ingest import clean_files, llm
from sample_data import messy_file


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(portal, "JOBS", tmp_path / "jobs")
    (tmp_path / "jobs").mkdir()
    monkeypatch.setenv("WEALTHAI_LEARNED_DIR", str(tmp_path / "learned"))
    monkeypatch.setenv("WEALTHAI_IMPORTS_DIR", str(tmp_path / "imports"))
    return tmp_path / "jobs"


def _upload(c, path, **form):
    r = c.post("/upload", data={"client": "Test", "profile": "client_prospects", **form},
               files=[("files", (path.name, path.read_bytes()))], follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


# ------------------------------------------------------------------ AI asked once
def test_unknown_lead_source_is_one_ai_call_for_all_rows(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "suggest_column_mapping", lambda *a, **k: {})
    monkeypatch.setattr(llm, "classify_leadsources",
                        lambda vals, allowed, intro=None: calls.append(list(vals)) or
                        {v: {"category": "Word of mouth", "confidence": 0.9, "reason": "r"} for v in vals})
    f = tmp_path / "x.csv"
    f.write_text("Name,Source\n" + "".join(f"P{i} Q,LinkedIn\n" for i in range(50)) + "Z Z,Billboard\n")
    r = clean_files([f])
    assert len(calls) == 1 and sorted(calls[0]) == ["Billboard", "LinkedIn"]     # 51 rows, 1 call, 2 values
    assert set(r.data["Leadsource"]) == {"Word of mouth"}
    assert r.ai_leadsources == {"LinkedIn": "Word of mouth", "Billboard": "Word of mouth"}


def test_same_unknown_header_in_several_files_is_asked_once(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "classify_leadsources", lambda *a, **k: {})
    monkeypatch.setattr(llm, "suggest_column_mapping",
                        lambda h, t, s, meanings=None: asked.append(list(h)) or
                        {x: {"target": "Liquidity floor", "confidence": 0.95, "reason": "r"} for x in h if "liquid" in x.lower()})
    files = []
    for n in range(3):
        f = tmp_path / f"f{n}.csv"
        f.write_text("Name,Months kept liquid\nA B,6\n")
        files.append(f)
    r = clean_files(files)
    assert asked == [["Months kept liquid"]]                                     # 3 files, 1 question
    assert set(r.data["Liquidity floor"]) == {"6"}


# ------------------------------------------------------------------ remembered mappings
def test_confirmed_matches_are_used_by_rule_next_time(jobs, monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "enabled", lambda: False)
    c = TestClient(portal.app)
    job = _upload(c, messy_file(tmp_path))
    page = c.get(job).text
    assert 'name="move::Account Manager"' in page and "Save my choices" in page
    # move the "Hobbies" extra column into Purpose (a free template column) and remember it; remember a lead source
    r = c.post(job + "/learn", data={"move::Hobbies": "Purpose", "ls::Website": "Word of mouth"}, follow_redirects=True)
    assert "Remembered 1 column match(es) and 1 lead source(s)" in r.text
    out = pd.read_csv(jobs / job.split("/")[-1] / "out" / "prospects_cleaned.csv", dtype=str)
    assert "Hobbies" not in out.columns and out.loc[out["Full name"] == "John Smith", "Purpose"].iloc[0] == "Golf"
    # next upload: Hobbies is mapped by rule, Website is a known lead source
    r2 = clean_files([messy_file(tmp_path)])
    methods = {m["source"]: m["method"] for m in r2.mappings["client_messy_prospects.xlsx"]}
    assert methods["Hobbies"] == "alias"
    assert r2.data.loc[r2.data["Full name"] == "Priya Patel", "Leadsource"].iloc[0] == "Word of mouth"


# ------------------------------------------------------------------ upload-wide values
def test_engine_defaults_fill_blank_cells_only(tmp_path):
    """The engine still supports upload-wide values (used by the CLI/API); the portal form no longer offers them."""
    f = tmp_path / "event.csv"
    f.write_text("Nome,Cognome,Fonte\nAnna,Verdi,\nLuca,Neri,Passaparola\n")
    r = clean_files([f], defaults={"Leadsource": "External Event", "Currency": "EUR"})
    assert list(r.data["Leadsource"]) == ["External Event", "Word of mouth"]       # file value kept
    assert set(r.data["Currency"]) == {"EUR"}


# ------------------------------------------------------------------ grouped issues + fill
def test_issues_are_grouped_and_missing_values_filled_in_one_go(jobs, tmp_path):
    f = tmp_path / "list.csv"
    f.write_text("Name,Email\n" + "".join(f"Person{i} X,p{i}@x.com\n" for i in range(30)))
    c = TestClient(portal.app)
    job = _upload(c, f)
    page = c.get(job).text
    assert page.count("Lead source missing") == 1 + 30                        # one grouped line (+ every-row view)
    assert "Fill 30 cells" in page
    meta = json.loads((jobs / job.split("/")[-1] / "meta.json").read_text())
    assert meta["stats"]["warnings"] >= 60
    rows = ",".join(str(i) for i in range(1, 31))
    r = c.post(job + "/fill", data={"column": "Leadsource", "rows": rows, "value": "External Event"}, follow_redirects=True)
    assert "Filled Leadsource = External Event in 30 row(s)" in r.text and "Lead source missing" not in r.text
    out = pd.read_csv(jobs / job.split("/")[-1] / "out" / "prospects_cleaned.csv", dtype=str)
    assert set(out["Leadsource"]) == {"External Event"}


# ------------------------------------------------------------------ edit cells in the preview
def test_editing_a_cell_fixes_the_error_and_unblocks_import(jobs, tmp_path):
    c = TestClient(portal.app)
    job = _upload(c, messy_file(tmp_path))
    jid = job.split("/")[-1]
    assert json.loads((jobs / jid / "meta.json").read_text())["status"] == "blocked"      # 3 errors
    edits = [{"row": 4, "column": "Email", "value": "priya.patel@example.com"},
             {"row": 4, "column": "Leadsource", "value": "Word of mouth"},
             {"row": 6, "column": "Leadsource", "value": "intermediary"},          # lower case: cleaned by the rules
             {"row": 5, "column": "Date of introduction", "value": "3 December 2025"}]   # tidied by the re-check
    assert c.post(job + "/edit", json={"edits": edits}).json()["status"] == "needs_review"
    out = pd.read_csv(jobs / jid / "out" / "prospects_cleaned.csv", dtype=str)
    assert out.at[3, "Email"] == "priya.patel@example.com" and out.at[5, "Leadsource"] == "Intermediary"
    assert out.at[4, "Date of introduction"] == "2025-12-03"
    changes = pd.read_excel(jobs / jid / "out" / "prospects_review.xlsx", sheet_name="Changes", dtype=str)
    assert (changes["rule"] == "edited in portal").sum() == 4
    assert set(changes["tier"]) <= {"auto", "blank"}
    text = c.get(job).text
    assert "Saved 4 change(s)" in text
    # "please check this date" warnings survive the re-check, except for the date that was edited
    rep = json.loads((jobs / jid / "out" / "prospects_report.json").read_text())
    assert {i["row"] for i in rep["issues"] if i["message"].startswith("Ambiguous date read as")} == {1, 3, 4, 6}
    assert c.post(job + "/approve", follow_redirects=True).status_code == 200


def test_imported_uploads_can_no_longer_be_edited(jobs, tmp_path):
    f = tmp_path / "ok.csv"
    f.write_text("Name,Source\nAnn Lee,Referral\n")
    c = TestClient(portal.app)
    job = _upload(c, f)
    c.post(job + "/approve")
    assert c.post(job + "/edit", json={"edits": [{"row": 1, "column": "Full name", "value": "X"}]}).status_code == 409


# ------------------------------------------------------------------ background processing
def test_upload_returns_before_cleaning_and_page_waits(jobs, tmp_path, monkeypatch):
    seen = {}
    real = portal._process

    def spy(d, saved, profile):
        seen["status_during"] = json.loads((d / "meta.json").read_text())["status"]
        real(d, saved, profile)
    monkeypatch.setattr(portal, "_process", spy)
    c = TestClient(portal.app)
    job = _upload(c, messy_file(tmp_path))
    assert seen["status_during"] == "processing"
    assert "Rows to import" in c.get(job).text


def test_missing_values_can_be_filled_one_row_at_a_time(jobs, tmp_path):
    f = tmp_path / "list.csv"
    f.write_text("Name,Email\nAnn Lee,a@x.com\nBob Ray,b@x.com\nCy Fox,c@x.com\n")
    c = TestClient(portal.app)
    job = _upload(c, f)
    page = c.get(job).text
    assert "Fill 3 cells" in page and "Or fill each row separately" in page
    assert 'name="v::2"' in page and "Bob Ray" in page                       # each row named so you know who it is
    r = c.post(job + "/fill-each", data={"column": "Leadsource", "v::1": "Intermediary",
                                         "v::2": "Word of mouth", "v::3": ""}, follow_redirects=True)
    assert "Filled Leadsource in 2 row(s) one by one" in r.text
    out = pd.read_csv(jobs / job.split("/")[-1] / "out" / "prospects_cleaned.csv", dtype=str, keep_default_na=False)
    assert list(out["Leadsource"]) == ["Intermediary", "Word of mouth", ""]   # blank row left alone


def test_row_numbers_jump_to_the_row_in_the_preview(jobs, tmp_path):
    c = TestClient(portal.app)
    page = c.get(_upload(c, messy_file(tmp_path))).text
    assert 'onclick="goRow(4,&quot;Email&quot;)"' in page                    # quotes escaped inside the attribute
    assert "function goRow" in page and "<tr data-r='4'>" in page


def test_upload_form_has_no_upload_wide_values():
    page = TestClient(portal.app).get("/").text
    assert "values for the whole upload" not in page.lower() and "d_leadsource" not in page


def test_summary_box_has_a_copy_button(jobs, tmp_path):
    c = TestClient(portal.app)
    page = c.get(_upload(c, messy_file(tmp_path))).text
    assert 'id="copybtn"' in page and "function copySummary" in page


# ------------------------------------------------------------------ empty files give a message, not a server error
@pytest.mark.parametrize("name, data, why", [
    ("empty.csv", b"", "the file is empty"),
    ("headers.csv", b"First name,Last name,Email\n", "column headers but no data rows"),
    ("blank.csv", b"\n\n,,\n\n", "only blank rows"),
])
def test_empty_uploads_explain_what_is_wrong(jobs, name, data, why):
    c = TestClient(portal.app)
    r = c.post("/upload", data={"client": "Test", "profile": "client_prospects"}, files=[("files", (name, data))])
    assert r.status_code == 200 and "Nothing to clean" in r.text and why in r.text and "Upload again" in r.text
    api = c.post("/api/clean", data={"profile": "client_prospects"}, files=[("files", (name, data))])
    assert api.status_code == 400 and why in api.json()["detail"]


def test_ragged_and_blank_rows_still_clean(jobs):
    c = TestClient(portal.app)
    data = b"Name,Email\n\nAna Ng,a@x.com,extra cell\nBo Li\n,,\n"
    r = c.post("/upload", data={"client": "Test", "profile": "client_prospects"}, files=[("files", ("r.csv", data))])
    assert r.status_code == 200 and "Ana Ng" in r.text and "Bo Li" in r.text


def test_bad_file_type_shows_a_page(jobs):
    c = TestClient(portal.app)
    r = c.post("/upload", data={"client": "X", "profile": "client_prospects"}, files=[("files", ("x.exe", b"MZ"))],
               headers={"accept": "text/html"})
    assert r.status_code == 400 and "only CSV or Excel" in r.text and "Back to upload" in r.text


# ------------------------------------------------------------------ duplicates: merge or keep separate
DUPS = ("Name,Email,Phone,Country,Source\n"
        "Ana Ng,ana@x.com,,UK,Referral\n"
        "Bo Li,bo@x.com,,UK,Referral\n"
        "Ana Ng,ana@x.com,07700 900123,UK,Referral\n"
        "Cy Do,cy@x.com,,UK,Referral\n"
        "Cy Do,cy2@x.com,,UK,Referral\n")


def test_merge_duplicates_fills_blanks_and_removes_rows(jobs, tmp_path):
    f = tmp_path / "d.csv"
    f.write_text(DUPS)
    c = TestClient(portal.app)
    job = _upload(c, f)
    page = c.get(job).text
    assert "Possible duplicates (2 groups)" in page and "Merge into row 1" in page
    assert '<details class="collapse" open>' in page and "Keep separate" in page
    r = c.post(job + "/duplicates", data={"group": "D1", "rows": "1,3", "action": "merge"}, follow_redirects=True)
    assert "Group D1 merged rows 1, 3 into row 1" in r.text
    out = pd.read_csv(jobs / job.split("/")[-1] / "out" / "prospects_cleaned.csv", dtype=str)
    assert list(out["Full name"]) == ["Ana Ng", "Bo Li", "Cy Do", "Cy Do"]
    assert out.at[0, "Phone"] == "+44 7700 900123"                         # filled from the merged row
    assert "Possible duplicates (1 group)" in r.text and "Merge into row 3" in r.text   # Cy Do moved up


def test_keep_separate_removes_the_warning_for_good(jobs, tmp_path):
    f = tmp_path / "d.csv"
    f.write_text(DUPS)
    c = TestClient(portal.app)
    job = _upload(c, f)
    r = c.post(job + "/duplicates", data={"group": "D2", "rows": "4,5", "action": "keep"}, follow_redirects=True)
    assert "kept separate" in r.text and "Possible duplicates (1 group)" in r.text
    c.post(job + "/edit", json={"edits": [{"row": 2, "column": "Phone", "value": "07700 900456"}]})   # checks run again
    rep = json.loads((jobs / job.split("/")[-1] / "out" / "prospects_report.json").read_text())
    dup_rows = {i["row"] for i in rep["issues"] if "Possible duplicate" in i["message"]}
    assert dup_rows == {1, 3}
    assert rep["stats"]["possible_duplicates"] == 2


# ------------------------------------------------------------------ page details
def test_job_page_approve_is_coming_soon_and_preview_has_full_screen(jobs, tmp_path):
    f = tmp_path / "ok.csv"
    f.write_text("Name,Source\nAnn Lee,Referral\n")
    c = TestClient(portal.app)
    page = c.get(_upload(c, f)).text
    assert '<button disabled title="Coming soon">Approve and import to WealthAI' in page
    assert 'onclick="fullScreen()"' in page
    assert "Client data are never sent" in page or "rule-based summary" in page
