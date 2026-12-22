import pytest
from fastapi.testclient import TestClient
import app.main as portal
from sample_data import client_files, messy_file


@pytest.fixture(scope="module")
def aff(tmp_path_factory):
    """Two made-up client exports and the messy generic file, as upload tuples (name, bytes)."""
    d = tmp_path_factory.mktemp("portal")
    f = client_files(d)
    return {"pair": [(p.name, p.read_bytes()) for p in (f["people"], f["companies"])],
            "entity": (f["companies"].name, f["companies"].read_bytes()),
            "messy": (lambda m: (m.name, m.read_bytes()))(messy_file(d))}


def test_upload_review_approve(tmp_path, monkeypatch, aff):
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    monkeypatch.delenv("WEALTHAI_IMPORT_URL", raising=False)
    monkeypatch.setenv("WEALTHAI_IMPORTS_DIR", str(tmp_path / "imports"))     # never write into the real imports/
    c = TestClient(portal.app)
    assert c.get("/").status_code == 200
    files = [("files", t) for t in aff["pair"]]
    r = c.post("/upload", data={"client": "Northbridge", "profile": "client_prospects"}, files=files,
               follow_redirects=False)
    assert r.status_code == 303
    job = r.headers["location"]
    page = c.get(job)
    assert page.status_code == 200 and "Needs review" in page.text and "Hana Novakova" in page.text
    assert c.get(job + "/files/import_csv").status_code == 200
    assert c.get(job + "/files/review_xlsx").status_code == 200
    r = c.post(job + "/approve", follow_redirects=True)
    assert "Imported" in r.text
    assert len(list((tmp_path / "imports").glob("*_Northbridge_prospects_cleaned.csv"))) == 1


def test_rejects_other_file_types(tmp_path, monkeypatch):
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    c = TestClient(portal.app)
    r = c.post("/upload", data={"client": "X", "profile": "client_prospects"},
               files=[("files", ("evil.exe", b"MZ"))])
    assert r.status_code == 400


def test_api_clean(aff):
    c = TestClient(portal.app)
    r = c.post("/api/clean", data={"profile": "client_prospects"}, files=[("files", aff["entity"])])
    assert r.status_code == 200 and r.json()["rows"][0]["Type"] == "Company"


def test_summary_button(tmp_path, monkeypatch, aff):
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    c = TestClient(portal.app)
    r = c.post("/upload", data={"client": "Test", "profile": "client_prospects"},
               files=[("files", aff["messy"])], follow_redirects=False)
    job = r.headers["location"]
    assert "Summarise with AI" in c.get(job).text
    s = c.post(job + "/summary").json()
    assert s["source"] == "rules" and "<li>" in s["html"] and "block the import" in s["html"]


def test_data_type_options(tmp_path, monkeypatch, aff):
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    c = TestClient(portal.app)
    home = c.get("/").text
    assert '<option value="client_prospects" selected>Prospect</option>' in home
    assert '<option value="client" disabled>Client (coming soon)</option>' in home
    assert '<option value="portfolio" disabled>Portfolio (coming soon)</option>' in home
    for kind in ("client", "portfolio"):
        r = c.post("/upload", data={"client": "X", "profile": kind}, files=[("files", aff["messy"])])
        assert r.status_code == 400 and "coming soon" in r.text


def test_preview_shows_every_row_and_column_and_mapping_explained(tmp_path, monkeypatch, aff):
    import pandas as pd
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    c = TestClient(portal.app)
    files = [("files", t) for t in aff["pair"]]
    job = c.post("/upload", data={"client": "A", "profile": "client_prospects"}, files=files,
                 follow_redirects=False).headers["location"]
    page = c.get(job).text
    data = pd.read_csv(tmp_path / job.split("/")[-1] / "out" / "prospects_cleaned.csv", dtype=str)
    preview = page.split('<table class="preview">')[1].split("</table>")[0]
    assert preview.count("<tr") == len(data) + 1                        # header + every row
    assert preview.count("<th") == len(data.columns) + 1                # "#" + every column
    assert f"All {len(data)} rows" in page and "Data type:</b> Prospect" in page
    assert "What do these columns mean?" in page and "Notes field" in page
    assert "Not in the template: kept as extra column" in page and "Same name as the template" in page


def test_page_wording_file_list_and_ai_button(tmp_path, monkeypatch, aff):
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    c = TestClient(portal.app)
    home = c.get("/").text
    assert "<h1>Data Cleaning</h1>" in home and "Upload client data" not in home
    assert "placeholder=" not in home and "Upload and clean" not in home and "Upload your exports" not in home
    assert '<button type="submit">Upload</button>' in home
    files = [("files", t) for t in aff["pair"]]
    job = c.post("/upload", data={"client": "Northbridge", "profile": "client_prospects"}, files=files,
                 follow_redirects=False).headers["location"]
    page = c.get(job).text
    assert '<ul class="files"><li>prospects_people.csv</li>' in page
    assert "<li>prospects_companies.xlsx</li>" in page
    assert ", prospects_companies" not in page                      # no comma-joined line
    chosen = page.split('<li class="chosen">')[1].split("</li>")[0]       # last row: what was chosen
    assert "Client:</b> Northbridge" in chosen and "Data type:</b> Prospect" in chosen and "Uploaded:" in chosen
    assert "✨" not in page
    assert '<button id="sumbtn" onclick="summarise()">Summarise with AI</button>' in page
    assert "rule-based summary" in page and "disabled" not in page.split('id="sumbtn"')[1].split(">")[0]


def test_data_dictionary_covers_every_template_column():
    from ingest.dictionary import build, load_data_model
    from ingest.pipeline import load_profile
    cols = load_profile("client_prospects")["_template_columns"]
    rows = build()
    assert [r["Column"] for r in rows] == cols and len(rows) == 70
    assert set(load_data_model()) == set(cols) and all(r["Meaning"] and r["Platform field"] for r in rows)
    by = {r["Column"]: r for r in rows}
    assert by["Full name"]["Required"] == "Required" and by["Date of birth"]["Type"] == "Date"
    assert "Individual" in by["Type"]["Allowed values / format"]
    assert by["Liquidity floor"]["Platform field"].endswith("liquidity_floor_months")
    page = TestClient(portal.app).get("/data-dictionary")
    assert page.status_code == 200 and "Tax identification number" in page.text


def test_uploaded_files_are_never_written_to_disk(tmp_path, monkeypatch, aff):
    """Originals are cleaned in memory and dropped: the job folder holds only results and metadata."""
    from starlette.formparsers import MultiPartParser
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    original = aff["pair"][0][1]
    r = TestClient(portal.app).post("/upload", data={"client": "A", "profile": "client_prospects"},
                                    files=[("files", ("upload.xlsx", original))], follow_redirects=False)
    assert r.status_code == 303
    stored = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert not any(p.parent.name == "raw" for p in stored)
    assert all(p.read_bytes() != original for p in stored)
    assert {p.relative_to(tmp_path).parts[1] for p in stored} <= {"out", "meta.json"}
    # uploads up to our 25 MB limit stay in memory instead of a temporary file
    assert MultiPartParser.spool_max_size > portal.MAX_BYTES
