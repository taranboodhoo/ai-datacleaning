"""How sure the engine is about each kind of change.

auto   the rule is unambiguous: the cell is changed and the change is logged
blank  the cell is emptied on purpose (a placeholder or a zero that means "not known")
flag   the engine cannot tell what was meant: the cell is NOT changed; an issue explains why

Flagged cells never appear in the Changes sheet; they appear in Issues. So every change written to the
Changes sheet is "auto" or "blank", and RULE_TIERS covers every rule name Cleaner._set can log.
"""
from __future__ import annotations

from typing import Literal

Tier = Literal["auto", "flag", "blank"]

RULE_TIERS: dict[str, Tier] = {
    # emptied on purpose
    "placeholder text means blank": "blank",
    "zero means unknown": "blank",
    # unambiguous fixes
    "upload default": "auto",
    "email tidy": "auto",
    "phone to international format (country from prefix)": "auto",
    "phone to international format (country from Country column)": "auto",
    "parsed from Notes": "auto",
    "Notes split into columns": "auto",
    "date to ISO": "auto",
    "upper-case code": "auto",
    "country name standardised": "auto",
    "country name translated to English": "auto",
    "yes/no to true/false": "auto",
    "consent text read as no": "auto",
    "consent text read as yes": "auto",
    "percent sign removed": "auto",
    "number format": "auto",
    "number format (separators read as in other cells of this column)": "auto",
    "allocation fractions to percent": "auto",
    "country to 2-letter code": "auto",
    "months": "auto",
    "default value": "auto",
    "Type inferred from name": "auto",
    "name tidy (placeholders, titles, repeats)": "auto",
    "lead source map": "auto",
    "lead source: AI suggestion": "auto",       # applied, and also raised as a warning to confirm
    # made by a person in the portal
    "edited in portal": "auto",
    "filled in portal": "auto",
}

# Rule names that carry a column name or a detail; matched by their fixed part
_PREFIXES: list[tuple[str, Tier]] = [
    ("date to ISO (", "auto"),                 # (two-digit year read as 1972), (day first, order inferred from N dates) ...
    ("standardised ", "auto"),                 # standardised Type
    ("currency taken from ", "auto"),          # currency taken from Est. AUM
    ("moved from column ", "auto"),
    ("merged from duplicate row ", "auto"),    # portal: a duplicate group merged into one row            # portal: extra column moved into a template column
]
_SUFFIXES: list[tuple[str, Tier]] = [
    (" to platform key", "auto"),              # Tax bracket to platform key
    (" list tidy", "auto"),                    # Service types list tidy
]


def tier_for(rule: str) -> Tier:
    if rule in RULE_TIERS:
        return RULE_TIERS[rule]
    for pre, tier in _PREFIXES:
        if rule.startswith(pre):
            return tier
    for suf, tier in _SUFFIXES:
        if rule.endswith(suf):
            return tier
    return "auto"
