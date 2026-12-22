"""Made-up test files, built on the fly. No real client data is kept in this repository.

messy_file()     a deliberately messy generic client export (title row, split names, odd formats ...)
client_files()   two small, tidy exports of one client (a CSV and an Excel workbook)
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = list(pd.read_csv(ROOT / "config/templates/prospect_import_template.csv", nrows=0).columns)


def messy_file(folder: Path) -> Path:
    rows = [
        ["Client Prospect List - Q4"] + [None] * 17,
        [None] * 18,
        ["First Name", "Surname", "E-mail Address", "Mobile", "DOB", "Date Introduced", "Client Type", "AUM (£)", "Ccy",
         "Source", "Marital", "Nationality", "Country of Residence", "ESG?", "Marketing consent", "Risk score",
         "Account Manager", "Hobbies"],
        ["JOHN", "SMITH", " John.Smith@Gmail.com ", "07700 900123", "15/06/1985", "3/12/2025", "individual", "£1.2m",
         "gbp", "Referral from client", "married", "British", "UK", "Yes", "Y", "6", "Sarah Lee", "Golf"],
        ["mary ann", "o'neill", "mary@oneill.ie", "00353 87 123 4567", "01-02-1970", "2025-11-04", "Person", "750k",
         "EUR", "Event", "Single", "Irish", "Ireland", "no", "N", "4", "Sarah Lee", "Sailing"],
        ["Acme Holdings Ltd", None, "info@acme.co.uk", "+44 20 7946 0000", None, "04/11/2025", "Corporate", "2,500,000",
         "GBP", "Introducer", None, None, "England", None, None, None, "Tom Ward", None],
        ["Dr. Priya", "Patel", "priya.patel@example", "07911 123456", "31/12/1990", "05/11/2025", "Individual", "n/a",
         None, "Website", "Divorced", "Indian", "U.K.", "TRUE", "1", "7", "Tom Ward", "Tennis"],
        [None] * 18,
        ["JOHN", "SMITH", "john.smith@gmail.com", "07700 900123", "15/06/1985", "3/12/2025", "individual", "£1.2m",
         "gbp", "Referral from client", "married", "British", "UK", "Yes", "Y", "6", "Sarah Lee", "Golf"],
        ["Wei", "Chen", "wei.chen@example.sg", "+65 9123 4567", "1982-03-09", "10/11/2025", "Individual", "$3m",
         "USD", "LinkedIn", "Married", "Singaporean", "Singapore", "Yes", "Yes", "9", "Sarah Lee", None],
    ]
    path = folder / "client_messy_prospects.xlsx"
    pd.DataFrame(rows).to_excel(path, header=False, index=False)
    return path


def client_files(folder: Path) -> dict[str, Path]:
    """Two small made-up exports of one client: a people CSV (with a column the template lacks) and a
    companies workbook. Dates are unambiguous. Hana Novakova is in both files with the same email."""
    people = pd.DataFrame([
        ["Hana Novakova", "hana@example.com", "07700 900123", "UK", "1980-03-02", "2026-03-01", "Individual", "Referral from client", "Chess"],
        ["Mohamed Test", "mohamed@example.com", "+971 4 123 4567", "UAE", "1975-07-21", "2026-04-02", "Individual", "Event", None],
        ["Vera Sample", None, None, "Ireland", "1969-11-05", "2026-02-02", "Individual", "Word of mouth", None],
        ["Paul Sample", "paul1@example.com", None, "UK", None, "2026-01-28", "Individual", "Word of mouth", None],
        ["Paul Sample", "paul2@example.com", None, "UK", None, "2026-03-11", "Individual", "Introducer", None],
    ], columns=["Name", "Email", "Mobile", "Country", "DOB", "Date introduced", "Client type", "Source", "Favourite sport"])
    companies = pd.DataFrame([
        ["Acme Family Holdings Ltd", "info@acme.example.com", "2026-08-01", "Entity", "Event"],
        ["Hana Novakova", "hana@example.com", "2026-03-01", "Individual", "Referral from client"],
    ], columns=["Company name", "Email", "Date introduced", "Entity type", "Source"])
    f = {"people": folder / "prospects_people.csv", "companies": folder / "prospects_companies.xlsx"}
    people.to_csv(f["people"], index=False)
    companies.to_excel(f["companies"], index=False)
    return f
