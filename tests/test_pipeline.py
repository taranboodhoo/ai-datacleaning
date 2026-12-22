"""File reading, small helpers and name rules (default profile: client_prospects).

All data here is made up. The expected values are written by hand from the rules, not copied from any client.
"""
import pandas as pd
import pytest

from ingest import clean_files
from ingest.pipeline import parse_date, parse_number
from sample_data import TEMPLATE, client_files, messy_file


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    return client_files(tmp_path_factory.mktemp("client"))


@pytest.fixture(scope="module")
def result(files):
    return clean_files([files["people"], files["companies"]])


def test_template_columns_first_and_complete(result):
    assert list(result.data.columns[: len(TEMPLATE)]) == TEMPLATE
    assert "Favourite sport" in result.data.columns          # a column the template lacks is kept after it


def test_two_files_cleaned_into_one(result):
    assert result.stats["rows_in"] == 7 and result.stats["rows_out"] == 7 and result.stats["files"] == 2
    assert result.can_import
    acme = result.data[result.data["Full name"] == "Acme Family Holdings Ltd"].iloc[0]
    assert (acme["Type"], acme["Leadsource"], acme["Date of introduction"]) == ("Company", "External Event", "2026-08-01")
    hana = result.data[result.data["Full name"] == "Hana Novakova"].iloc[0]
    assert (hana["Phone"], hana["Country"], hana["Leadsource"]) == ("+44 7700 900123", "United Kingdom", "Client Referral")


def test_same_person_in_two_files_is_flagged_not_merged(result):
    hana = [i for i in result.issues if "Possible duplicate" in i.message and i.row in (1, 7)]
    assert len(hana) == 2 and all("strong: same email" in i.message for i in hana)       # same email in both files
    assert len(result.data[result.data["Full name"] == "Hana Novakova"]) == 2        # both rows kept


def test_same_name_different_facts_kept_apart_and_flagged(result):
    paul = result.data[result.data["Full name"] == "Paul Sample"]
    assert sorted(paul["Date of introduction"]) == ["2026-01-28", "2026-03-11"]
    assert any("weak: same name only" in i.message and i.value == "Paul Sample" for i in result.issues)


def test_excel_saved_with_a_csv_name_is_read_by_content(tmp_path, files):
    csv_named = tmp_path / "really_excel.csv"
    csv_named.write_bytes(files["companies"].read_bytes())
    assert csv_named.read_bytes()[:2] == b"PK"                # really an Excel workbook
    assert len(clean_files([csv_named]).data) == len(clean_files([files["companies"]]).data) == 2


def test_dates():
    assert str(parse_date("03/12/2025")) == "2025-12-03"      # when asked day-first (the default order)
    assert str(parse_date("2026-11-27 00:00:00")) == "2026-11-27"
    assert str(parse_date("45991")) == "2025-11-30"           # Excel serial


def test_numbers():
    assert parse_number("£1,250,000") == 1_250_000
    assert parse_number("2.5m") == 2_500_000
    assert parse_number("(500)") == -500
    assert parse_number("abc") is None


def test_name_rules(tmp_path):
    f = tmp_path / "n.csv"
    f.write_text("Name,Type\nDr Hana Hana Novakova,Individual\nMohamed Unknown,Individual\nJOHN SMITH,Individual\n"
                 "Unknown,Individual\n")
    r = clean_files([f])
    assert list(r.data["Full name"].iloc[:3]) == ["Hana Novakova", "Mohamed", "John Smith"]  # title, repeat, case, placeholder
    assert pd.isna(r.data.at[3, "Full name"])                 # a placeholder name is left blank, never invented
    assert any(i.row == 2 and "Only one name" in i.message for i in r.issues)


def test_unrecognised_leadsource_is_an_error(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("Full name,Date of introduction,Type,Leadsource\nA Person,2026-02-01,Individual,Billboard\n")
    r = clean_files([f])
    assert not r.can_import
    assert any("not recognised" in i.message for i in r.issues)


def test_unknown_columns_are_kept_as_extras(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("Client name,Date of introduction,Type,Leadsource,Favourite sport\n"
                 "A Person,2026-02-01,Individual,Intermediary,Golf\n")
    r = clean_files([f])
    assert r.data.at[0, "Full name"] == "A Person"            # alias mapping
    assert r.data.at[0, "Favourite sport"] == "Golf"          # extra info preserved


import pytest


@pytest.mark.parametrize("encode", [
    lambda t: t.encode("utf-16"), lambda t: t.encode("utf-16-le"), lambda t: t.encode("utf-16-be"),
    lambda t: t.replace("\n", "\r").encode(), lambda t: t.replace("\n", "\r\n").encode("cp1252"),
])
def test_text_encodings_and_line_endings(encode):
    from ingest import clean_files
    text = "Name,Email,Source\nAna Ng,a@x.com,Referral\nZoë Brûlé,z@x.com,Referral\n"
    r = clean_files([("f.csv", encode(text))])
    assert list(r.data["Full name"]) == ["Ana Ng", "Zoë Brûlé"]
