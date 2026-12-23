"""Term extraction and score, computed without the LLM."""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from app.domain.vocabulary import VOCABULARY


def normalize(text: str) -> str:
    """Lower case, no accents, single spaces."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(plain.casefold().split())


def _pattern(forms: Iterable[str]) -> re.Pattern[str]:
    # A form ending in a symbol ("c++", "c#") needs no right boundary, so "C++17" counts.
    alternatives = (re.escape(form) + (r"(?!\w)" if form[-1].isalnum() else "") for form in forms)
    return re.compile(rf"(?<!\w)(?:{'|'.join(alternatives)})")


_PATTERNS = {term: _pattern(forms) for term, forms in VOCABULARY.items()}


def extract_terms(text: str) -> tuple[str, ...]:
    """Canonical terms found in the text, once each, in vocabulary order."""
    normalized = normalize(text)
    return tuple(term for term, pattern in _PATTERNS.items() if pattern.search(normalized))


@dataclass(frozen=True)
class MatchResult:
    score: int | None
    matched_terms: tuple[str, ...]
    missing_terms: tuple[str, ...]


def match(resume_text: str, job_text: str) -> MatchResult:
    job_terms = extract_terms(job_text)
    resume_terms = set(extract_terms(resume_text))
    matched = tuple(term for term in job_terms if term in resume_terms)
    missing = tuple(term for term in job_terms if term not in resume_terms)
    total = len(job_terms)
    # Integer arithmetic rounds halves up; round() would turn 12.5 into 12.
    score = (200 * len(matched) + total) // (2 * total) if total else None
    return MatchResult(score, matched, missing)
