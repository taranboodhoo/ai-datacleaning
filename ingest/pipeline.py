"""Cleaning pipeline: raw client files -> WealthAI import file + review report.

Order of work
  1. read every uploaded file (CSV or Excel, whatever the extension)
  2. map headers to the template; unmatched columns are kept as extras
  3. clean each row (notes, dates, numbers, defaults, type, lead source, names)
  4. merge rows that are the same prospect exported in more than one file
  5. give unnamed prospects a readable placeholder name
  6. validate, and log every cell that changed and why
"""
from __future__ import annotations

import calendar
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml

from . import llm
from .mapping import map_columns
from .readers import read_table
from .tiers import tier_for

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@dataclass
class Issue:
    row: int | None          # 1-based row in the cleaned output (None = whole file)
    column: str | None
    severity: str            # error (blocks import) | warning (review) | info
    message: str
    value: str | None = None


@dataclass
class Change:
    row: int
    column: str
    before: str | None
    after: str | None
    rule: str
    tier: str = "auto"       # auto | blank (flagged cells are never changed; see ingest/tiers.py)


@dataclass
class Result:
    data: pd.DataFrame
    issues: list[Issue] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    mappings: dict[str, list[dict]] = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    ai_leadsources: dict[str, str] = field(default_factory=dict)   # original value -> AI's category (to confirm)

    @property
    def can_import(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    def issues_df(self) -> pd.DataFrame:
        cols = ["row", "column", "severity", "message", "value"]
        return pd.DataFrame([asdict(i) for i in self.issues], columns=cols)

    def changes_df(self) -> pd.DataFrame:
        cols = ["row", "column", "before", "after", "rule", "tier"]
        return pd.DataFrame([asdict(c) for c in self.changes], columns=cols)


def load_profile(name_or_path: str) -> dict:
    p = Path(name_or_path)
    if not p.exists():
        p = CONFIG_DIR / "profiles" / f"{name_or_path}.yaml"
    profile = yaml.safe_load(p.read_text(encoding="utf-8"))
    tmpl = CONFIG_DIR / profile["template"]
    profile["_template_columns"] = list(pd.read_csv(tmpl, nrows=0).columns)
    profile["_id"] = p.stem
    _merge_languages(profile)
    _merge_learned(profile)
    dm = profile.get("data_model")
    profile["_data_model"] = (yaml.safe_load((CONFIG_DIR / dm).read_text(encoding="utf-8"))["columns"]
                              if dm else {})
    profile["_id"] = p.stem
    return profile


def _merge_languages(profile: dict) -> None:
    """Add the aliases, value translations and words from config/languages/<code>.yaml for each
    language listed under `languages:`. What the profile itself says always wins."""
    langs = profile.get("languages") or []
    months: dict[str, str] = {}
    for lang in langs:
        f = CONFIG_DIR / "languages" / f"{lang}.yaml"
        if not f.exists():
            continue
        pack = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        aliases = profile.setdefault("column_aliases", {})
        for k, v in (pack.get("column_aliases") or {}).items():
            aliases.setdefault(k, v)
        parts = profile.setdefault("name_parts", {})
        for part, names in (pack.get("name_parts") or {}).items():
            parts[part] = list(dict.fromkeys(list(parts.get(part, [])) + list(names)))
        vmaps = profile.setdefault("value_maps", {})
        for col, m in (pack.get("value_maps") or {}).items():
            merged = dict(m)
            merged.update(vmaps.get(col) or {})
            vmaps[col] = merged
        b = profile.setdefault("booleans", {})
        for key in ("true_values", "false_values", "negative_words", "positive_words"):
            b[key] = list(dict.fromkeys(list(b.get(key, [])) + list((pack.get("booleans") or {}).get(key, []))))
        profile["null_values"] = list(dict.fromkeys(list(profile.get("null_values", [])) + list(pack.get("null_values", []))))
        ls = profile.get("leadsource")
        if ls is not None:
            lmap = dict((pack.get("leadsource") or {}).get("map") or {})
            lmap.update(ls.get("map") or {})
            ls["map"] = lmap
            ls["event_keywords"] = list(dict.fromkeys(list(ls.get("event_keywords", []))
                                                      + list((pack.get("leadsource") or {}).get("event_keywords", []))))
        months.update({fold(k): v for k, v in (pack.get("months") or {}).items()})
        if pack.get("titles") and profile.get("names") is not None:
            profile["names"]["titles"] = list(dict.fromkeys(list(profile["names"].get("titles", [])) + list(pack["titles"])))
    profile["_months"] = months
    profile["_country_names"] = localized_country_names(langs)


def learned_dir() -> Path:
    """Where mappings confirmed in the portal are kept (config/learned/, or WEALTHAI_LEARNED_DIR)."""
    import os
    return Path(os.getenv("WEALTHAI_LEARNED_DIR") or CONFIG_DIR / "learned")


def _merge_learned(profile: dict) -> None:
    """Add mappings people confirmed in the portal (config/learned/<profile>.yaml). The profile itself wins."""
    f = learned_dir() / f"{profile.get('_id') or ''}.yaml"
    if not f.exists():
        return
    learned = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    aliases = profile.setdefault("column_aliases", {})
    for k, v in (learned.get("column_aliases") or {}).items():
        aliases.setdefault(k, v)
    ls = profile.get("leadsource")
    if ls is not None:
        lmap = ls.setdefault("map", {})
        for k, v in (learned.get("leadsource_map") or {}).items():
            lmap.setdefault(k, v)


DEFAULT_PROFILE = "client_prospects"


def list_profiles() -> list[dict]:
    """All profiles, the default (generic client spreadsheet) first."""
    out = []
    for p in sorted((CONFIG_DIR / "profiles").glob("*.yaml")):
        y = yaml.safe_load(p.read_text(encoding="utf-8"))
        out.append({"id": p.stem, "name": y.get("name", p.stem), "description": y.get("description", "")})
    return sorted(out, key=lambda x: x["id"] != DEFAULT_PROFILE)


# ---------------------------------------------------------------- value helpers

def fold(v) -> str:
    """Comparison key for values: lower-case, accents removed, single spaces ('Célibataire' -> 'celibataire')."""
    from .mapping import _strip_accents
    return re.sub(r"\s+", " ", _strip_accents(str(v).lower())).strip()


def localized_country_names(langs: list[str]) -> dict[str, str]:
    """{folded country name in Italian/French/Dutch/...: English name}, from pycountry's translations."""
    out: dict[str, str] = {}
    try:
        import gettext
        import pycountry
    except ImportError:
        return out
    for lang in langs:
        if lang == "en":
            continue
        try:
            t = gettext.translation("iso3166-1", pycountry.LOCALES_DIR, languages=[lang])
        except OSError:
            continue
        for c in pycountry.countries:
            english = getattr(c, "common_name", None) or c.name
            for n in {c.name, getattr(c, "common_name", c.name), getattr(c, "official_name", c.name)}:
                local = t.gettext(n)
                if local != n:
                    out.setdefault(fold(local), english)
    return out


def translate_months(value: str, months: dict[str, str]) -> str:
    """'15 ottobre 2024' -> '15 October 2024' (months: folded local name -> English)."""
    if not months:
        return value
    return re.sub(r"[^\W\d_]+\.?", lambda m: months.get(fold(m.group().rstrip(".")), m.group()), value)


def shape(v: str) -> str:
    """'Manuela Rossi' -> 'Aaaaaaa Aaaaa', 'SW1A 1AA' -> 'AA9A 9AA': the form of a value without its content."""
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", lambda m: "A" if m.group().isupper() else "a", str(v)[:40]))


def safe_samples(values, min_count: int = 3, n: int = 5) -> list[str]:
    """Example values that may be shown to the AI. A value is shown as it is only if it occurs at least
    `min_count` times in the column (a category such as 'Yes' or a consent sentence); one-off values such as
    names are replaced by their shape, so no individual's details are sent."""
    vals = [str(v) for v in values if not _blank(v)]
    counts: dict[str, int] = {}
    for v in vals:
        counts[v] = counts.get(v, 0) + 1
    common = [v for v, c in sorted(counts.items(), key=lambda kv: -kv[1]) if c >= min_count]
    rare = [shape(v) for v in dict.fromkeys(vals) if counts[v] < min_count]
    return list(dict.fromkeys(common + rare))[:n]


def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == ""


def _s(v) -> str | None:
    return None if _blank(v) else re.sub(r"\s+", " ", str(v)).strip()


_MONTH_NUM = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTH_NUM.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTH_NUM["sept"] = 9
_ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?")
_NUM_DATE = re.compile(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})")
_NAMED_DMY = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?[\s\-/.,]+([A-Za-z]{3,9})\.?[\s\-/.,]+(\d{4}|\d{2})")
_NAMED_MDY = re.compile(r"([A-Za-z]{3,9})\.?[\s\-/.,]+(\d{1,2})(?:st|nd|rd|th)?,?[\s\-/.,]+(\d{4}|\d{2})")
_YEAR_ONLY = re.compile(r"(1[89]\d\d|20\d\d)")
_YMD_SLASH = re.compile(r"(\d{4})[/.](\d{1,2})[/.](\d{1,2})")              # 2025/12/03, 2025.12.03
_COMPACT_DATE = re.compile(r"(19\d\d|20\d\d)(\d\d)(\d\d)")                 # 20251203
_WEEKDAY = re.compile(r"^(mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?,?\s+", re.I)
_TIME_PART = re.compile(r"(.+?\d)(?:,?\s+|T)\d{1,2}[:.]\d{2}(?:[:.]\d{2}(?:\.\d+)?)?\s*(?:[ap]\.?m\.?)?"
                        r"\s*(?:Z|UTC|GMT|[+-]\d{2}:?\d{2})?", re.I)
_MONTH_YEAR = re.compile(r"(\d{1,2})[/.\-](\d{4})|(\d{4})[/.\-](\d{1,2})|([A-Za-z]{3,9})\.?[\s\-/.,]+(\d{4})")


DATE_CHECK = "Ambiguous date read as"     # start of every "a date was converted, please check" warning


class UploadProblem(ValueError):
    """The upload has nothing to clean (empty file, headers only, blank rows only). str() is for people."""


def _why_empty(data: bytes | None, df: pd.DataFrame) -> str:
    if data is not None and not data.strip():
        return "the file is empty"
    if len(df.columns):
        return "it has column headers but no data rows"
    return "it has no data, only blank rows"


@dataclass
class DateRead:
    """What a date cell says. status: ok | ambiguous | flag."""
    status: str
    value: date | None = None
    readings: tuple = ()          # ambiguous: (day-first date, month-first date)
    note: str = ""                # ok: detail for the change log; flag: the reason
    evidence: str | None = None   # "dmy" / "mdy" when this value on its own shows the column's order
    check: str = ""               # ok, but a choice was made (e.g. two-digit year): raised as a warning


def _year_candidates(yy: str, dob: bool, today: date) -> list[int]:
    if len(yy) == 4:
        return [int(yy)]
    cands = [1900 + int(yy), 2000 + int(yy)]
    cands = [y for y in cands if y <= today.year]                     # no dates in the future
    if dob:
        cands = [y for y in cands if today.year - y <= 110]            # nobody is older than 110
    return cands


def read_date(value: str, dob: bool = False, today: date | None = None) -> DateRead:
    """Read one date cell without guessing.

    Accepted: ISO (2025-12-03), day/month/year with / . or -, named months (3 December 2025, Dec 3, 2025),
    year/month/day with / or ., 20251203, a leading weekday and a trailing time (both dropped), Excel serial
    numbers. A two-digit year becomes the most recent possible year (for a date of birth: someone at least 18)
    and, when the other century was also possible, `check` says so.
    A date such as 04/05/2025, where both parts are 12 or less, is "ambiguous": the caller decides the order
    (from the profile, or from the column's other dates). Partial dates and impossible days are flagged.
    """
    today = today or date.today()
    s = _WEEKDAY.sub("", value.strip()).strip()
    t = _TIME_PART.fullmatch(s)
    if t:
        s = t.group(1).strip()
    m = _YMD_SLASH.fullmatch(s) or _COMPACT_DATE.fullmatch(s)
    if m:
        s = "-".join(m.groups())
    m = _ISO_DATE.fullmatch(s)
    if m:
        try:
            return DateRead("ok", date(*map(int, m.groups())))
        except ValueError:
            return DateRead("flag", note="Date not recognised (no such day)")
    if re.fullmatch(r"\d{5}(\.0+)?", s) and 20000 < float(s) < 60000:
        return DateRead("ok", date(1899, 12, 30) + timedelta(days=int(float(s))), note="Excel serial number")
    if _YEAR_ONLY.fullmatch(s):
        return DateRead("flag", note="Partial date (year only); a full date is needed, none was invented")
    if _MONTH_YEAR.fullmatch(s) and not _NUM_DATE.fullmatch(s):
        mm = _MONTH_YEAR.fullmatch(s)
        if not mm.group(5) or mm.group(5).lower() in _MONTH_NUM:
            return DateRead("flag", note="Partial date (month and year only); a full date is needed, none was invented")

    check = ""

    def year_of(yy: str) -> tuple[int | None, str, str]:
        nonlocal check
        ys = _year_candidates(yy, dob, today)
        if len(ys) == 1:
            return ys[0], ("" if len(yy) == 4 else f"two-digit year '{yy}' read as {ys[0]}"), ""
        if not ys:
            return None, "", f"Two-digit year '{yy}' gives no possible date (it would be in the future or too old)"
        adult = [y for y in ys if today.year - y >= 18] if dob else ys
        y = max(adult or ys)
        other = min(ys) if y == max(ys) else max(ys)
        check = f"two-digit year '{yy}' read as {y}; it could also be {other}"
        return y, f"two-digit year '{yy}' read as {y}", ""

    m = _NUM_DATE.fullmatch(s)
    if m:
        a, b, yy = m.groups()
        y, note, why = year_of(yy)
        if y is None:
            return DateRead("flag", note=why)
        a, b = int(a), int(b)

        def make(d, mo):
            try:
                return date(y, mo, d)
            except ValueError:
                return None
        dmy, mdy = make(a, b), make(b, a)
        if dmy is None and mdy is None:
            return DateRead("flag", note="Date not recognised (no such day)")
        if dmy and mdy and dmy != mdy:
            return DateRead("ambiguous", readings=(dmy, mdy), note=note, check=check)
        if dmy and mdy:                                                # e.g. 05/05/2025: same either way
            return DateRead("ok", dmy, note=note, check=check)
        return DateRead("ok", dmy or mdy, note=note, evidence="dmy" if dmy else "mdy", check=check)

    for rx, order in ((_NAMED_DMY, "dmy"), (_NAMED_MDY, "mdy")):
        m = rx.fullmatch(s)
        if m:
            d, mon, yy = (m.group(1), m.group(2), m.group(3)) if order == "dmy" else (m.group(2), m.group(1), m.group(3))
            mo = _MONTH_NUM.get(mon.lower())
            if not mo:
                break
            y, note, why = year_of(yy)
            if y is None:
                return DateRead("flag", note=why)
            try:
                return DateRead("ok", date(y, mo, int(d)), note=note, check=check)
            except ValueError:
                return DateRead("flag", note="Date not recognised (no such day)")
    return DateRead("flag", note="Date not recognised")


def parse_date(value: str, dayfirst: bool = True) -> date | None:
    """One date with a fixed order for ambiguous values (no guessing, no swapping). None if not a full date."""
    r = read_date(value)
    if r.status == "ok":
        return r.value
    if r.status == "ambiguous":
        return r.readings[0 if dayfirst else 1]
    return None


_MULTIPLIERS = [  # longest first; English, Italian, French, Dutch
    (r"(miliardi|miliardo|milliards?|miljard|mld|bn|b)", 1_000_000_000),
    (r"(milioni|milione|millions?|miljoen|mln|mio|mm|mn|m)", 1_000_000),
    (r"(mila|mille|duizend|k)", 1_000),
]


def parse_number(value: str) -> float | None:
    s = value.strip().lower().replace("\u00a0", "").replace(" ", "").replace("'", "")
    s = re.sub(r"^(gbp|usd|eur|euro|chf|aed|[£$€])", "", s)
    s = re.sub(r"(gbp|usd|eur|euro|chf|aed|[£$€])$", "", s)
    mult = 1
    for pat, m in _MULTIPLIERS:
        if re.search(r"\d" + pat + r"\.?$", s):
            mult, s = m, re.sub(pat + r"\.?$", "", s)
            break
    # Thousands / decimal separators: 1,250,000.50 (UK) or 1.250.000,50 (Europe)
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif re.fullmatch(r"\(?-?\d{1,3}(\.\d{3}){2,}\)?", s):          # 1.250.000
        s = s.replace(".", "")
    elif re.fullmatch(r"\(?-?\d+,\d{1,2}\)?", s):                    # 1,5 or 0,75 (decimal comma)
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        n = float(s) * mult
    except ValueError:
        return None
    return -n if neg else n


_CCY_RX = r"(gbp|usd|eur|euro|chf|aed|sgd|hkd|[£$€¥₹])"


def _number_core(value: str) -> tuple[str, float, bool] | None:
    """Strip currency, spaces, multiplier words and accounting brackets: ('1,250', 1e6, negative)."""
    s = value.strip().lower().replace("\u00a0", "").replace(" ", "").replace("'", "")
    s = re.sub("^" + _CCY_RX, "", s)
    s = re.sub(_CCY_RX + "$", "", s)
    mult = 1
    for pat, m in _MULTIPLIERS:
        if re.search(r"\d" + pat + r"\.?$", s):
            mult, s = m, re.sub(pat + r"\.?$", "", s)
            break
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if s.startswith("-"):
        neg, s = not neg, s[1:]
    if re.fullmatch(r"\d+(\.\d+)?e[+-]?\d+", s):          # 1e15 / 1.5E+06 (Excel exports): unambiguous
        return str(float(s)), mult, neg
    if not re.fullmatch(r"\d[\d.,]*", s) or s[-1] in ".,":
        return None
    return s, mult, neg


def number_locale(value: str) -> str | None:
    """'dot' for 1,250.50 (dot is the decimal), 'comma' for 1.250,50; None when the cell can't tell."""
    core = _number_core(value)
    if not core or not ("," in core[0] and "." in core[0]):
        return None
    return "dot" if core[0].rfind(".") > core[0].rfind(",") else "comma"


def parse_number_strict(value: str, locale: str | None = None) -> tuple[float | None, str]:
    """(number, status). status: ok | ambiguous | invalid.

    Unambiguous: both separators (1.250,50), the same separator twice or more (1,250,000), a decimal part that
    is not 3 digits (1,5 / 12.25), a leading 0 (0.250). One separator followed by exactly 3 digits (1,250 or
    1.250) could be a thousand or a decimal: it is read only when `locale` says which separator is the decimal
    (taken from other cells in the same column), otherwise it is 'ambiguous'.
    """
    core = _number_core(value)
    if core is None:
        return None, "invalid"
    s, mult, neg = core
    if "," in s and "." in s:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        thou = "," if dec == "." else "."
        if s.count(dec) > 1:
            return None, "invalid"
        s = s.replace(thou, "").replace(dec, ".")
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        parts = s.split(sep)
        if len(parts) > 2:                                             # 1,250,000 / 1.250.000
            if not all(len(x) == 3 for x in parts[1:]):
                return None, "invalid"
            s = "".join(parts)
        elif len(parts[1]) != 3 or parts[0] == "0":                    # 1,5 / 12.25 / 0.250
            s = parts[0] + "." + parts[1]
        elif locale:                                                   # 1,250 / 1.250: decided by the column
            dec = "." if locale == "dot" else ","
            s = parts[0] + ("." if sep == dec else "") + parts[1]
        else:
            return None, "ambiguous"
    try:
        n = float(s) * mult
    except ValueError:
        return None, "invalid"
    return (-n if neg else n), "ok"


def fmt_number(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else f"{n:.2f}".rstrip("0").rstrip(".")


def to_iso2(value: str, country_map: dict) -> str | None:
    """'United Kingdom' / 'UK' / 'gb' -> 'GB'. None if not recognised."""
    v = country_map.get(value.lower().replace(".", ""), value).strip()
    if re.fullmatch(r"[A-Za-z]{2}", v):
        return v.upper()
    try:
        import pycountry
        return pycountry.countries.lookup(v).alpha_2
    except (ImportError, LookupError):
        return None


def to_slug(value: str) -> str:
    """'Higher rate' -> 'higher_rate'"""
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def to_months(value: str) -> float | None:
    """'6 months' -> 6, '1 year' / '1y' -> 12, '8' -> 8."""
    m = re.fullmatch(r"\s*([\d.]+)\s*(months?|mths?|m|years?|yrs?|y)?\s*", value.lower())
    if not m:
        return None
    n = float(m.group(1))
    return n * 12 if (m.group(2) or "").startswith("y") else n


CURRENCY_SYMBOLS = {"£": "GBP", "$": "USD", "€": "EUR", "¥": "JPY", "₹": "INR", "chf": "CHF", "aed": "AED",
                    "gbp": "GBP", "usd": "USD", "eur": "EUR", "sgd": "SGD", "hkd": "HKD"}


def currency_hint(value: str) -> str | None:
    """'£1.2m' -> GBP, '$3m' -> USD, '2,000 EUR' -> EUR; None if the number carries no currency."""
    s = value.strip().lower()
    for sym, code in CURRENCY_SYMBOLS.items():
        if s.startswith(sym) or s.endswith(sym):
            return code
    return None


def proper_case(name: str) -> str:
    """'JOHN SMITH' / 'mary ann o'neill' -> 'John Smith' / 'Mary Ann O'Neill'. Mixed case is left alone."""
    if not (name.isupper() or name.islower()):
        return name
    return re.sub(r"[^\W\d_]+", lambda m: m.group().capitalize(), name.lower())


_PHONE_EXT = re.compile(r"\s*(?:ext\.?|extension|x|#)\s*(\d{1,6})\s*$", re.I)
_PHONE_SPLIT = re.compile(r"\s*(?:[/;,]|\bor\b|\boppure\b|\bou\b|\bof\b)\s*", re.I)


def normalise_phone(value: str, region: str | None = None) -> tuple[str | None, str]:
    """('+44 7700 900123', 'prefix' | 'Country column') when the number can be written internationally,
    or (None, reason) when the cell must be left as it is.

    The country comes from the number's own + prefix, else from `region` (the row's Country as a 2-letter
    code). Checked with is_possible_number (right length for that country), not is_valid_number, because
    test and fictional numbers such as 07700 900123 are possible but not "valid". A cell with two numbers is
    never joined into one.
    """
    import phonenumbers
    s = value.strip().lstrip("'").strip()
    if sum(len(re.sub(r"\D", "", x)) >= 6 for x in _PHONE_SPLIT.split(s)) > 1:
        return None, "the cell holds more than one number"
    ext = None
    m = _PHONE_EXT.search(s)
    if m:
        ext, s = m.group(1), s[:m.start()].strip()
    if s.startswith("00"):
        s = "+" + s[2:]
    s = re.sub(r"^\+(\d{1,3})\s*\(0\)\s*", r"+\1 ", s)            # +44 (0)20 ... -> +44 20 ...
    if s.startswith("+"):
        reg, source = None, "prefix"
    elif region and region in phonenumbers.SUPPORTED_REGIONS:
        reg, source = region, "Country column"
    else:
        return None, "no country code (+..) and no recognised Country in the row to tell which country it is from"
    try:
        n = phonenumbers.parse(s, reg)
    except phonenumbers.NumberParseException:
        return None, "not a phone number"
    # is_possible_number also accepts "local only" numbers (too short to dial from abroad); require the full length
    if phonenumbers.is_possible_number_with_reason(n) != phonenumbers.ValidationResult.IS_POSSIBLE:
        where = phonenumbers.region_code_for_number(n) or reg or "its country"
        return None, f"wrong number of digits for {where}"
    out = phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.INTERNATIONAL)
    return out + (f" ext {ext}" if ext else ""), source


NOTE_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9 &/().'_-]{0,39}$")


def split_notes(text: str, ncfg: dict) -> tuple[list[tuple[str, str]], list[str]]:
    """Split 'Key: value | Key: value' text into (key, value) pairs plus leftover free text.

    separator: a fixed string, or "auto" (picks |, ; or new line, whichever gives most pairs).
    auto_detect: only split when at least two parts look like 'Label: value', so ordinary
    free-text notes ("Called: no answer") are left alone.
    """
    sep = ncfg.get("separator", "|")
    candidates = ["|", ";", "\n"] if sep == "auto" else [sep]
    best: tuple[list, list] = ([], [str(text)])
    for sp in candidates:
        pairs, remainder = [], []
        for part in str(text).split(sp):
            part = part.strip()
            if not part:
                continue
            key = part.split(":", 1)[0].strip() if ":" in part else None
            if key and NOTE_KEY.match(key) and not key.lower().endswith(("http", "https")):
                pairs.append((key, part.split(":", 1)[1].strip()))
            else:
                remainder.append(part)
        if len(pairs) > len(best[0]):
            best = (pairs, remainder)
    if ncfg.get("auto_detect") and len(best[0]) < 2:
        return [], [str(text)]
    return best


# ------------------------------------------------------------------ the engine

class Cleaner:
    def __init__(self, profile: dict | str, defaults: dict | None = None):
        self.p = load_profile(profile) if isinstance(profile, str) else profile
        self.template = self.p["_template_columns"]
        self.issues: list[Issue] = []
        self.changes: list[Change] = []
        self._note_key_map: dict[str, str] = {}
        # Values chosen on the upload form for the whole upload; they only fill blank cells
        self.defaults = {k: str(v).strip() for k, v in (defaults or {}).items() if v and str(v).strip()}
        self._ai_map_cache: dict = {}             # header -> AI answer, shared by all files of the upload
        self._ls_pending: dict[str, dict] = {}    # unknown lead source -> rows waiting for one AI call
        self.ai_leadsources: dict[str, str] = {}
        # Decided per column once every row has been read (the column's other cells are the evidence)
        self._date_evidence: dict[str, dict[str, int]] = {}   # column -> {"dmy": n, "mdy": n}
        self._date_pending: list[tuple] = []                  # (rec, column, value, DateRead)
        self._num_evidence: dict[str, dict[str, int]] = {}    # column -> {"dot": n, "comma": n}
        self._num_pending: list[tuple] = []                   # (rec, column, value)

    @staticmethod
    def _problem(rec: dict, col: str, sev: str, msg: str, val=None):
        rec.setdefault("_problems", []).append((col, sev, msg, val))

    # -- logging helpers
    def _issue(self, row, col, sev, msg, val=None):
        self.issues.append(Issue(row, col, sev, msg, None if val is None else str(val)))

    def _set(self, rec: dict, col: str, new, rule: str):
        old = rec.get(col)
        new = _s(new)
        if _s(old) != new:
            rec.setdefault("_changes", []).append((col, _s(old), new, rule))
        rec[col] = new

    # -- step 1+2: read and map
    def _load(self, files):
        frames, mappings = [], {}
        for order, f in enumerate(files):
            name, data = (f if isinstance(f, tuple) else (Path(f).name, None))
            path = f if not isinstance(f, tuple) else name
            df = read_table(path, data)
            if df.empty:
                why = _why_empty(data, df)
                self._empty_files.append(f"{name}: {why}")
                self._issue(None, None, "warning", f"{name}: skipped, {why}")
                continue
            hr = df.attrs.get("header_row", 0)
            for pos in df.attrs.get("folded_rows", []):
                self._issue(None, None, "warning",
                            f"{name}: line {hr + 2 + pos} of the file has more cells than the header; "
                            "the extra text was added to the last column")
            samples = {c: safe_samples(df[c]) for c in df.columns}   # what the AI may see
            mr = map_columns(list(df.columns), self.template, self.p, samples, self._ai_map_cache)
            mappings[name] = [m.as_dict() for m in mr.mappings]
            for m in mr.mappings:
                if m.method in ("fuzzy", "llm"):
                    self._issue(None, m.target, "info",
                                f"{name}: column '{m.source}' matched to '{m.target}' ({m.method}, {m.confidence:.0%})")
                if m.method == "extra":
                    self._issue(None, m.source, "info",
                                f"{name}: column '{m.source}' is not in the template, kept as an extra column")
            df = df.rename(columns=mr.rename_dict())
            df = self._combine_name_parts(df, name, mappings[name])
            df["_source_file"] = name
            df["_source_row"] = range(df.attrs.get("header_row", 0) + 2, df.attrs.get("header_row", 0) + 2 + len(df))
            df["_file_order"] = order
            frames.append(df)
        if not frames:
            return pd.DataFrame(), mappings
        return pd.concat(frames, ignore_index=True, sort=False), mappings

    def _combine_name_parts(self, df: pd.DataFrame, fname: str, mapping_log: list[dict]) -> pd.DataFrame:
        """First name / Middle name / Surname columns -> Full name (only if the file has no Full name)."""
        cfg = self.p.get("name_parts")
        target = (self.p.get("names") or {}).get("column", "Full name")
        if not cfg or target in df.columns:
            return df
        from .mapping import _norm
        found, parts = [], set()
        for part in ("title", "first", "middle", "last"):
            wanted = {_norm(x) for x in cfg.get(part, [])}
            col = next((c for c in df.columns if _norm(c) in wanted), None)
            if col:
                found.append(col)
                parts.add(part)
        if not parts & {"first", "last"}:
            return df
        df[target] = df[found].apply(
            lambda r: " ".join(str(v).strip() for v in r if not _blank(v)) or None, axis=1)
        for m in mapping_log:
            if m["source"] in found:
                m["target"], m["method"], m["confidence"] = target, "combined", 1.0
        self._issue(None, target, "info", f"{fname}: {', '.join(found)} combined into '{target}'")
        return df.drop(columns=found)

    def _map_note_keys(self, raw: pd.DataFrame, mappings: dict):
        """Decide once per upload where each Notes label goes: a template column (exact, alias,
        fuzzy or AI match, using example values) or its own extra column."""
        ncfg = self.p.get("notes") or {}
        ncol = ncfg.get("column")
        self._note_key_map = {}
        if not (ncfg.get("map_keys") and ncol and ncol in raw.columns):
            return
        all_vals: dict[str, list[str]] = {}
        for text in raw[ncol].dropna():
            for key, val in split_notes(text, ncfg)[0]:
                all_vals.setdefault(key, []).append(val)
        samples = {k: safe_samples(v) for k, v in all_vals.items()}   # what the AI may see
        if not samples:
            return
        mr = map_columns(list(samples), self.template, self.p, samples, self._ai_map_cache)
        mappings["Notes field"] = [m.as_dict() for m in mr.mappings]
        for m in mr.mappings:
            self._note_key_map[m.source.lower()] = m.target or m.source
            if m.target:
                self._issue(None, m.target, "info",
                            f"Notes label '{m.source}' goes into template column '{m.target}' "
                            f"({m.method}, {m.confidence:.0%})")
        new_cols = [m.source for m in mr.mappings if not m.target]
        if new_cols:
            self._issue(None, ncol, "info", f"Notes split into new columns: {', '.join(new_cols)}")

    # -- step 3: per-row cleaning
    def _clean_row(self, rec: dict, extra_cols: list[str]):
        p = self.p
        for k in list(rec):
            if not k.startswith("_"):
                rec[k] = _s(rec[k])

        # Placeholder text such as "n/a" or "TBC" means blank (names are handled separately)
        nulls = {fold(x) for x in p.get("null_values", [])}
        name_col = (p.get("names") or {}).get("column", "Full name")
        if nulls:
            for k in list(rec):
                if not k.startswith("_") and k != name_col and rec[k] and fold(rec[k]) in nulls:
                    self._set(rec, k, None, "placeholder text means blank")

        # Values chosen for the whole upload (e.g. lead source of an event list) fill blank cells only
        for col, val in self.defaults.items():
            if not rec.get(col):
                self._set(rec, col, val, "upload default")

        # Email: trim and lower-case
        if p.get("clean_email") and rec.get("Email"):
            self._set(rec, "Email", rec["Email"].replace(" ", "").lower(), "email tidy")

        # Phone: international format, as in the sample template
        # The country comes from the number's own +prefix, else from the row's Country. A number that can't
        # be placed, has the wrong length or shares its cell with another number is left as it is and flagged.
        pcfg = p.get("phone")
        if pcfg:
            for col in pcfg.get("columns", ["Phone"]):
                if rec.get(col):
                    new, how = normalise_phone(rec[col], self._phone_region(rec, pcfg))
                    if new is None:
                        self._problem(rec, col, "warning", f"Phone not changed: {how}", rec[col])
                    else:
                        self._set(rec, col, pcfg.get("prefix", "") + new,
                                  f"phone to international format (country from {how})")

        # Notes -> separate columns ("Occupation: Surgeon | Hobby: Polo")
        ncfg = p.get("notes") or {}
        ncol = ncfg.get("column")
        if ncol and rec.get(ncol):
            pairs, remainder = split_notes(rec[ncol], ncfg)
            nulls = {str(x).lower() for x in ncfg.get("null_values", [])}
            for key, val in pairs:
                out_col = self._note_key_map.get(key.lower()) or key
                if out_col not in extra_cols and out_col not in self.template:
                    extra_cols.append(out_col)
                val = None if val.lower() in nulls else val
                if out_col in self.template and rec.get(out_col):
                    continue                              # never overwrite a real column
                self._set(rec, out_col, val, "parsed from Notes")
            if pairs:
                keep = ncfg.get("keep_in_notes", "remainder")
                if keep == "blank":
                    self._set(rec, ncol, None, "Notes split into columns")
                elif keep == "remainder":
                    self._set(rec, ncol, " | ".join(remainder) or None, "Notes split into columns")

        # Value maps (e.g. Entity -> Company)
        for col, vmap in (p.get("value_maps") or {}).items():
            v = rec.get(col)
            if v:
                lut = {fold(k): val for k, val in vmap.items()}
                if fold(v) in lut:
                    self._set(rec, col, lut[fold(v)], f"standardised {col}")

        # Dates. Unambiguous dates are fixed now. 04/05/2025-style dates (both parts 12 or less) follow the
        # profile's date_order (dmy / mdy), or with "infer" wait until the column's other dates show the order.
        order = p.get("date_order", "infer")
        fmt = p.get("date_output_format", "%Y-%m-%d")
        dob_cols = set(p.get("dob_columns", ["Date of birth"]))
        for col in p.get("date_columns", []):
            v = rec.get(col)
            if not v:
                continue
            rd = read_date(translate_months(v, p.get("_months") or {}), dob=col in dob_cols)
            detail = f" ({rd.note})" if rd.note else ""
            if rd.status == "ok":
                if rd.evidence:
                    ev = self._date_evidence.setdefault(col, {"dmy": 0, "mdy": 0})
                    ev[rd.evidence] += 1
                self._set(rec, col, rd.value.strftime(fmt), "date to ISO" + detail)
                if rd.check:
                    self._problem(rec, col, "warning", f"{DATE_CHECK} {rd.value:%d %B %Y} ({rd.check}). Please check", v)
            elif rd.status == "ambiguous" and order in ("dmy", "mdy"):
                d = rd.readings[0 if order == "dmy" else 1]
                why = "day first" if order == "dmy" else "month first"
                self._set(rec, col, d.strftime(fmt), f"date to ISO ({why}, from profile"
                          + (f"; {rd.note})" if rd.note else ")"))
                if rd.check:
                    self._problem(rec, col, "warning", f"{DATE_CHECK} {d:%d %B %Y} ({rd.check}). Please check", v)
            elif rd.status == "ambiguous":
                self._date_pending.append((rec, col, v, rd))
            else:
                self._problem(rec, col, "error", rd.note, v)

        # Currency written on the amount ("$3m") fills a blank currency column
        for col, ccy_col in (p.get("currency_from_amount") or {}).items():
            v = rec.get(col)
            hint = currency_hint(v) if v else None
            if hint and not rec.get(ccy_col):
                self._set(rec, ccy_col, hint, f"currency taken from {col}")
            elif hint and rec[ccy_col].strip().upper() != hint:
                self._problem(rec, col, "warning",
                              f"Currency on the amount ({hint}) does not match {ccy_col} ({rec[ccy_col]}); "
                              "neither was changed", v)

        # Upper-case codes (gbp -> GBP)
        for col in p.get("upper_case_columns", []):
            if rec.get(col):
                self._set(rec, col, rec[col].upper(), "upper-case code")

        # Countries: UK / U.K. / England -> United Kingdom
        cmap = {fold(k).replace(".", ""): v for k, v in (p.get("country_map") or {}).items()}
        local = p.get("_country_names") or {}
        for col in p.get("country_columns", []):
            v = rec.get(col)
            if v and fold(v).replace(".", "") in cmap:
                self._set(rec, col, cmap[fold(v).replace(".", "")], "country name standardised")
            elif v and fold(v) in local:
                self._set(rec, col, local[fold(v)], "country name translated to English")

        # Yes/No style columns -> true/false
        bcfg = p.get("booleans") or {}
        truthy = {fold(x) for x in bcfg.get("true_values", [])}
        falsy = {fold(x) for x in bcfg.get("false_values", [])}
        neg = {fold(x) for x in bcfg.get("negative_words", [])}
        pos = {fold(x) for x in bcfg.get("positive_words", [])}
        for col in bcfg.get("columns", []):
            v = rec.get(col)
            if v:
                words = set(re.findall(r"[^\W\d_]+", fold(v)))
                if fold(v) in truthy:
                    self._set(rec, col, "true", "yes/no to true/false")
                elif fold(v) in falsy:
                    self._set(rec, col, "false", "yes/no to true/false")
                elif len(words) > 1 and words & neg:
                    # e.g. "NON FORNITO IL CONSENSO PER MARKETING DIRETTO E DI TERZI" (consent not given)
                    self._set(rec, col, "false", "consent text read as no")
                elif len(words) > 1 and words & pos:
                    self._set(rec, col, "true", "consent text read as yes")
                else:
                    rec.setdefault("_problems", []).append((col, "error", "Expected yes/no (true/false)", v))

        # Percentages: "55%" -> 55
        for col in p.get("percent_columns", []):
            if rec.get(col) and rec[col].endswith("%"):
                rec.setdefault("_pct_sign", set()).add(col)
                self._set(rec, col, rec[col].rstrip("% "), "percent sign removed")

        # Numbers. 1,250 / 1.250 (one separator, three digits after it) could be a thousand or a decimal:
        # decided after all rows are read, from cells in the same column that use both separators.
        for col in p.get("numeric_columns", []) + p.get("percent_columns", []):
            v = rec.get(col)
            if not v:
                continue
            loc = number_locale(v)
            if loc:
                ev = self._num_evidence.setdefault(col, {"dot": 0, "comma": 0})
                ev[loc] += 1
            n, status = parse_number_strict(v)
            if status == "ambiguous":
                self._num_pending.append((rec, col, v))
            elif status == "invalid":
                self._problem(rec, col, "error", "Not a number", v)
            else:
                self._set_number(rec, col, n, "number format")

        # Platform formats (from the data model): codes, slugs, lists, months
        cmap_l = {str(k).lower().replace(".", ""): v for k, v in (p.get("country_map") or {}).items()}
        for col in p.get("iso2_columns", []):
            v = rec.get(col)
            if v:
                code = to_iso2(v, cmap_l)
                if code:
                    self._set(rec, col, code, "country to 2-letter code")
                else:
                    rec.setdefault("_problems", []).append((col, "error", "Country not recognised (expected a 2-letter code such as GB)", v))
        for col, scfg in (p.get("slug_columns") or {}).items():
            v = rec.get(col)
            if v:
                lut = {fold(k): val for k, val in (scfg.get("map") or {}).items()}
                new = lut.get(fold(v)) or to_slug(v)
                self._set(rec, col, new, f"{col} to platform key")
                known = scfg.get("known")
                if known and new not in known:
                    rec.setdefault("_problems", []).append(
                        (col, "warning", f"Not a known platform value (known: {', '.join(known)})", new))
        for col, lcfg in (p.get("list_columns") or {}).items():
            v = rec.get(col)
            if v:
                items = [x.strip() for x in re.split(r"[;|,\n/]", v) if x.strip()]
                imap = {fold(k): val for k, val in (lcfg.get("map") or {}).items()}
                items = [imap.get(fold(x), x) for x in items]
                items = list(dict.fromkeys(items))
                self._set(rec, col, lcfg.get("separator", ",").join(items), f"{col} list tidy")
                known = lcfg.get("known")
                bad = [x for x in items if known and x not in known]
                if bad:
                    rec.setdefault("_problems", []).append(
                        (col, "warning", f"Not a known option (known: {', '.join(known)})", ", ".join(bad)))
        for col in p.get("months_columns", []):
            v = rec.get(col)
            if v:
                if "%" in v:
                    rec.setdefault("_problems", []).append(
                        (col, "error", f"{col} is a number of months, not a percent", v))
                    continue
                n = to_months(v)
                if n is None:
                    rec.setdefault("_problems", []).append((col, "error", "Expected a number of months", v))
                else:
                    self._set(rec, col, fmt_number(n), "months")

        # Defaults
        for col, dv in (p.get("default_values") or {}).items():
            if not rec.get(col):
                self._set(rec, col, dv, "default value")

        # Type missing: a company suffix in the name means Company, otherwise Individual
        tcfg = p.get("infer_type")
        if tcfg and not rec.get("Type") and rec.get(name_col):
            markers = tcfg.get("company_markers", [])
            is_co = re.search(r"\b(" + "|".join(map(re.escape, markers)) + r")\b\.?", rec[name_col], re.I)
            self._set(rec, "Type", "Company" if is_co else tcfg.get("otherwise", "Individual"),
                      "Type inferred from name")

        # Name, step 1: tidy tokens; decide if the name is actually unknown
        ncfgn = p.get("names") or {}
        ncol_name = ncfgn.get("column", "Full name")
        raw_name = rec.get(ncol_name) or ""
        if ncfgn.get("fix_case") and (rec.get("Type") or "").lower() != "company":
            raw_name = proper_case(raw_name)
        placeholders = {t.lower() for t in ncfgn.get("placeholder_tokens", [])}
        titles = {fold(t).rstrip(".") for t in ncfgn.get("titles", [])}
        tokens = raw_name.split()
        is_company = (rec.get("Type") or "").lower() == "company"
        if not is_company:
            tokens = [t for t in tokens if t.lower().rstrip(".") not in placeholders]
            # Titles are removed anywhere ("Hana Dr. Hana Novakova"); a one-letter title such as the
            # French "M." only at the start, so a middle initial ("John M Smith") is kept.
            tokens = [t for j, t in enumerate(tokens)
                      if not (fold(t).rstrip(".") in titles and (j == 0 or len(fold(t).rstrip(".")) > 1))]
            deduped = []
            for t in tokens:
                if not deduped or deduped[-1].casefold() != t.casefold():
                    deduped.append(t)
            tokens = deduped
        elif raw_name.lower() in placeholders:
            tokens = []
        clean_name = " ".join(tokens)
        rec["_raw_name"] = clean_name.casefold()
        rec["_name_unknown"] = not clean_name
        if clean_name:
            self._set(rec, ncol_name, clean_name, "name tidy (placeholders, titles, repeats)")
            if not is_company and len(tokens) == 1:
                rec.setdefault("_problems", []).append(
                    (ncol_name, "warning", "Only one name given (surname missing)", clean_name))

        # Lead source
        self._leadsource(rec)

    def _phone_region(self, rec: dict, pcfg: dict) -> str | None:
        """The row's country as a 2-letter region for phone numbers ('UK', 'Italia', 'Regno Unito' ...)."""
        v = rec.get(pcfg.get("region_column", "Country"))
        if not v:
            return None
        v = (self.p.get("_country_names") or {}).get(fold(v), v)
        cmap = {str(k).lower().replace(".", ""): c for k, c in (self.p.get("country_map") or {}).items()}
        return to_iso2(v, cmap)

    def _set_number(self, rec: dict, col: str, n: float, rule: str):
        if n == 0 and col in set(self.p.get("zero_means_blank", [])):
            self._set(rec, col, None, "zero means unknown")
        else:
            self._set(rec, col, fmt_number(n), rule)

    def _resolve_dates(self):
        """Every ambiguous date (04/05/2025) is written as YYYY-MM-DD.

        At least 3 unambiguous dates in the column agreeing on the order, and none disagreeing: that order,
        no warning. Otherwise the order most of the column's dates use, or with no evidence the profile's
        date_default_order (dmy unless set); the cell is changed and a warning names the other reading."""
        fmt = self.p.get("date_output_format", "%Y-%m-%d")
        default_dmy = self.p.get("date_default_order", "dmy") != "mdy"
        for rec, col, v, rd in self._date_pending:
            ev = self._date_evidence.get(col, {"dmy": 0, "mdy": 0})
            dmy, mdy = ev["dmy"], ev["mdy"]
            a, b = rd.readings
            note = f"; {rd.note}" if rd.note else ""
            if (dmy >= 3 and mdy == 0) or (mdy >= 3 and dmy == 0):
                first = dmy > 0
                d = a if first else b
                self._set(rec, col, d.strftime(fmt), f"date to ISO ({'day' if first else 'month'} first, "
                                                     f"order inferred from {max(dmy, mdy)} dates{note})")
                if rd.check:
                    self._problem(rec, col, "warning", f"{DATE_CHECK} {d:%d %B %Y} ({rd.check}). Please check", v)
                continue
            if dmy != mdy:
                first = dmy > mdy
                why = f"most dates in this column put the {'day' if first else 'month'} first ({dmy} day-first, {mdy} month-first)"
            else:
                first = default_dmy
                why = (f"this column has as many day-first as month-first dates ({dmy} each), so the default was used"
                       if dmy else "no date in this column shows the order, so the default was used")
            d, other = (a, b) if first else (b, a)
            self._set(rec, col, d.strftime(fmt), f"date to ISO ({'day' if first else 'month'} first, assumed{note})")
            extra = f"; {rd.check}" if rd.check else ""
            self._problem(rec, col, "warning", f"{DATE_CHECK} {d:%d %B %Y}, {'day' if first else 'month'} first: "
                                               f"{why}{extra}. It could also be {other:%d %B %Y}. Please check", v)
        self._date_pending = []

    def _resolve_numbers(self):
        """1,250 / 1.250: read with the separator style of other cells in the column that have both
        separators (1,250.50 or 1.250,50). No such cells, or both styles: left as it is and flagged."""
        for rec, col, v in self._num_pending:
            ev = self._num_evidence.get(col, {"dot": 0, "comma": 0})
            if bool(ev["dot"]) != bool(ev["comma"]):
                n, _ = parse_number_strict(v, "dot" if ev["dot"] else "comma")
                self._set_number(rec, col, n, "number format (separators read as in other cells of this column)")
                continue
            why = ("this column uses both styles (1,250.50 and 1.250,50)" if ev["dot"] else
                   "no other cell in this column shows which separator is the decimal")
            self._problem(rec, col, "error", f"Number is ambiguous: '{v}' could be a thousand or a decimal; "
                                             f"{why}. Not changed", v)
        self._num_pending = []

    def _allocation_fractions(self, recs: list[dict]):
        """Target allocation written as fractions (0.6, 0.3, 0.1) -> percent (60, 30, 10), only when every value
        is 1 or less and together they make 1. Values all 1 or less that don't make 1 are flagged."""
        alloc = self.p.get("allocation_columns", [])
        for rec in recs:
            cols = [c for c in alloc if rec.get(c)]
            if not cols or rec.get("_pct_sign", set()) & set(cols):
                continue
            vals = [parse_number_strict(rec[c])[0] for c in cols]
            if None in vals or not all(0 <= v <= 1 for v in vals) or not any(vals):
                continue
            if abs(sum(vals) - 1) <= 0.011:
                for c, v in zip(cols, vals):
                    self._set(rec, c, fmt_number(round(v * 100, 6)), "allocation fractions to percent")
            else:
                self._problem(rec, cols[0], "warning",
                              f"Allocation values are all 1 or less but add up to {fmt_number(sum(vals))}: fractions "
                              f"(0.5 = 50%) or very small percents? Not changed ({', '.join(cols)})")

    def _leadsource(self, rec: dict):
        cfg = self.p.get("leadsource")
        if not cfg:
            return
        col, orig_col = cfg["column"], cfg.get("original_column")
        raw = rec.get(col)
        if orig_col:
            rec[orig_col] = raw
        if not raw:
            rec.setdefault("_problems", []).append((col, "warning", "Lead source missing", None))
            return
        lut = {fold(k): v for k, v in cfg.get("map", {}).items()}
        key = fold(raw)
        if key in lut:
            self._set(rec, col, lut[key], "lead source map")
            return
        if llm.enabled():
            # Decided after all rows are read, in one AI call for all distinct unknown values
            self._ls_pending.setdefault(key, {"raw": raw, "recs": []})["recs"].append(rec)
            return
        rec.setdefault("_problems", []).append(
            (col, "error", f"Lead source '{raw}' is not recognised; add it to the profile map", raw))

    def _resolve_leadsources(self):
        """One AI call for every distinct unknown lead source (not one per row)."""
        if not self._ls_pending:
            return
        cfg = self.p["leadsource"]
        col = cfg["column"]
        pend = list(self._ls_pending.values())
        answers = llm.classify_leadsources([x["raw"] for x in pend], cfg.get("allowed", []))
        for x in pend:
            a = answers.get(x["raw"])
            for rec in x["recs"]:
                if a:
                    self._set(rec, col, a["category"], "lead source: AI suggestion")
                    rec.setdefault("_problems", []).append(
                        (col, "warning", f"AI suggested '{a['category']}' for '{x['raw']}' ({a.get('reason', '')}); "
                                         "please confirm", x["raw"]))
                else:
                    rec.setdefault("_problems", []).append(
                        (col, "error", f"Lead source '{x['raw']}' is not recognised; add it to the profile map", x["raw"]))
            if a:
                self.ai_leadsources[x["raw"]] = a["category"]
        self._ls_pending = {}

    # -- step 5: a name that was only a placeholder ("Unknown", "TBC") is left blank and reported by validation
    def _blank_unknown_names(self, recs: list[dict]):
        col = (self.p.get("names") or {}).get("column", "Full name")
        for r in recs:
            if r.get("_name_unknown"):
                self._set(r, col, None, "placeholder text means blank")

    # -- step 4: possible duplicates (never merged)
    def _dedupe_flag(self, recs: list[dict]) -> list[dict]:
        """Never merge, never fill gaps: every row is kept and possible duplicates are grouped and flagged.

        strong = same email (or "shared email, different names" for a possible household)
        medium = same name and same date of birth
        weak   = same name only
        Exact repeats (every cleaned value identical) are flagged too, not removed.
        """
        name_col = (self.p.get("names") or {}).get("column", "Full name")
        buckets: dict[tuple, list[int]] = {}
        for i, r in enumerate(recs):
            vals = tuple(sorted((k, str(v).strip().casefold()) for k, v in r.items()
                                if not k.startswith("_") and not _blank(v)))
            if vals:
                buckets.setdefault(("exact", vals), []).append(i)
            if r.get("Email"):
                buckets.setdefault(("email", r["Email"].strip().casefold()), []).append(i)
            name = None if r.get("_name_unknown") else r.get("_raw_name")
            if name:
                buckets.setdefault(("name", name), []).append(i)
                if r.get("Date of birth"):
                    buckets.setdefault(("name_dob", name, r["Date of birth"]), []).append(i)
        parent = list(range(len(recs)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        rank = {"exact": 0, "email": 1, "name_dob": 2, "name": 3}
        best: dict[int, tuple] = {}
        for key, idx in buckets.items():
            if len(idx) < 2:
                continue
            for i in idx[1:]:
                parent[find(i)] = find(idx[0])
            for i in idx:
                if i not in best or rank[key[0]] < rank[best[i][0]]:
                    best[i] = key
        groups: dict[int, list[int]] = {}
        for i in sorted(best):
            groups.setdefault(find(i), []).append(i)
        for gno, members in enumerate(groups.values(), start=1):
            for i in members:
                r, key = recs[i], best[i]
                kind = key[0]
                named = r.get(name_col) and not r.get("_name_unknown")
                if kind == "exact":
                    col, why = name_col if named else None, "strong: exact repeat, every value identical"
                elif kind == "email":
                    names = {recs[j].get("_raw_name") for j in buckets[key] if recs[j].get("_raw_name")}
                    col = "Email"
                    why = ("strong: shared email, different names (possible household)" if len(names) > 1
                           else "strong: same email")
                elif kind == "name_dob":
                    col, why = name_col, "medium: same name and date of birth"
                else:
                    col, why = name_col, "weak: same name only"
                others = [f"{recs[j]['_source_file']} row {recs[j]['_source_row']}" for j in members if j != i]
                shown = "; ".join(others[:10]) + (f"; and {len(others) - 10} more" if len(others) > 10 else "")
                self._problem(r, col, "warning",
                              f"Possible duplicate (group D{gno}, {why}). Other rows: {shown}. "
                              "Not merged automatically: merge them or keep them separate in the review", r.get(col) if col else None)
        self._flagged_duplicates = len(best)
        return recs

    def _dedupe(self, recs: list[dict]) -> list[dict]:
        return self._dedupe_flag(recs)

    # -- step 6: validation
    def _validate(self, df: pd.DataFrame):
        p = self.p
        # Missing required data is left blank and reported; it only blocks the import
        # if the profile says missing_required: error
        sev = p.get("missing_required", "warning")
        for col in p.get("required_columns", []):
            for i, v in df[col].items():
                if _blank(v):
                    self._issue(i + 1, col, sev, f"Required data missing: {col} (left blank)")
        for col in p.get("recommended_columns", []):
            for i, v in df[col].items():
                if _blank(v):
                    self._issue(i + 1, col, "warning", "Value missing; please fill in if known")
        for col, allowed in (p.get("allowed_values") or {}).items():
            if col in df:
                for i, v in df[col].items():
                    if not _blank(v) and v not in allowed:
                        self._issue(i + 1, col, "error", f"Not an allowed value (allowed: {', '.join(allowed)})", v)
        # Database limits from the data model (would otherwise fail on import).
        # A cell that already has an error from cleaning is not reported twice.
        has_error = {(x.row, x.column) for x in self.issues if x.severity == "error"}
        for col, d in (p.get("_data_model") or {}).items():
            if col not in df:
                continue
            for i, v in df[col].items():
                if _blank(v) or (i + 1, col) in has_error:
                    continue
                v = str(v)
                if d.get("max_length") and len(v.lstrip("'")) > d["max_length"]:
                    self._issue(i + 1, col, "error", f"Too long for the platform (max {d['max_length']} characters)", v)
                num = parse_number(v) if any(k in d for k in ("numeric", "smallint", "min", "max")) else None
                if num is None:
                    continue
                if d.get("numeric"):
                    prec, scale = d["numeric"]
                    if abs(num) >= 10 ** (prec - scale):
                        self._issue(i + 1, col, "error", f"Number too large for the platform (max {prec - scale} digits)", v)
                if d.get("smallint") and (not float(num).is_integer() or not -32768 <= num <= 32767):
                    self._issue(i + 1, col, "error", "Must be a whole number", v)
                if "min" in d and num < d["min"]:
                    self._issue(i + 1, col, "error", f"Must be at least {d['min']}", v)
                if "max" in d and num > d["max"]:
                    self._issue(i + 1, col, "error", f"Must be at most {d['max']}", v)
        alloc = [c for c in p.get("allocation_columns", []) if c in df]
        if alloc:
            for i in df.index:
                vals = [parse_number(str(df.at[i, c])) for c in alloc if not _blank(df.at[i, c])]
                if vals and None not in vals and abs(sum(vals) - 100) > 0.5:
                    self._issue(i + 1, alloc[0], "warning",
                                f"Target allocation adds up to {fmt_number(sum(vals))}%, not 100% ({', '.join(alloc)})")
        ls = p.get("leadsource") or {}
        if ls.get("allowed") and ls.get("column") in df:
            for i, v in df[ls["column"]].items():
                if not _blank(v) and v not in ls["allowed"] and not any(
                        x.row == i + 1 and x.column == ls["column"] for x in self.issues):
                    self._issue(i + 1, ls["column"], "error", "Lead source not in allowed list", v)
        for ecol in ("Email", "Relationship manager email"):
            if ecol in df:
                for i, v in df[ecol].items():
                    if not _blank(v) and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", str(v)):
                        self._issue(i + 1, ecol, "error", "Email address looks invalid", v)
        today = date.today().isoformat()
        if "Date of birth" in df:
            for i, v in df["Date of birth"].items():
                if not _blank(v) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) and v > today:
                    self._issue(i + 1, "Date of birth", "error", "Date of birth is in the future", v)
        if {"Last action", "Date of introduction"} <= set(df.columns):
            for i, (la, di) in enumerate(zip(df["Last action"], df["Date of introduction"])):
                iso = re.compile(r"\d{4}-\d{2}-\d{2}")
                if not _blank(la) and not _blank(di) and iso.fullmatch(la) and iso.fullmatch(di) and la < di:
                    self._issue(i + 1, "Last action", "warning", f"Last action is before date of introduction ({di})", la)

    # -- run everything
    def run(self, files) -> Result:
        self.issues, self.changes, self._empty_files = [], [], []
        raw, mappings = self._load(files)
        if raw.empty:
            raise UploadProblem("Nothing to clean. " + "; ".join(self._empty_files or ["no rows were found"])
                                + ". Upload a file with a header row and at least one row of data.")

        self._map_note_keys(raw, mappings)
        extra_cols: list[str] = []
        recs = []
        for r in raw.to_dict("records"):
            self._clean_row(r, extra_cols)
            recs.append(r)
        self._resolve_leadsources()
        self._resolve_dates()
        self._resolve_numbers()
        self._allocation_fractions(recs)

        n_in = len(recs)
        self._flagged_duplicates = 0
        recs = self._dedupe(recs)
        self._blank_unknown_names(recs)

        # Column order: template, then configured extras, then anything else found
        configured = list(self.p.get("extra_columns_order", []))
        orig_ls = (self.p.get("leadsource") or {}).get("original_column")
        if orig_ls and orig_ls not in configured:
            configured.append(orig_ls)
        unmapped = [c for c in raw.columns if c not in self.template and not c.startswith("_")]
        tail = [c for c in configured] + [c for c in extra_cols + unmapped if c not in configured]
        columns = self.template + [c for c in dict.fromkeys(tail) if c not in self.template]

        out = pd.DataFrame([{c: r.get(c) for c in columns} for r in recs], columns=columns)
        # "Original lead source" only earns its place when some lead source was actually changed
        ls_cfg = self.p.get("leadsource") or {}
        if orig_ls in out and ls_cfg.get("keep_original") == "when_changed" and \
                out[orig_ls].fillna("").equals(out[ls_cfg["column"]].fillna("")):
            out = out.drop(columns=[orig_ls])

        for i, r in enumerate(recs, start=1):
            for col, before, after, rule in r.get("_changes", []):
                self.changes.append(Change(i, col, before, after, rule, tier_for(rule)))
            for col, sev, msg, val in r.get("_problems", []):
                self._issue(i, col, sev, msg, val)

        self._validate(out)
        sev_rank = {"error": 0, "warning": 1, "info": 2}
        self.issues.sort(key=lambda x: (sev_rank.get(x.severity, 3), x.row or 0))

        stats = {
            "rows_in": n_in, "rows_out": len(out),
            "possible_duplicates": self._flagged_duplicates,
            "files": len([k for k in mappings if k != "Notes field"]), "cells_changed": len(self.changes),
            "errors": sum(i.severity == "error" for i in self.issues),
            "warnings": sum(i.severity == "warning" for i in self.issues),
            "template_columns": len(self.template), "extra_columns": len(columns) - len(self.template),
            "ai_enabled": llm.enabled(),
        }
        return Result(out, self.issues, self.changes, mappings, stats, dict(self.ai_leadsources))


def clean_files(files, profile: str = DEFAULT_PROFILE, defaults: dict | None = None) -> Result:
    """defaults: {column: value} chosen for the whole upload; fills blank cells only."""
    return Cleaner(profile, defaults).run(files)
