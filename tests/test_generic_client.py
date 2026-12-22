"""Generic client spreadsheet (profile: client_prospects). Run with: pytest -q

messy_file() in tests/sample_data.py builds a deliberately messy file: a title row above
the headers, blank rows, First name/Surname split, non-template header names,
ALL-CAPS names, mixed date/amount/phone formats, yes/no flags, a duplicate row
and columns the template does not have.
"""
from pathlib import Path

import pandas as pd
import pytest

from ingest import clean_files
from ingest.pipeline import normalise_phone, proper_case
from sample_data import ROOT, TEMPLATE, client_files, messy_file


@pytest.fixture(scope="module")
def r(tmp_path_factory):
    return clean_files([messy_file(tmp_path_factory.mktemp("messy"))])     # default profile = client_prospects


def row(r, name):
    return r.data[r.data["Full name"] == name].iloc[0]


def test_template_first_then_client_extras(r):
    assert list(r.data.columns[:70]) == TEMPLATE
    assert list(r.data.columns[70:]) == ["Original lead source", "ESG?", "Account Manager", "Hobbies"]
    assert row(r, "John Smith")["Hobbies"] == "Golf"


def test_headers_mapped_and_names_combined(r):
    m = {x["source"]: x["target"] for x in r.mappings["client_messy_prospects.xlsx"]}
    assert m["E-mail Address"] == "Email" and m["DOB"] == "Date of birth" and m["Mobile"] == "Phone"
    assert m["First Name"] == "Full name" and m["Surname"] == "Full name"
    assert "First Name" not in r.data.columns


def test_exact_repeat_is_flagged_not_merged(r):
    assert r.stats["rows_in"] == 6 and r.stats["rows_out"] == 6 and "duplicates_merged" not in r.stats
    assert list(r.data["Full name"]) == ["John Smith", "Mary Ann O'Neill", "Acme Holdings Ltd",
                                         "Priya Patel", "John Smith", "Wei Chen"]
    dup = {i.row: i.message for i in r.issues if "Possible duplicate" in i.message}
    assert set(dup) == {1, 5} and "exact repeat" in dup[1] and "client_messy_prospects.xlsx row" in dup[1]


def test_values_cleaned(r):
    j = row(r, "John Smith")
    # Date introduced: 3/12/2025 could be 3 Dec or 12 Mar and no date in that column shows the order, so the
    # default (day first) is used and a warning asks to check. Date of birth: 15/06/1985 and 31/12/1990 show day-first.
    assert (j["Email"], j["Phone"], j["Date of birth"], j["Date of introduction"]) == \
           ("john.smith@gmail.com", "+44 7700 900123", "1985-06-15", "2025-12-03")
    assert (j["Type"], j["Est. AUM"], j["Currency"], j["Leadsource"]) == ("Individual", "1200000", "GBP", "Client Referral")
    assert (j["Marital status"], j["Country"], j["Marketing opt-in"]) == ("Married/Civil Partnership", "United Kingdom", "true")
    assert j["Original lead source"] == "Referral from client"
    m = row(r, "Mary Ann O'Neill")
    assert (m["Phone"], m["Date of birth"], m["Est. AUM"], m["Marketing opt-in"]) == ("+353 87 123 4567", "1970-02-01", "750000", "false")
    w = row(r, "Wei Chen")
    assert (w["Est. AUM"], w["Currency"]) == ("3000000", "USD")
    assert row(r, "Acme Holdings Ltd")["Type"] == "Company"
    assert pd.isna(row(r, "Priya Patel")["Est. AUM"])            # "n/a" -> blank, not an error


def test_only_real_problems_block_import(r):
    errs = {(i.row, i.column) for i in r.issues if i.severity == "error"}
    assert errs == {(4, "Email"), (4, "Leadsource"), (6, "Leadsource")}   # bad email; Website/LinkedIn
    warned = {i.row for i in r.issues if i.message.startswith("Ambiguous date read as")}
    assert warned == {1, 3, 4, 5, 6}                                       # converted, with a warning; row 2 is ISO


def test_type_inferred_when_missing(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("Name,Email\nBlue Sky Holdings Ltd,a@b.com\nJane Doe,j@d.com\n")
    r = clean_files([f])
    assert list(r.data["Type"]) == ["Company", "Individual"]


def test_rows_without_key_are_never_merged(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("Notes\nfirst\nsecond\nthird\n")
    assert len(clean_files([f]).data) == 3


def test_helpers():
    assert proper_case("MARY-JANE O'NEILL") == "Mary-Jane O'Neill"
    assert proper_case("McDonald") == "McDonald"                  # mixed case left alone
    assert normalise_phone("+44 (0)20 7946 0958") == ("+44 20 7946 0958", "prefix")
    assert normalise_phone("123", "GB")[0] is None


def test_missing_required_left_blank_with_message_and_not_blocking(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("Name,Email,Client type,Date introduced\n"
                 "Unknown,a@b.com,Individual,2026-02-01\n"     # name is a placeholder
                 ",c@d.com,,2026-02-02\n")                       # name and type blank
    r = clean_files([f])
    assert r.data["Full name"].isna().all()                     # left blank, no made-up name
    assert pd.isna(r.data.at[1, "Type"])
    msgs = [(i.row, i.column, i.severity, i.message) for i in r.issues if "Required data missing" in i.message]
    assert (1, "Full name", "warning", "Required data missing: Full name (left blank)") in msgs
    assert (2, "Type", "warning", "Required data missing: Type (left blank)") in msgs
    assert r.can_import


def test_summary_without_ai_groups_issues_and_hides_personal_values(r, monkeypatch):
    from ingest.summary import summarise
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    issues = r.issues_df().astype(object).where(r.issues_df().notna(), None).to_dict("records")
    text, source = summarise(issues, r.stats)
    assert source == "rules"
    assert "3 error(s) block the import" in text               # bad email, 2 lead sources
    assert "Website" in text and "LinkedIn" in text              # lead-source values are fine to show
    assert "priya.patel@example" not in text                    # email values are never shown


def test_summary_sends_no_personal_values_to_ai(r, monkeypatch):
    from ingest import llm, summary
    sent = {}
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "complete", lambda p: sent.setdefault("p", p) and "All good.\n- one thing")
    issues = r.issues_df().astype(object).where(r.issues_df().notna(), None).to_dict("records")
    text, source = summary.summarise(issues, r.stats)
    assert source == "ai" and text.startswith("All good.")
    for pii in ["priya.patel@example", "John Smith", "07700", "Priya"]:
        assert pii not in sent["p"]


# ---------------------------------------------------------------- Notes field + duplicates
def test_notes_split_into_columns(tmp_path):
    f = tmp_path / "n.csv"
    f.write_text('Name,Type,Notes\n'
                 'A Person,Individual,"Occupation: Surgeon | Hobby: Polo | Region: North"\n')
    d = clean_files([f]).data.iloc[0]
    assert (d["Profession"], d["Hobby"], d["Region"]) == ("Surgeon", "Polo", "North")
    assert pd.isna(d["Notes"])                                     # nothing left over


def test_duplicates_across_files_are_flagged_with_file_and_row(tmp_path):
    f = client_files(tmp_path)
    r = clean_files([f["people"], f["companies"]])
    assert r.stats["rows_in"] == 7 and r.stats["rows_out"] == 7 and "duplicates_merged" not in r.stats
    hana = [i for i in r.issues if "Possible duplicate" in i.message and i.row in (1, 7)]
    assert len(hana) == 2
    assert any("prospects_companies.xlsx row 3" in i.message for i in hana)     # the other file's row is named
    assert not any("Same name appears" in i.message for i in r.issues)           # reported once, not twice


def test_free_text_notes_left_alone_and_labels_reach_template_columns(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text('Name,Type,Notes\n'
                 'A Person,Individual,Called on Monday: no answer\n'
                 'B Person,Individual,"Occupation: Surgeon; Hobby: Polo"\n')
    r = clean_files([f])
    a, b = r.data.iloc[0], r.data.iloc[1]
    assert a["Notes"] == "Called on Monday: no answer"             # one label only: not split
    assert b["Profession"] == "Surgeon"                            # alias Occupation -> Profession
    assert b["Hobby"] == "Polo"
    assert {m["source"]: m["target"] for m in r.mappings["Notes field"]}["Occupation"] == "Profession"


# ---------------------------------------------------------------- AI requests
def _fake_anthropic(monkeypatch, sent, reply):
    """Stand-in for the anthropic SDK that records which endpoint and arguments were used."""
    import sys, types

    def make(path):
        def create(**kw):
            sent.clear(); sent.update(kw, _endpoint=path)
            block = types.SimpleNamespace(type="text", text=reply)
            return types.SimpleNamespace(stop_reason="end_turn", content=[block])
        return types.SimpleNamespace(create=create)

    fake = types.SimpleNamespace(
        Anthropic=lambda: types.SimpleNamespace(messages=make("messages"),
                                                beta=types.SimpleNamespace(messages=make("beta.messages"))),
        AuthenticationError=type("A", (Exception,), {}), RateLimitError=type("R", (Exception,), {}),
        APIStatusError=type("S", (Exception,), {}), APIConnectionError=type("C", (Exception,), {}))
    monkeypatch.setitem(sys.modules, "anthropic", fake)


def test_matching_uses_haiku_low_effort_without_fallbacks(monkeypatch):
    from ingest import llm
    for v in ("WEALTHAI_LLM_MODEL", "WEALTHAI_LLM_MODEL_MATCH", "WEALTHAI_LLM_MODEL_SUMMARY"):
        monkeypatch.delenv(v, raising=False)
    sent = {}
    _fake_anthropic(monkeypatch, sent, '{"mappings": [{"source": "Wealth band", "target": "Est. AUM", '
                                       '"confidence": 0.93, "reason": "assets"}]}')
    out = llm.suggest_column_mapping(["Wealth band"], ["Est. AUM", "Cash"], {"Wealth band": ["£1m-£5m"]})
    assert out["Wealth band"]["target"] == "Est. AUM"
    assert sent["_endpoint"] == "messages"                         # plain endpoint, no beta
    assert sent["model"] == "claude-haiku-5-5" and sent["output_config"]["effort"] == "low"
    assert "fallbacks" not in sent and "betas" not in sent and "temperature" not in sent
    fmt = sent["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["properties"]["mappings"]["items"]["properties"]["target"]["enum"] == ["Est. AUM", "Cash", "NONE"]


def test_summary_uses_sonnet_medium_effort_with_fallbacks(monkeypatch):
    from ingest import llm
    for v in ("WEALTHAI_LLM_MODEL", "WEALTHAI_LLM_MODEL_MATCH", "WEALTHAI_LLM_MODEL_SUMMARY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("WEALTHAI_LLM", "on")
    sent = {}
    _fake_anthropic(monkeypatch, sent, "All good.")
    assert llm.complete("hello") == "All good."
    assert sent["_endpoint"] == "beta.messages"
    assert sent["model"] == "claude-sonnet-5-5" and sent["output_config"] == {"effort": "medium"}
    assert sent["fallbacks"] == "default" and sent["betas"] == ["server-side-fallback-2026-07-01"]


def test_model_overrides_and_fallback_support(monkeypatch):
    from ingest import llm
    monkeypatch.delenv("WEALTHAI_LLM_MODEL", raising=False)
    monkeypatch.delenv("WEALTHAI_LLM_MODEL_MATCH", raising=False)
    monkeypatch.delenv("WEALTHAI_LLM_MODEL_SUMMARY", raising=False)
    assert (llm.model_for("match"), llm.model_for("summary")) == ("claude-haiku-5-5", "claude-sonnet-5-5")
    monkeypatch.setenv("WEALTHAI_LLM_MODEL", "claude-opus-5-5")             # one model for both jobs
    assert llm.model_for("match") == llm.model_for("summary") == "claude-opus-5-5"
    monkeypatch.setenv("WEALTHAI_LLM_MODEL_MATCH", "claude-haiku-5-5")      # job-specific wins
    assert llm.model_for("match") == "claude-haiku-5-5" and llm.model_for("summary") == "claude-opus-5-5"
    assert llm.supports_fallbacks("claude-opus-5-5") and llm.supports_fallbacks("claude-sonnet-5-5")
    assert not llm.supports_fallbacks("claude-haiku-5-5") and not llm.supports_fallbacks("claude-haiku-4-5")


def test_ai_off_switch(monkeypatch):
    from ingest import llm
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("WEALTHAI_LLM", "off")
    assert not llm.enabled()
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("WEALTHAI_LLM", "on")                       # e.g. after `ant auth login`
    assert llm.enabled()


def test_azure_openai_request_shape(monkeypatch):
    """Provider 'azure' sends one strict-JSON request to the deployment, with masked samples only."""
    import sys, types
    from ingest import llm
    seen = {}

    class Err(Exception):
        pass

    class Fake:
        def __init__(self, **kw):
            seen["client"] = kw
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

        def create(self, **kw):
            seen["req"] = kw
            msg = types.SimpleNamespace(content='{"mappings":[{"source":"Fee %","target":"Fees","confidence":0.95,"reason":"r"}]}',
                                        refusal=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason="stop")])

    fake = types.SimpleNamespace(AzureOpenAI=Fake, AuthenticationError=Err, RateLimitError=Err,
                                 APIStatusError=Err, APIConnectionError=Err)
    monkeypatch.setitem(sys.modules, "openai", fake)
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "WEALTHAI_LLM", "WEALTHAI_LLM_MODEL",
              "WEALTHAI_LLM_MODEL_MATCH", "WEALTHAI_LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "k")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "my-deployment")
    assert llm.provider() == "azure" and llm.enabled() and llm.model_for("match") == "my-deployment"
    out = llm.suggest_column_mapping(["Fee %"], ["Fees", "Cash"], {"Fee %": ["jane@x.com", "0.75"]})
    assert out["Fee %"]["target"] == "Fees"
    req = seen["req"]
    assert req["model"] == "my-deployment" and req["reasoning_effort"] == "low"
    assert "temperature" not in req and req["response_format"]["json_schema"]["strict"] is True
    assert "jane@x.com" not in req["messages"][0]["content"] and "<email>" in req["messages"][0]["content"]
    assert seen["client"]["azure_endpoint"] == "https://example.openai.azure.com/"
    monkeypatch.setenv("WEALTHAI_LLM", "off")
    assert not llm.enabled()


def test_platform_formats_from_data_model(tmp_path):
    """Values are written the way the platform database stores them, and limits are checked."""
    import pandas as pd
    from ingest import clean_files
    rows = [
        {"Name": "Ann Lee", "Domicile": "United Kingdom", "Tax country": "Scotland", "Tax band": "Higher rate",
         "Service types": "discretionary; Execution only", "Languages": "English;French",
         "Client classification": "elective professional", "Liquidity floor": "1 year",
         "Equities": "60%", "Fixed income": "30", "Alternatives": "5", "Cash allocation": "5", "Dependents": "2"},
        {"Name": "Bo Chan", "Domicile": "Atlantis", "Tax band": "Mega rate", "Liquidity floor": "8%",
         "Dependents": "2.5", "Equities": "70", "Fixed income": "20", "Est. AUM": "1e15",
         "Reporting cadence": "x" * 30},
    ]
    f = tmp_path / "f.xlsx"
    pd.DataFrame(rows).to_excel(f, index=False)
    res = clean_files([str(f)])
    a = res.data.iloc[0]
    assert a["Domicile"] == "GB" and a["Tax country"] == "scotland" and a["Tax band"] == "higher_rate"
    assert a["Service types"] == "Discretionary,Execution-only" and a["Languages"] == "English, French"
    assert a["Client classification"] == "Professional" and a["Liquidity floor"] == "12"
    msgs = {(i.row, i.column): i.message for i in res.issues if i.row == 2}
    assert "not recognised" in msgs[(2, "Domicile")]
    assert "Not a known platform value" in msgs[(2, "Tax band")]
    assert "months, not a percent" in msgs[(2, "Liquidity floor")]
    assert "whole number" in msgs[(2, "Dependents")]
    assert "too large" in msgs[(2, "Est. AUM")]
    assert any(i.column == "Reporting cadence" and "Too long" in i.message for i in res.issues)
    assert sum(1 for i in res.issues if i.row == 2 and i.column == "Domicile") == 1
    assert any(i.row == 2 and "adds up to 90%" in i.message for i in res.issues)
    assert not any(i.row == 1 and i.severity == "error" for i in res.issues)


def test_ai_mapping_gets_column_meanings(monkeypatch):
    from ingest import llm, mapping
    from ingest.pipeline import load_profile
    seen = {}
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "suggest_column_mapping",
                        lambda h, t, s, meanings=None: seen.update(meanings=meanings) or {})
    mapping.map_columns(["Months of cash buffer"], load_profile("client_prospects")["_template_columns"],
                        load_profile("client_prospects"), {})
    assert "MONTHS" in seen["meanings"]["Liquidity floor"]


def test_template_example_row_passes_unchanged():
    """The sample template's own example row is already import-ready: no changes, no issues."""
    import pandas as pd
    from ingest import clean_files
    tmpl = "config/templates/prospect_import_template.csv"
    res = clean_files([tmpl])
    want = pd.read_csv(tmpl, dtype=str, keep_default_na=False)
    got = res.data.fillna("")
    assert list(got.columns) == list(want.columns)
    want.at[0, "Phone"] = want.at[0, "Phone"].lstrip("'")      # the template writes '+44; phones are written without the '
    assert {c: got.at[0, c] for c in want.columns} == {c: want.at[0, c] for c in want.columns}
    assert res.issues == []


def _clean_rows(tmp_path, rows, name="f.xlsx"):
    import pandas as pd
    from ingest import clean_files
    f = tmp_path / name
    pd.DataFrame(rows).to_excel(f, index=False)
    return clean_files([str(f)])


def test_italian_file(tmp_path):
    res = _clean_rows(tmp_path, [
        {"Nome ": "Manuela ", "Cognome": "Rossi", "INDIRIZZO MAIL": "M.Rossi@Example.it", "Cellulare": "+39 333 1234567",
         "Data di nascita": "15 ottobre 1970", "Paese": "Italia", "Stato civile": "Coniugata",
         "Patrimonio": "1.250.000,00 €", "Valuta": "eur", "Fonte": "Passaparola",
         "GDPR": "NON FORNITO IL CONSENSO PER MARKETING DIRETTO E DI TERZI"},
        {"Nome ": "Luca", "Cognome": "Bianchi", "INDIRIZZO MAIL": "luca@example.it", "GDPR": "Sì",
         "Patrimonio": "2 milioni", "Fonte": "Convegno"}])
    a, b = res.data.iloc[0], res.data.iloc[1]
    assert a["Full name"] == "Manuela Rossi" and a["Email"] == "m.rossi@example.it"
    assert a["Date of birth"] == "1970-10-15" and a["Country"] == "Italy"
    assert a["Marital status"] == "Married/Civil Partnership" and a["Est. AUM"] == "1250000"
    assert a["Currency"] == "EUR" and a["Leadsource"] == "Word of mouth" and a["Marketing opt-in"] == "false"
    assert b["Marketing opt-in"] == "true" and b["Est. AUM"] == "2000000" and b["Leadsource"] == "External Event"
    assert not [i for i in res.issues if i.severity == "error"]


def test_french_file(tmp_path):
    res = _clean_rows(tmp_path, [
        {"Civilité": "M.", "Prénom": "Jean", "Nom": "Dupont", "Courriel": "jean.dupont@example.fr",
         "Téléphone": "+33 6 12 34 56 78", "Date de naissance": "3 mars 1965", "Pays": "Suisse",
         "Situation familiale": "Marié", "Patrimoine": "3,5 millions", "Devise": "CHF",
         "Source": "Bouche-à-oreille", "Consentement": "Oui", "Profession": "Notaire"}])
    a = res.data.iloc[0]
    assert a["Full name"] == "Jean Dupont" and a["Email"] == "jean.dupont@example.fr"
    assert a["Date of birth"] == "1965-03-03" and a["Country"] == "Switzerland"
    assert a["Marital status"] == "Married/Civil Partnership" and a["Est. AUM"] == "3500000"
    assert a["Currency"] == "CHF" and a["Leadsource"] == "Word of mouth" and a["Marketing opt-in"] == "true"
    assert a["Profession"] == "Notaire"
    assert not [i for i in res.issues if i.severity == "error"]


def test_dutch_file(tmp_path):
    res = _clean_rows(tmp_path, [
        {"Voornaam": "Jan", "Tussenvoegsel": "van der", "Achternaam": "Berg", "E-mailadres": "jan@example.nl",
         "Telefoonnummer": "+31 6 12345678", "Geboortedatum": "1 mei 1980", "Land": "Nederland",
         "Burgerlijke staat": "Gehuwd", "Vermogen": "€ 750.000,00", "Bron": "Evenement",
         "Toestemming": "Nee", "Beroep": "Ondernemer", "Opmerkingen": "Interesse in duurzaam beleggen"}])
    a = res.data.iloc[0]
    assert a["Full name"] == "Jan van der Berg" and a["Email"] == "jan@example.nl"
    assert a["Date of birth"] == "1980-05-01" and a["Country"] == "Netherlands"
    assert a["Marital status"] == "Married/Civil Partnership" and a["Est. AUM"] == "750000"
    assert a["Leadsource"] == "External Event" and a["Marketing opt-in"] == "false"
    assert a["Profession"] == "Ondernemer" and a["Notes"] == "Interesse in duurzaam beleggen"
    assert not [i for i in res.issues if i.severity == "error"]


def test_italian_event_attendee_lists(tmp_path):
    """Attendee lists shaped like the Como event exports: Nome / Cognome / Family Office / mail / GDPR."""
    import pandas as pd
    from ingest import clean_files
    consent = "NON FORNITO IL CONSENSO PER MARKETING DIRETTO E DI TERZI"
    a = tmp_path / "lista_2022.xlsx"
    b = tmp_path / "lista_2024.xlsx"
    pd.DataFrame({"Nome ": ["Anna", "Luca", "Marta"], "Cognome": ["Verdi", "Neri", "Gialli"],
                  "Family Office": ["Alfa SIM", "Beta Holding", "Gamma"], "Email": ["anna@alfa.it", "luca@beta.it", None],
                  "GDPR": [consent, None, consent]}).to_excel(a, index=False)
    pd.DataFrame({"Nome ": ["Anna", "Piero"], "Cognome": ["Verdi", "Blu"], "Family Office": ["Alfa SIM", "Delta"],
                  "INDIRIZZO MAIL": ["anna@alfa.it", "piero@delta.it"], "GDPR": [None, None]}).to_excel(b, index=False)
    res = clean_files([a, b])
    assert res.stats["rows_in"] == 5 and res.stats["rows_out"] == 5          # Anna attended both years: kept
    assert list(res.data["Full name"]) == ["Anna Verdi", "Luca Neri", "Marta Gialli", "Anna Verdi", "Piero Blu"]
    anna = [i for i in res.issues if "Possible duplicate" in i.message and i.row in (1, 4)]
    assert len(anna) == 2 and all("strong: same email" in i.message for i in anna)
    assert "lista_2024.xlsx row 2" in anna[0].message                         # cross-file reference
    assert res.data["Marketing opt-in"].tolist()[:1] == ["false"] and res.data["Marketing opt-in"].isna().sum() == 3
    assert (res.data["Type"] == "Individual").all() and "Family Office" in res.data.columns
    methods = {m["source"]: m["method"] for ms in res.mappings.values() for m in ms}
    assert methods["INDIRIZZO MAIL"] == "alias" and methods["Nome"] == "combined" and methods["GDPR"] == "alias"
    assert res.can_import


def test_english_consent_phrases_still_right(tmp_path):
    res = _clean_rows(tmp_path, [
        {"Name": "A One", "Marketing opt-in": "Client opted out of marketing"},
        {"Name": "B Two", "Marketing opt-in": "Consent given by email"},
        {"Name": "C Three", "Marketing opt-in": "yes"}])
    assert list(res.data["Marketing opt-in"]) == ["false", "true", "true"]


def test_middle_initial_is_not_a_title(tmp_path):
    res = _clean_rows(tmp_path, [{"Name": "John M Smith"}, {"Name": "M. Jean Dupont"}, {"Name": "Dott.ssa Anna Neri"}])
    assert list(res.data["Full name"]) == ["John M Smith", "Jean Dupont", "Anna Neri"]


def test_ai_never_sees_one_off_values():
    from ingest.pipeline import safe_samples
    vals = ["Manuela", "Luisa", "Paolo", "NON FORNITO IL CONSENSO", "NON FORNITO IL CONSENSO",
            "NON FORNITO IL CONSENSO", None]
    out = safe_samples(vals)
    assert out[0] == "NON FORNITO IL CONSENSO"
    assert "Manuela" not in out and "Aaaaaaa" in out and "Aaaaa" in out


def test_ai_request_has_no_names(tmp_path, monkeypatch):
    """End to end: an unknown column of names reaches the AI only as shapes."""
    from ingest import llm
    seen = {}
    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "suggest_column_mapping",
                        lambda h, t, s, meanings=None: seen.update(s) or {})
    monkeypatch.setattr(llm, "classify_leadsources", lambda *a, **k: {})
    _clean_rows(tmp_path, [{"Name": "X", "Referente interno": n} for n in ["Giulia Verdi", "Marco Neri", "Sara Blu"]])
    sent = str(seen)
    assert "Giulia" not in sent and "Marco" not in sent and "Aaaaaa Aaaaa" in sent


def test_ragged_csv_does_not_stop_the_upload(tmp_path):
    """Title rows, a short footer line and a row with an extra cell all read without an error."""
    from ingest import clean_files
    text = ("Client export - CONFIDENTIAL,,,\n"
            "Exported 14/12/2026,,,\n,,,\n"
            "Name,Email,Phone,Notes\n"
            "Ann Lee,ann@example.com,+44 7700 900123,likes tea\n"
            "Bo Chan,bo@example.com,,,Call after May\n"           # 5 cells, header has 4
            "End of export\n")                                     # short footer line
    f = tmp_path / "ragged.csv"
    f.write_text(text)
    res = clean_files([str(f)])
    names = list(res.data["Full name"].dropna())
    assert "Ann Lee" in names and "Bo Chan" in names
    bo = res.data[res.data["Full name"] == "Bo Chan"].iloc[0]
    assert "Call after May" in bo["Notes"]
    assert any("more cells than the header" in i.message for i in res.issues)


def test_unreadable_upload_gives_a_message_not_a_server_error(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as portal
    monkeypatch.setattr(portal, "JOBS", tmp_path)
    monkeypatch.setattr(portal, "clean_files", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
    c = TestClient(portal.app)
    r = c.post("/upload", data={"client": "X", "profile": "client_prospects"},
               files=[("files", ("a.csv", b"a,b\n1,2\n"))], follow_redirects=False)
    assert r.status_code == 303                   # cleaning runs in the background
    page = c.get(r.headers["location"])
    assert page.status_code == 200 and "Could not read these files" in page.text
    job = tmp_path / r.headers["location"].rstrip("/").split("/")[-1]
    assert [p.name for p in job.iterdir()] == ["meta.json"]   # no results, no copy of the upload


# ================================================================ phones, dates, numbers, duplicates, tiers
def _csv(tmp_path, header, rows, name="x.csv"):
    import csv
    f = tmp_path / name
    with open(f, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return f


def _issues(res, row, col):
    return [i for i in res.issues if i.row == row and i.column == col]


def _rule(res, row, col):
    return next((c.rule for c in res.changes if c.row == row and c.column == col), None)


# ---------------------------------------------------------------- phones
PHONES = [  # (phone, country, expected cell, country source)
    ("07700 900123", "UK", "+44 7700 900123", "Country column"),          # GB
    ("02 1234 5678", "Italia", "+39 02 1234 5678", "Country column"),     # Italy keeps the 0
    ("030 1234567", "Germany", "+49 30 1234567", "Country column"),       # DE
    ("020 123 4567", "Netherlands", "+31 20 123 4567", "Country column"),  # NL
    ("01 23 45 67 89", "France", "+33 1 23 45 67 89", "Country column"),  # FR
    ("+44 (0)20 7946 0958", "", "+44 20 7946 0958", "prefix"),            # (0) after +44 dropped
    ("0044 20 7946 0958", "", "+44 20 7946 0958", "prefix"),              # 00 -> +
    ("020 7946 0958 ext 12", "UK", "+44 20 7946 0958 ext 12", "Country column"),
]


def test_phones_written_internationally_from_prefix_or_country(tmp_path):
    rows = [[f"Person{n} Test", p, c] for n, (p, c, _, _) in enumerate(PHONES)]
    res = clean_files([_csv(tmp_path, ["Name", "Phone", "Country"], rows)])
    for n, (_, _, want, source) in enumerate(PHONES):
        assert res.data.at[n, "Phone"] == want, PHONES[n]
        assert _rule(res, n + 1, "Phone") == f"phone to international format (country from {source})"


def test_phones_that_cannot_be_placed_are_left_and_flagged(tmp_path):
    rows = [["Two Numbers", "07700 900123 / 07700 900456", "UK"],      # never joined into one
            ["No Country", "07700 900123", ""],                        # no +prefix, no Country
            ["Too Short", "0123", "UK"]]
    res = clean_files([_csv(tmp_path, ["Name", "Phone", "Country"], rows)])
    assert list(res.data["Phone"]) == ["07700 900123 / 07700 900456", "07700 900123", "0123"]   # unchanged
    assert "more than one number" in _issues(res, 1, "Phone")[0].message
    assert "no country code" in _issues(res, 2, "Phone")[0].message
    assert "wrong number of digits" in _issues(res, 3, "Phone")[0].message
    assert not [c for c in res.changes if c.column == "Phone"]                # flagged cells are not changes


# ---------------------------------------------------------------- dates
def test_ambiguous_dates_take_the_order_the_column_shows(tmp_path):
    rows = [["A One", "13/01/2025"], ["B Two", "14/02/2025"], ["C Three", "25/03/2025"], ["D Four", "04/05/2025"]]
    res = clean_files([_csv(tmp_path, ["Name", "Date introduced"], rows)])
    assert res.data.at[3, "Date of introduction"] == "2025-05-04"
    assert "order inferred from 3 dates" in _rule(res, 4, "Date of introduction")


def test_ambiguous_dates_without_evidence_use_day_first_and_warn(tmp_path):
    res = clean_files([_csv(tmp_path, ["Name", "Date introduced"], [["A One", "04/05/2025"], ["B Two", "06/07/2025"]])])
    assert list(res.data["Date of introduction"]) == ["2025-05-04", "2025-07-06"]       # always YYYY-MM-DD
    msg = _issues(res, 1, "Date of introduction")[0]
    assert msg.severity == "warning" and "04 May 2025, day first" in msg.message
    assert "could also be 05 April 2025" in msg.message and "no date" in msg.message
    assert res.can_import


def test_ambiguous_dates_follow_profile_default_order(tmp_path):
    from ingest.pipeline import Cleaner, load_profile
    p = load_profile("client_prospects")
    p["date_default_order"] = "mdy"
    res = Cleaner(p).run([_csv(tmp_path, ["Name", "Date introduced"], [["A One", "04/05/2025"]])])
    assert res.data.at[0, "Date of introduction"] == "2025-04-05"


@pytest.mark.parametrize("value, want", [
    ("2025/12/03", "2025-12-03"), ("20251203", "2025-12-03"), ("Tuesday, 3 December 2025", "2025-12-03"),
    ("03/12/2025 14:30", "2025-12-03"), ("2025-12-03T09:00:00Z", "2025-12-03"), ("Dec 3, 2025 10:15 am", "2025-12-03"),
    ("3rd December 2025", "2025-12-03"), ("3-Dec-25", "2025-12-03"),
])
def test_other_date_formats_become_iso(tmp_path, value, want):
    res = clean_files([_csv(tmp_path, ["Name", "Date introduced"], [["A One", "25/12/2025"], ["B Two", value]])])
    assert res.data.at[1, "Date of introduction"] == want


def test_ambiguous_dates_with_mixed_evidence_follow_the_majority(tmp_path):
    rows = [["A One", "13/01/2025"], ["B Two", "14/02/2025"], ["C Three", "25/03/2025"],
            ["D Four", "12/31/2025"], ["E Five", "04/05/2025"]]
    res = clean_files([_csv(tmp_path, ["Name", "Date introduced"], rows)])
    assert res.data.at[3, "Date of introduction"] == "2025-12-31"     # 12/31: only month-first is possible
    assert res.data.at[4, "Date of introduction"] == "2025-05-04"     # 3 day-first vs 1 month-first: majority
    assert "most dates in this column put the day first" in _issues(res, 5, "Date of introduction")[0].message


def test_impossible_partial_and_two_digit_year_dates(tmp_path):
    rows = [["A One", "31/02/1990", "2025-01-01"],     # no 31 February
            ["B Two", "05/05/72", "2025-01-01"],       # 1972 (2072 is in the future)
            ["C Three", "05/05/05", "05/05/20"],       # DOB: 2005 (1905 would be 120 years old); intro: 2020 (or 1920)
            ["D Four", "1985", "45991"]]               # year only; Excel serial number
    res = clean_files([_csv(tmp_path, ["Name", "DOB", "Date introduced"], rows)])
    d = res.data
    assert d.at[0, "Date of birth"] == "31/02/1990" and "no such day" in _issues(res, 1, "Date of birth")[0].message
    assert d.at[1, "Date of birth"] == "1972-05-05" and "read as 1972" in _rule(res, 2, "Date of birth")
    assert d.at[2, "Date of birth"] == "2005-05-05"
    assert d.at[2, "Date of introduction"] == "2020-05-05"
    msg = _issues(res, 3, "Date of introduction")[0]
    assert msg.severity == "warning" and "could also be 1920" in msg.message
    assert d.at[3, "Date of birth"] == "1985" and "year only" in _issues(res, 4, "Date of birth")[0].message
    assert d.at[3, "Date of introduction"] == "2025-11-30"


# ---------------------------------------------------------------- numbers
@pytest.mark.parametrize("value, want", [
    ("1.250,50", "1250.5"),       # both separators
    ("1,250,000", "1250000"),     # same separator twice
    ("1.250.000", "1250000"),
    ("12,25", "12.25"),           # decimal part not 3 digits
    ("1.5m", "1500000"),
    ("0.250", "0.25"),            # leading 0
])
def test_unambiguous_numbers_are_fixed(tmp_path, value, want):
    res = clean_files([_csv(tmp_path, ["Name", "AUM"], [["A One", value]])])
    assert res.data.at[0, "Est. AUM"] == want


def test_one_separator_and_three_digits_needs_column_evidence(tmp_path):
    alone = clean_files([_csv(tmp_path, ["Name", "AUM"], [["A One", "1,250"]], "a.csv")])
    assert alone.data.at[0, "Est. AUM"] == "1,250" and "ambiguous" in _issues(alone, 1, "Est. AUM")[0].message
    euro = clean_files([_csv(tmp_path, ["Name", "AUM"], [["A One", "1.250,50"], ["B Two", "1.250"]], "b.csv")])
    assert euro.data.at[1, "Est. AUM"] == "1250"                         # the column writes 1.250,50
    uk = clean_files([_csv(tmp_path, ["Name", "AUM"], [["A One", "1,250.50"], ["B Two", "1.250"]], "c.csv")])
    assert uk.data.at[1, "Est. AUM"] == "1.25"                           # the column writes 1,250.50
    both = clean_files([_csv(tmp_path, ["Name", "AUM"], [["A", "1,250.50"], ["B", "1.250,50"], ["C", "1,250"]], "d.csv")])
    assert both.data.at[2, "Est. AUM"] == "1,250" and "both styles" in _issues(both, 3, "Est. AUM")[0].message


def test_currency_symbol_that_conflicts_with_the_currency_column(tmp_path):
    res = clean_files([_csv(tmp_path, ["Name", "AUM", "Ccy"], [["A One", "$3m", "GBP"]])])
    assert res.data.at[0, "Currency"] == "GBP" and res.data.at[0, "Est. AUM"] == "3000000"
    assert "does not match Currency (GBP)" in _issues(res, 1, "Est. AUM")[0].message


def test_allocation_fractions(tmp_path):
    rows = [["A One", "0.6", "0.3", "0.1"], ["B Two", "0.5", "0.3", ""]]
    res = clean_files([_csv(tmp_path, ["Name", "Equities", "Fixed income", "Alternatives"], rows)])
    assert list(res.data.loc[0, ["Equities", "Fixed income", "Alternatives"]]) == ["60", "30", "10"]
    assert _rule(res, 1, "Equities") == "allocation fractions to percent"
    assert list(res.data.loc[1, ["Equities", "Fixed income"]]) == ["0.5", "0.3"]   # unclear: not changed
    assert any("fractions" in i.message for i in _issues(res, 2, "Equities"))


# ---------------------------------------------------------------- duplicates (flag mode: never merged)
def test_duplicates_are_grouped_and_flagged_never_merged(tmp_path):
    a = _csv(tmp_path, ["Name", "Email", "DOB"], [
        ["John Smith", "john1@example.com", ""],
        ["John Smith", "john2@example.com", ""],           # weak: same name only
        ["Ann Lee", "lees@example.com", ""],
        ["Bob Lee", "lees@example.com", ""],                # shared email, different names
        ["Cara Diaz", "", "1980-04-05"]], "a.csv")
    b = _csv(tmp_path, ["Name", "Email", "DOB"], [["Cara Diaz", "", "1980-04-05"],      # cross-file exact copy
                                                  ["Dan Roe", "", "1970-01-01"]], "b.csv")
    res = clean_files([a, b])
    assert len(res.data) == 7 and "duplicates_merged" not in res.stats and res.stats["possible_duplicates"] == 6
    dup = {i.row: i for i in res.issues if "Possible duplicate" in i.message}
    assert set(dup) == {1, 2, 3, 4, 5, 6}
    assert "weak: same name only" in dup[1].message and "a.csv row 3" in dup[1].message
    assert "shared email, different names (possible household)" in dup[3].message and dup[3].column == "Email"
    assert "exact repeat" in dup[5].message and "b.csv row 2" in dup[5].message
    assert list(res.data["Email"])[:2] == ["john1@example.com", "john2@example.com"]   # no gaps filled
    assert list(res.data.columns[:70]) == TEMPLATE and not any("uplicate" in c for c in res.data.columns)


def test_same_name_and_birth_date_is_a_medium_match(tmp_path):
    res = clean_files([_csv(tmp_path, ["Name", "DOB", "Phone", "Country"],
                            [["Eve Park", "1990-01-01", "07700 900111", "UK"],
                             ["Eve Park", "1990-01-01", "07700 900222", "UK"]])])
    assert all("medium: same name and date of birth" in i.message
               for i in res.issues if "Possible duplicate" in i.message)


# ---------------------------------------------------------------- tiers + idempotency
def test_every_change_has_a_tier_and_flagged_cells_are_not_changes(r, tmp_path):
    import json
    from ingest import write_outputs
    from ingest.tiers import RULE_TIERS, tier_for
    assert {c.tier for c in r.changes} <= {"auto", "blank"}
    assert RULE_TIERS["placeholder text means blank"] == "blank" and RULE_TIERS["zero means unknown"] == "blank"
    assert tier_for("standardised Type") == "auto"
    blank = clean_files([_csv(tmp_path, ["Name", "AUM", "Profession"], [["A One", "0", "TBC"]])])
    assert {(c.column, c.tier) for c in blank.changes} >= {("Est. AUM", "blank"), ("Profession", "blank")}
    bad = clean_files([_csv(tmp_path, ["Name", "Phone", "DOB"], [["A One", "0123", "1985"]])])   # can't place; year only
    flagged = {(i.row, i.column) for i in bad.issues}
    assert {(1, "Phone"), (1, "Date of birth")} <= flagged
    assert not flagged & {(c.row, c.column) for c in bad.changes}
    paths = write_outputs(r, tmp_path / "out")
    assert "tier" in pd.read_excel(paths["review_xlsx"], sheet_name="Changes").columns
    assert {c["tier"] for c in json.loads(paths["report_json"].read_text())["changes"]} <= {"auto", "blank"}


def test_cleaning_the_output_again_changes_nothing(r):
    """apply_edits re-runs the cleaner on its own output, so a second pass must be a no-op."""
    import io
    from ingest.pipeline import Cleaner, load_profile
    profile = load_profile("client_prospects")
    profile["leadsource"] = {**profile["leadsource"], "original_column": None}
    buf = io.StringIO()
    r.data.to_csv(buf, index=False)
    again = Cleaner(profile).run([("cleaned.csv", buf.getvalue().encode("utf-8"))])
    assert again.changes == []
    first = r.data[TEMPLATE].fillna("").astype(str)
    assert again.data[TEMPLATE].fillna("").astype(str).equals(first)
