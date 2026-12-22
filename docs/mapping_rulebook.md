# Column mapping rulebook

How a client's column header is matched to one of the 70 WealthAI template columns.
Code: `ingest/mapping.py` (matching), `ingest/pipeline.py` (name parts, Notes labels), `ingest/llm.py` (AI).
Rules and aliases: `config/profiles/client_prospects.yaml`.

## 0. Before matching
Headers are compared after "normalising": lower-case, and everything except letters and digits removed.
`E-mail`, `e mail` and `EMAIL` are all `email`.

Accents are removed too (`Prénom` = `prenom`). Headers in Italian, French and Dutch are understood through the
language packs in `config/languages/` (see the README), which add their aliases to rule 2.

## 1. The order of rules (first match wins)

| # | Rule | Test | Confidence | Shown as |
|---|------|------|-----------|----------|
| 1 | Same name | Normalised header equals a template column | 100% | Same name |
| 2 | Known alternative name | Normalised header is in `column_aliases`, a language pack, or `config/learned/` (confirmed in the portal) | 100% | Known alternative name |
| 3 | Similar spelling | Closest template column has similarity of at least 0.88 (`fuzzy_match_threshold`) | the score | Similar spelling |
| 4 | AI suggestion | Only if AI is on, and the AI is at least 0.80 sure | the AI's score | AI suggestion |
| 5 | Not in the template | Nothing above matched | none | Not in the template |

Rules 3 to 5 only see headers that rules 1 and 2 could not place. In one upload, each unknown header is sent to
the AI once, even if it appears in several files.

## 2. Guard rails
- **One header per template column.** If two headers want the same column, the first one in the file gets it. The second goes to the next rule and usually ends up as an extra column.
- **Unmatched headers are never dropped.** They are kept as extra columns after the 70 template columns, under their own name, and an info message is logged.
- **Fuzzy and AI matches are always logged** as an info issue ("column 'X' matched to 'Y'") so you can check them.
- **The AI may only choose a template column that is still free.** Anything else it returns is ignored. It can also answer NONE.
- **Any AI failure** (no key, no credit, refusal, network) falls back to rules 1 to 3 and 5. Nothing breaks.

## 3. Name parts (combined)
If the file has no `Full name` column but has First name / Forename / Given name and/or Surname / Last name / Family name
(plus optional Title, Middle name), they are joined in the order title, first, middle, last into `Full name`.
The mapping table shows them as "Combined" at 100%. The lists are in `name_parts` in the profile.

## 4. Labels inside the Notes column
- The Notes text is split on `|`, `;` or new lines (`separator: auto`).
- Splitting only happens if at least two parts look like `Label: value` (`auto_detect`).
- Each label is mapped once per upload with the same rules 1 to 5 above, using up to 5 example values. They appear under the pseudo-file "Notes field" in the mapping table.
- Text that is not a `Label: value` part stays in Notes (`keep_in_notes: remainder`).

## 5. What the AI sees
- Header names, the list of free template columns with what each one holds in the platform (from `config/data_model/prospect_import.yaml`), and up to 5 example values per header.
- Example values: a value is shown only if it appears at least 3 times in the column (a category such as "Yes" or a consent sentence). One-off values, such as names, are sent only as their shape ("Manuela" -> "Aaaaaaa"). Emails, phone numbers and digit runs are masked on top of that, and each value is cut to 60 characters.
- Whole rows are never sent. The model is `claude-haiku-5-5` at low effort (Anthropic) or your Azure OpenAI deployment at low reasoning effort, with a fixed JSON answer format either way.

## 6. Fixing a wrong or missing match
**In the portal (easiest):** on the job page, Column mapping, "Your choice" column: tick "remember" on a match,
or move an extra column into a free template column, then "Save my choices". The file is re-checked straight away
and the choice is saved to `config/learned/<profile>.yaml` for every later upload. Shown as "Your choice".

**In the profile:**
1. Open `config/profiles/client_prospects.yaml`.
2. Under `column_aliases`, add `Client's header: Template column`. Case, spaces and punctuation don't matter.
3. Save. It applies to every future upload (the portal reloads on save). No code change.

Lower `fuzzy_match_threshold` to accept looser spellings (riskier) or raise it to be stricter.

## 7. Where to check a mapping
The job page, "Column mapping" table: every source column, where it went, how, and with what confidence.
Rows marked Similar spelling or AI suggestion are the ones worth a glance.
