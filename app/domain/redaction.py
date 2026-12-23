"""Best-effort removal of contact data before a text leaves the application.

Names and street addresses are not detected. Every pattern is written to run in linear time:
possessive quantifiers, bounded repetitions and a left boundary that limits start positions.
"""

import re

# Every symbol allowed before the "@", so that no piece of an address is left behind.
_LOCAL = r"[\w.!#$%&'’*+/=?^`{|}~-]"
_EMAIL = re.compile(rf"(?<!{_LOCAL}){_LOCAL}++@[\w-]++(?:\.[\w-]++)++")

# A URL ends at a space, comma, semicolon, pipe or unpaired bracket, so that the words next
# to it survive. Paired brackets belong to it.
_URL_REST = r"""(?:[^\s<>"(),;|\[\]]++|\([^\s<>"(),;|]*+\)|\[[^\s<>"(),;|\[\]]*+\])*+"""
_EXPLICIT_URL = re.compile(rf"(?<!\w)(?:https?://|www\.){_URL_REST}", re.IGNORECASE)
_HOST = re.compile(r"(?<![\w.-])[\w-]++(?:\.[\w-]++)++")
# What may follow a host: port, path, query or fragment. A final "?" is just punctuation.
_TAIL_START = re.compile(r":\d|/|[?#](?=[\w%&=!/-])")
_TAIL = re.compile(rf"(?::\d{{1,5}})?{_URL_REST}")
# Without a scheme, these endings are a site when a port, path, query or fragment follows...
_TLDS_WITH_TAIL = frozenset({"com", "br", "org", "io", "dev", "net", "me", "app"})
# ...and these even alone. "net" stays out because of names ending in ".NET".
_TLDS_ALONE = frozenset({"com", "br", "org", "io", "dev"})
_PRODUCT_NAMES = frozenset(
    {"socket.io", "draw.io", "fly.io", "java.io", "system.io", "asp.net", "ado.net", "vb.net"}
)
_TRAILING_PUNCTUATION = ".:!?'}"

_FORMATTED_CPF = re.compile(
    r"(?<!\d)(?:\d{3}\.\d{3}\.\d{3}[-. ]?\d{2}|\d{3} ?\d{3} ?\d{3}[- ]\d{2})(?!\d)"
)
_BARE_CPF = re.compile(r"(?<!\d)\d{11}(?!\d)")

_SEP = r"[ \t]{0,2}[.\-–]?[ \t]{0,2}"
_AREA = r"0?[1-9]{2}"
_PHONE = re.compile(
    rf"(?<![\w+])(?:\+?55{_SEP})?"
    rf"(?:(?:\({_AREA}\)|{_AREA}){_SEP}(?:9{_SEP}\d{{4}}|[2-5]\d{{3}}){_SEP}\d{{4}}"
    # Without area code only mobiles count: eight digits alone look like "2019-2024".
    r"|9[-. ]?\d{4}[-. ]?\d{4})(?!\d)"
)
_YEAR_RANGE = re.compile(r"(?<!\d)(?:19|20)\d\d[ \t]{0,2}[.\-–]?[ \t]{0,2}(?:19|20)\d\d$")


def _split_punctuation(found: str) -> tuple[str, str]:
    url = found.rstrip(_TRAILING_PUNCTUATION)
    return url, found[len(url) :]


def _replace_explicit_url(found: re.Match[str]) -> str:
    return "[URL]" + _split_punctuation(found[0])[1]


def _redact_bare_urls(text: str) -> str:
    # Not a plain sub(): a rejected host must not consume its path, which may hold a real URL,
    # as in "Node.js/github.com/someone".
    pieces: list[str] = []
    copied = 0
    for host in _HOST.finditer(text):
        if host.start() < copied:
            continue
        name = host[0].lower()
        has_tail = _TAIL_START.match(text, host.end()) is not None
        tlds = _TLDS_WITH_TAIL if has_tail else _TLDS_ALONE
        if name in _PRODUCT_NAMES or name.rsplit(".", 1)[-1] not in tlds:
            continue
        end = host.end()
        if has_tail:
            tail = _TAIL.match(text, end)
            assert tail is not None  # every part of the pattern is optional
            end += len(_split_punctuation(tail[0])[0])
        pieces += (text[copied : host.start()], "[URL]")
        copied = end
    pieces.append(text[copied:])
    return "".join(pieces)


def _replace_phone(found: re.Match[str]) -> str:
    # "11 2019-2024" is a number followed by a period of years, not a landline.
    # "+55" or an area code in brackets leaves no doubt.
    unambiguous = found[0].startswith("+") or "(" in found[0]
    if not unambiguous and _YEAR_RANGE.search(found[0]):
        return found[0]
    return "[PHONE]"


def redact_contacts(text: str) -> str:
    """Replace e-mail, URL, CPF and Brazilian phone numbers with markers."""
    text = _EMAIL.sub("[EMAIL]", text)
    text = _EXPLICIT_URL.sub(_replace_explicit_url, text)
    text = _redact_bare_urls(text)
    text = _FORMATTED_CPF.sub("[CPF]", text)
    text = _PHONE.sub(_replace_phone, text)
    return _BARE_CPF.sub("[CPF]", text)
