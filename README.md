# WealthAI data onboarding: automatic cleaning engine and upload portal

Clients upload raw exports (CSV or Excel). The engine maps them to the WealthAI
import template, applies your cleaning rules, keeps any extra information as
additional columns, flags anything a person should check, and, after approval,
pushes the file into the WealthAI import.

The cleaning rules are general: they are written for any client's export, not for one client's files. All test
data is made up (`tests/sample_data.py`); no real client data is kept in this repository.

```
raw files ──► read (CSV/Excel, any extension) ──► map columns to template
          ──► clean rows (rules from YAML profile) ──► flag possible duplicates
          ──► name unnamed prospects ──► validate ──► review screen ──► approve ──► WealthAI import
```

## Languages: English, Italian, French, Dutch

`client_prospects.yaml` lists `languages: [it, fr, nl]`; each code loads `config/languages/<code>.yaml`
(English is built into the profile). A language pack adds:

- column headers (Nome / Cognome, Prénom / Nom, Voornaam / Tussenvoegsel / Achternaam, Indirizzo mail, Courriel,
  E-mailadres, Patrimonio, Vermogen, GDPR / RGPD / AVG ...) and name parts;
- value translations (Coniugata, Marié, Gehuwd -> Married/Civil Partnership; Passaparola, Bouche-à-oreille,
  Evenement -> lead sources; persona fisica, personne morale -> Type; and more);
- yes/no words and consent sentences ("NON FORNITO IL CONSENSO ..." -> false), placeholder words (n.d., inconnu,
  onbekend), month names (15 ottobre 2024, 3 mars 1965, 1 mei 1980) and titles (Dott.ssa, Mme, Dhr).

Also language-independent: country names in any of these languages become the English name (Italia, Suisse,
Nederland), numbers in European format are read (1.250.000,50 / 3,5 millions / 2 milioni), and headers are
matched without accents. The AI is told headers may be in any of the four languages.
To add a language (e.g. German), copy `fr.yaml` to `de.yaml`, translate it and add `de` to `languages:`.

## Import-ready output and the data model

`config/data_model/prospect_import.yaml` records, for each of the 70 template columns, where it lands in the
WealthAI database (from `Data_Model_Documentation_v2.xlsx`: Entity Catalog and Field Dictionary), its meaning
and its database limits. The cleaner uses it to:

- write values the way the platform stores them: Domicile as a 2-letter code (GB), Tax country and Tax band as
  platform keys (england_wales_ni, higher_rate), Service types as Discretionary / Advisory / Execution-only,
  Client classification as Retail / Professional / Eligible counterparty, lists with the template's separators,
  Liquidity floor as months;
- block values the database would reject: text longer than the column allows, amounts too large for
  numeric(16,2) / numeric(14,2), non-whole Dependents, percentages outside 0-100;
- warn when a target allocation does not add up to 100%;
- tell the AI what each template column means, so its mapping suggestions are better informed.

Columns with no template match are kept as extra columns after the 70. In the platform these belong in
`parties.protected_payload.crm_unmapped` or an org custom field.
The template's own example row passes through unchanged with no issues (tested).

## Quick start

```bash
pip install -r requirements.txt

# Command line
python cli.py client_export_1.xlsx client_export_2.csv -o output

# Portal
uvicorn app.main:app --reload      # open http://localhost:8000

# Tests (includes the cell-by-cell check against the manual clean)
pytest -q
```

Outputs per run:

| File | What it is |
|---|---|
| `prospects_cleaned.csv` | The import file: the 70 template columns in template order, then the extra columns |
| `prospects_review.xlsx` | For ops: Summary, Cleaned data (green = changed, amber = warning, red = error, with comments), Issues, Changes (every cell before/after and the rule that changed it), Column mapping |
| `prospects_report.json` | Machine-readable version of the above |

## Project layout

```
config/templates/prospect_import_template.csv   your sample format (header = target schema)
config/profiles/client_prospects.yaml           the cleaning rules, as config
ingest/readers.py     reads CSV/Excel by content (an Excel file saved as ".csv" is read correctly)
ingest/mapping.py     header matching: exact -> alias -> fuzzy -> AI suggestion -> keep as extra
ingest/pipeline.py    the cleaning rules, duplicate handling, validation, audit log
ingest/llm.py         optional AI assist (Claude or Azure OpenAI; off unless a key is set), with masking
ingest/report.py      import CSV + review workbook + JSON report
app/main.py           FastAPI portal: upload -> review -> approve; JSON API at /api/clean
app/importer.py       pushes approved files to WealthAI (WEALTHAI_IMPORT_URL) or a local folder
tests/                regression test vs manual clean, unit tests, portal tests
```

## The cleaning rules (profile: `client_prospects`)

The portal, CLI and API use `config/profiles/client_prospects.yaml`, which is built for messy client files from
no particular CRM. The engine:

* maps common header variants to the template (`E-mail Address` → Email, `DOB` → Date of birth,
  `Mobile` → Phone, `Client Type` → Type, `Source` → Leadsource, about 150 aliases);
* combines `First name` / `Middle name` / `Surname` into `Full name`;
* fixes ALL-CAPS or all-lowercase names (`JOHN SMITH` → `John Smith`, `o'neill` → `O'Neill`);
* treats `n/a`, `TBC`, `-`, `unknown` as blank;
* lower-cases emails; puts phones in international `+44 7700 900123` form (no leading `'`), taking the country from the number's
  `+` prefix or else the row's Country (no default country: see "How sure the engine is" below);
* `£1.2m`, `750k`, `2,500,000` → plain numbers, and `$3m` fills a blank Currency with USD (a symbol that
  contradicts the Currency column is flagged, neither is changed);
* Yes/No/Y/N/1/0 → `true`/`false`; `55%` → `55`; `UK`/`England` → `United Kingdom`; `married` → `Married/Civil Partnership`;
* infers Type from the name when it is missing (`... Ltd`, `Holdings`, `LLP` → Company);
* never merges rows by itself: possible duplicates are grouped and flagged, and a person merges them or keeps them separate (see Duplicates below);
* flags a missing name, and leaves a placeholder name ("Unknown", "TBC") blank; it never makes a name up;
* keeps the client's wording in `Original lead source`, and every column not in the template after the 70 template columns.

**Notes split into columns.** Text like `Occupation: Surgeon | Hobby: Polo` becomes one column per label
(separator `|`, `;` or new line, detected automatically). Only text with at least two `Label: value` parts is
split, so ordinary comments stay in Notes. Each label is matched like a header (exact, alias, fuzzy, then AI):
`Occupation: Surgeon` fills Profession (never overwriting a value the file already has); other labels become new
columns. The matches appear under "Notes field" in Column mapping.

**Duplicates** (`dedupe_mode: flag`) are never merged automatically and no gaps are filled from another row:
possible duplicates get one warning per row with a group id (D1, D2 …), the other rows (file and row number)
and the reason. In the portal each group has **Merge** and **Keep separate** buttons (see "Reviewing an upload"):

| Strength | Reason |
|---|---|
| strong | exact repeat (every cleaned value identical), or same email ("shared email, different names (possible household)" when the names differ) |
| medium | same name and same date of birth |
| weak | same name only |

The flags are in Issues and the report only; the import file keeps the 70 template columns.

### How sure the engine is: auto, blank, flag

Every rule has a tier (`ingest/tiers.py`), shown in the `tier` column of the Changes sheet and the JSON report:

* **auto**: unambiguous, so the cell is changed and logged.
* **blank**: emptied on purpose (`placeholder text means blank`, `zero means unknown`).
* **flag**: the engine cannot tell what was meant. The cell is **not changed** and an issue says why.
  Flagged cells never appear in Changes.

What is flagged rather than guessed:

* **Phones:** no `+` prefix and no recognised Country in the row; the wrong number of digits for that country
  (checked with `phonenumbers` "possible", not "valid", so test numbers such as 07700 900123 work); two numbers
  in one cell (`/`, `;`, `,`, "or"). Numbers are never joined. `00` becomes `+`, `(0)` after `+44` is dropped,
  Italian numbers keep their 0 (`+39 02 …`), extensions stay as ` ext 12`.
* **Dates:** every full date is written as `YYYY-MM-DD`. Read: ISO, day/month/year with `/ . -`, year/month/day
  with `/ .`, `20251203`, named months (any of the four languages, `3rd December 2025`, `Dec 3, 2025`), Excel
  serial numbers; a leading weekday and a trailing time are dropped. When one reading is impossible
  (`12/31/2025`, `25/03/2025`) that reading is used. When both are possible (`04/05/2025`) the order comes from
  `date_order` (`dmy`, `mdy`), or with `infer` (default) from the column's other dates in the upload: at least 3
  unambiguous dates agreeing and none disagreeing gives that order with no warning. Otherwise the order most of
  the column's dates use, or with no evidence `date_default_order` (`dmy`), is used, and a warning ("Ambiguous
  date read as …") gives the other reading. Two-digit years take the most recent possible year (for a date of
  birth, someone at least 18 and at most 110), with the same warning when the other century was possible.
  Still flagged and not changed: a year only or a month and year (no day is invented) and impossible days
  (`31/02/1990`).
* **Numbers:** both separators (`1.250,50`), the same separator repeated (`1,250,000`), a decimal part that is not
  3 digits (`12,25`) or a leading 0 (`0.250`) are clear. `1,250` / `1.250` is read only when other cells in the
  column use both separators; otherwise flagged.
* **Allocations:** values that are all 1 or less and add up to 1 become percents (0.6 → 60, logged); values all 1
  or less that don't add up to 1 are flagged.

Running the engine again on its own output changes nothing (the portal does this after every edit).

**Missing required data** (Full name, Type) is left blank, never invented, and reported as
"Required data missing: <column> (left blank)". It does not block the import; set `missing_required: error`
in the profile if it should.

**Summarise with AI** (button above "Things to check") groups the issues and explains what to check and what
to do. Only grouped messages, counts, row numbers and masked non-personal values are sent; names, emails,
phones, addresses, dates of birth and tax IDs never are. AI summaries are cached per upload. Without
`ANTHROPIC_API_KEY` the button gives a rule-based summary instead.

Lead sources that don't fit the four WealthAI values (e.g. "Website", "LinkedIn") and invalid emails
block the import until someone decides. Add the mapping to the profile and they clear for every future file.
`tests/sample_data.py` (made-up files built by the tests) and `tests/test_generic_client.py` show and check all of this.

## Reviewing an upload in the portal

Uploads are cleaned in the background, so the page returns at once and refreshes until the result is ready.
On the job page a person can finish the file without leaving the portal:

* **Grouped issues:** the same problem in many rows shows as one line ("Lead source missing, 30 rows") instead of 30.
  A missing value can be filled for all those rows in one go, or row by row ("Or fill each row separately",
  which names each person; rows left blank stay as they are). Click any row number to jump to that row in the
  preview, with the cell highlighted. The every-row list is still there, folded away.
* **Possible duplicates:** each group is a card with the rows side by side (cells that differ are highlighted).
  **Merge** keeps the first row, fills its blank cells from the others and removes the others; where values
  differ, the first row's value is kept, Notes are joined, and an info note records the other value. **Keep
  separate** removes the warning, and it stays gone when the checks run again.
* **Full screen:** the preview has a "Full screen" button (Esc or "Exit full screen" to leave).
* **Empty uploads:** an empty file, a file with headers only or only blank rows gets a "Nothing to clean"
  page saying which, with "Upload again". Rows with too many or too few cells and blank rows inside a file are fine.
* **Approve and import to WealthAI** is greyed out ("Coming soon"); download the cleaned CSV instead.
* **Edit cells in the preview:** click a cell, type, then "Save changes". The whole file is re-checked with the same
  rules, so a value typed in lower case is still tidied and errors that are fixed disappear. Each edit is logged
  as "edited in portal" in the Changes sheet. Imported uploads can no longer be edited.
* **Teach it once ("Your choice" column in Column mapping):** tick "remember" on a Similar-spelling or AI match,
  move an extra column into a free template column, or confirm an AI-suggested lead source. Saved choices go to
  `config/learned/<profile>.yaml` (or `WEALTHAI_LEARNED_DIR`) and are applied by rule to every later upload, with
  no AI call. The hand-written profile always wins over a learned entry. Delete a line from that file to undo it.

The AI is asked as little as possible: each unknown header is asked once per upload (not once per file), and all
unknown lead-source values go in one call (not one per row).

## Adding a new client or data source

The rules are the same for every client. If a source needs something different (its own header names, value
wording or defaults), copy `config/profiles/client_prospects.yaml` to `config/profiles/<source>.yaml` and change
only those entries; the new profile appears in the portal's data type list automatically. Add a made-up example
file to `tests/sample_data.py` (never real client data) and a test for the rule you added.

New import types (holdings, accounts, transactions) need only a new template CSV in `config/templates/`
plus a profile pointing at it.

## Where AI is used, and where it isn't

Deterministic code does all the cleaning, so the same file always gives the same result and every change
is logged. AI is used only when the rules can't decide:

* headers that don't match the template, aliases or a fuzzy match → AI suggests a target column
  (applied only at 80%+ confidence and shown in "Column mapping");
* lead-source values not in the map → AI suggests a category, raised as a warning for a person to confirm.

Only column names and a few sample values are sent. A value is shown as it is only if it occurs 3+ times in
its column (a category such as "Yes"); one-off values such as names are sent as their shape ("Aaaaaaa"), and
emails, phones and long numbers are masked on top of that. Without an AI key (`ANTHROPIC_API_KEY` or the `AZURE_OPENAI_*` settings) the engine runs fully on rules, and unknown values become
errors to fix. Use a provider agreement with zero data retention and UK/EU processing before turning it on.

## Configuration

| Variable | Purpose |
|---|---|
| `WEALTHAI_IMPORT_URL`, `WEALTHAI_API_TOKEN` | Where approved files are posted (multipart `file`, `client`, `type`). Unset = saved to `imports/` |
| `WEALTHAI_LLM_PROVIDER` (`anthropic` or `azure`; if unset, Anthropic when its key is set, else Azure) | Which AI service to use |
| `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_API_VERSION` | Azure OpenAI settings. One deployment serves both AI jobs (set `WEALTHAI_LLM_MODEL_MATCH` / `_SUMMARY` to a different deployment per job). Calls use strict JSON answers and low (matching) or medium (summary) reasoning effort |
| `ANTHROPIC_API_KEY` (or `ant auth login` + `WEALTHAI_LLM=on`), `WEALTHAI_LLM=off` | Optional AI assist: header and Notes-label mapping, lead-source suggestions, issue summary |
| `WEALTHAI_LLM_MODEL_MATCH` (default `claude-haiku-5-5`, low effort), `WEALTHAI_LLM_MODEL_SUMMARY` (default `claude-sonnet-5-5`, medium effort), `WEALTHAI_LLM_MODEL` | Model per AI job; `WEALTHAI_LLM_MODEL` sets both unless a job-specific one is set. Models that support server-side fallback (Opus, Sonnet 5.5, Fable) get it automatically; Haiku 5.5 does not support it, so it is called without |
| `PORTAL_USER`, `PORTAL_PASSWORD` | Basic auth for the prototype |
| `WEALTHAI_JOBS_DIR` | Where results are stored (default `jobs/`; uploaded files are never saved) |
| `WEALTHAI_LEARNED_DIR` | Where mappings confirmed in the portal are saved (default `config/learned/`) |
| `WEALTHAI_IMPORTS_DIR` | Where approved files are copied when `WEALTHAI_IMPORT_URL` is unset (default `imports/`) |

## To make it production-ready

1. **Auth and tenancy:** replace basic auth with WealthAI login; clients see only their own uploads;
   only ops users can approve.
2. **Storage:** uploaded files are already processed in memory and never written to disk (`jobs/<id>/` holds
   only the cleaned results and `meta.json`). Move those results to encrypted object storage (S3/Azure Blob)
   plus Postgres for job metadata, and delete them after an agreed retention period (UK GDPR).
3. **Import hook:** point `importer.push` at the real WealthAI import endpoint, or call the existing
   import job directly.
4. **Background jobs:** run `clean_files` in a worker (Celery/RQ) for large files; the portal polls status.
5. **Client self-service fixes:** let clients edit flagged cells in the browser and re-run, instead of
   re-uploading.
6. **Auto-approve:** once a source has a track record, auto-import runs with 0 errors and 0 warnings.
7. **Audit:** keep raw file hash, profile version, change log and approver for every import (already
   produced per job; store it permanently).
