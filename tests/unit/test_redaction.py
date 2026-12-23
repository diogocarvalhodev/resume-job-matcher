from time import perf_counter

import pytest

from app.domain.redaction import redact_contacts


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pessoa@example.com", "[EMAIL]"),
        ("E-mail: nome.sobrenome+cv@mail.example.com.br.", "E-mail: [EMAIL]."),
        ("o'perfil@example.com", "[EMAIL]"),
        ("pessoa!cv@example.com", "[EMAIL]"),
        ("a#b$c&d*e/f=g?h^i`j{k|l}m~n@example.com", "[EMAIL]"),
        ("mailto:pessoa@example.com,Python", "mailto:[EMAIL],Python"),
        ("(11) 90000-0000", "[PHONE]"),
        ("+55 11 90000-0000", "[PHONE]"),
        ("+5511900000000", "[PHONE]"),
        ("11 9 0000 0000", "[PHONE]"),
        ("11900000000", "[PHONE]"),
        ("90000-0000", "[PHONE]"),
        ("9 0000-0000", "[PHONE]"),
        ("92019-2024", "[PHONE]"),
        ("55 (11) 2019-2024", "[PHONE]"),
        ("CPF 000 000 000 00", "CPF [CPF]"),
        ("(11) 3000-0000", "[PHONE]"),
        ("11 3000-0000", "[PHONE]"),
        ("CPF 000.000.000-00.", "CPF [CPF]."),
        ("000000000-00", "[CPF]"),
        ("00000000000", "[CPF]"),
        ("Veja https://example.com/perfil?a=1.", "Veja [URL]."),
        ("(www.example.com)", "([URL])"),
        ("linkedin.com/in/pessoa-exemplo", "[URL]"),
        ("github.com/exemplo, pessoa.dev/cv", "[URL], [URL]"),
        ("example.com.br", "[URL]"),
        ("example.net/cv", "[URL]"),
        ("example.net:8080", "[URL]"),
        ("example.net?user=pessoa", "[URL]"),
        ("example.dev e example.io.", "[URL] e [URL]."),
        ("example.com:443/pessoa", "[URL]"),
        ("github.com?user=pessoa", "[URL]"),
        ("example.com#perfil", "[URL]"),
        ("Node.js/github.com/perfil", "Node.js/[URL]"),
        ("Socket.IO/github.com/perfil", "Socket.IO/[URL]"),
        ("(https://example.com),Python 3.12", "([URL]),Python 3.12"),
        ("www.example.com,Node.js", "[URL],Node.js"),
        ("example.com/cv,CI/CD", "[URL],CI/CD"),
        ("https://example.com/cv;Java|www.example.com|SQL", "[URL];Java|[URL]|SQL"),
        ("[https://example.com/a_(b)?x[]=1#c]", "[[URL]]"),
    ],
)
def test_contacts_become_markers(text: str, expected: str) -> None:
    assert redact_contacts(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Python 3.12",
        "2019-2024",
        "2019 - 2024",
        "Nível 9 2019-2024",
        "55 2019-2024",
        "Java 11 2019-2024",
        "01/2019 a 12/2024",
        "CI/CD",
        "Node.js, Vue.js, ASP.NET, Socket.IO e .NET",
        "ASP.NET/C#",
        "Socket.IO/WebSocket",
        "Draw.io, Fly.io, java.io e System.IO",
        "VB.NET e ADO.NET",
        "Já usou algo.net?",
        "Atendi 1500 pedidos e R$ 2.000.000,00",
        "IPv4 192.0.2.1",
    ],
)
def test_other_text_is_kept(text: str) -> None:
    assert redact_contacts(text) == text


@pytest.mark.parametrize(
    "chunk",
    [
        "a",
        "a.",
        "a-",
        "a@",
        "a'",
        "a!",
        "@a.",
        "a.a@",
        "www.",
        "http://",
        "a.com/",
        "1",
        "1 ",
        "(11) ",
        "+55 ",
    ]
    + ["000.", "11 9", " \t-", "a.com/", "a.xx/", "a.net:1", "www.(", "https://(a)"],
)
def test_long_adversarial_text_is_fast(chunk: str) -> None:
    text = (chunk * 20_000)[:20_000]

    started = perf_counter()
    redact_contacts(text)

    # Linear patterns take milliseconds; catastrophic backtracking takes far longer than this.
    assert perf_counter() - started < 1
