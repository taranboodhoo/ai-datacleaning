"""Map incoming column headers onto the WealthAI template."""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field

from . import llm


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _norm(s: str) -> str:
    """Header key: lower-case, accents removed, only letters and digits ('Prénom' -> 'prenom')."""
    return re.sub(r"[^a-z0-9]", "", _strip_accents(str(s).lower()))


@dataclass
class ColumnMapping:
    source: str
    target: str | None      # None -> kept as an extra column under its own name
    method: str             # exact | alias | fuzzy | llm | extra
    confidence: float

    def as_dict(self):
        return {"source": self.source, "target": self.target or f"(extra) {self.source}",
                "method": self.method, "confidence": round(self.confidence, 2)}


@dataclass
class MappingResult:
    mappings: list[ColumnMapping] = field(default_factory=list)

    def rename_dict(self) -> dict[str, str]:
        return {m.source: m.target for m in self.mappings if m.target}

    def extras(self) -> list[str]:
        return [m.source for m in self.mappings if m.target is None]


def map_columns(headers: list[str], template_cols: list[str], profile: dict,
                samples: dict[str, list[str]] | None = None, ai_cache: dict | None = None) -> MappingResult:
    """ai_cache: {normalised header: AI suggestion or None}, shared across the files of one upload so a header
    that appears in several files is asked about once."""
    aliases = {_norm(k): v for k, v in (profile.get("column_aliases") or {}).items()}
    tmpl_norm = {_norm(c): c for c in template_cols}
    threshold = float(profile.get("fuzzy_match_threshold", 0.88))
    used: set[str] = set()
    result = MappingResult()
    unresolved: list[str] = []

    for h in headers:
        n = _norm(h)
        if n in tmpl_norm and tmpl_norm[n] not in used:
            m = ColumnMapping(h, tmpl_norm[n], "exact", 1.0)
        elif n in aliases and aliases[n] not in used:
            m = ColumnMapping(h, aliases[n], "alias", 1.0)
        else:
            best, score = None, 0.0
            for tn, tc in tmpl_norm.items():
                if tc in used:
                    continue
                r = difflib.SequenceMatcher(None, n, tn).ratio()
                if r > score:
                    best, score = tc, r
            if best and score >= threshold:
                m = ColumnMapping(h, best, "fuzzy", score)
            else:
                unresolved.append(h)
                continue
        used.add(m.target)
        result.mappings.append(m)

    # Ask the LLM only about headers the rules could not place. It sees the
    # header names and a few masked sample values, never whole records.
    if unresolved and llm.enabled():
        free_targets = [c for c in template_cols if c not in used]
        cache = ai_cache if ai_cache is not None else {}
        ask = [h for h in unresolved if _norm(h) not in cache]
        if ask:
            meanings = {c: d.get("meaning", "") for c, d in (profile.get("_data_model") or {}).items()}
            answers = llm.suggest_column_mapping(ask, free_targets, samples or {}, meanings)
            for h in ask:
                cache[_norm(h)] = answers.get(h)
        for h in list(unresolved):
            s = cache.get(_norm(h))
            if s and s.get("target") in free_targets and s["target"] not in used \
                    and float(s.get("confidence", 0)) >= 0.8:
                result.mappings.append(ColumnMapping(h, s["target"], "llm", float(s["confidence"])))
                used.add(s["target"])
                unresolved.remove(h)

    for h in unresolved:
        result.mappings.append(ColumnMapping(h, None, "extra", 0.0))
    return result