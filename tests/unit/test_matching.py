import unicodedata
from time import perf_counter

import pytest

from app.domain.matching import MatchResult, extract_terms, match, normalize
from app.domain.vocabulary import VOCABULARY, VOCABULARY_VERSION


def test_vocabulary_is_versioned_and_has_expected_size() -> None:
    assert VOCABULARY_VERSION
    assert 60 <= len(VOCABULARY) <= 120


def test_every_form_is_normalized_and_points_to_one_term() -> None:
    forms = [form for term_forms in VOCABULARY.values() for form in term_forms]

    assert all(form == normalize(form) for form in forms)
    assert len(forms) == len(set(forms))


@pytest.mark.parametrize(("term", "forms"), VOCABULARY.items())
def test_every_form_is_recognized(term: str, forms: tuple[str, ...]) -> None:
    for form in forms:
        assert term in extract_terms(f"Experiência com {form.upper()}, entre outros.")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("JavaScript", ("JavaScript",)),
        ("Java e JavaScript", ("Java", "JavaScript")),
        ("C++, C# e .NET", ("C++", "C#", ".NET")),
        ("C++17", ("C++",)),
        ("ASP.NET", (".NET",)),
        ("Node.js.", ("Node.js",)),
        ("PostgreSQL e NoSQL", ("PostgreSQL", "NoSQL")),
        ("MICROSSERVIÇOS e testes\n  unitários", ("Microservices", "Unit Testing")),
        ("k8s, postgres", ("PostgreSQL", "Kubernetes")),
    ],
)
def test_boundaries_case_and_accents(text: str, expected: tuple[str, ...]) -> None:
    assert extract_terms(text) == expected


@pytest.mark.parametrize(
    "text",
    ["go to market", "R$ 10", "nota C", "the rest", "you excel", "javas", "example.net"],
)
def test_ambiguous_or_partial_words_are_ignored(text: str) -> None:
    assert extract_terms(text) == ()


def test_order_is_stable_and_without_repetition() -> None:
    assert extract_terms("Docker, python, DOCKER, Python") == ("Python", "Docker")
    assert extract_terms("Python e Docker") == ("Python", "Docker")


def test_match_splits_job_terms() -> None:
    result = match("Python e Linux", "Python, Docker e Redis")

    assert result == MatchResult(33, ("Python",), ("Redis", "Docker"))


def test_score_rounds_halves_up() -> None:
    job = "Python Java PHP Ruby Kotlin Scala Docker Linux"

    assert match("Python", job).score == 13


def test_score_bounds() -> None:
    assert match("", "Python").score == 0
    assert match("Python", "Python").score == 100


def test_score_is_null_without_recognized_job_terms() -> None:
    assert match("Python", "Vaga para pessoa comunicativa") == MatchResult(None, (), ())


@pytest.mark.parametrize("chunk", ["a", "c+", ".net", "api ", "\u0301", "\u00e9", "\ufdfa"])
def test_long_adversarial_text_is_fast(chunk: str) -> None:
    text = (chunk * 20_000)[:20_000]

    started = perf_counter()
    extract_terms(text)

    # Takes about a tenth of a second; the margin absorbs slow machines.
    assert perf_counter() - started < 1


def test_out_of_order_combining_marks_have_bounded_normalization_work(monkeypatch) -> None:
    text = "\u00c1" + "\u0301" * 10_000 + "\u0316" * 9_999
    real_normalize = unicodedata.normalize
    lengths = []

    def measure(form: str, value: str) -> str:
        lengths.append(len(value))
        return real_normalize(form, value)

    monkeypatch.setattr(unicodedata, "normalize", measure)

    assert len(text) == 20_000
    assert normalize(text) == "a"
    # No call can sort a long sequence of combining marks while holding the GIL.
    assert max(lengths) == 1
    assert sum(lengths) == len(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("C++17 e C++ 20", ("C++",)),
        ("C#12", ("C#",)),
        (".NET8", (".NET",)),
        (".NET 8.0", (".NET",)),
        ("NodeJS20", ("Node.js",)),
        ("Java17", ("Java",)),
        ("C++/C#.", ("C++", "C#")),
    ],
)
def test_versions_glued_to_the_name(text: str, expected: tuple[str, ...]) -> None:
    assert extract_terms(text) == expected


@pytest.mark.parametrize("text", ["C#sharp", "C#developer", "C++++", "C++abc", "C++123", "C##"])
def test_symbol_names_respect_the_right_boundary(text: str) -> None:
    assert extract_terms(text) == ()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Postgres", ("PostgreSQL",)),
        ("k8s", ("Kubernetes",)),
        ("Golang", ("Go",)),
        ("csharp", ("C#",)),
        ("dotnet", (".NET",)),
        ("DRF", ("Django REST Framework",)),
        ("RESTful", ("REST",)),
        ("AWS Lambda", ("AWS", "AWS Lambda")),
        ("GitHub Actions", ("GitHub", "GitHub Actions")),
        ("React to feedback", ("React",)),
        ("Rust, Celery, pandas, Oracle e Vue", ("Rust", "Vue.js", "Celery", "Pandas", "Oracle")),
    ],
)
def test_critical_aliases_give_exactly_these_terms(text: str, expected: tuple[str, ...]) -> None:
    assert extract_terms(text) == expected
