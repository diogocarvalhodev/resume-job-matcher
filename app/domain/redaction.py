"""Best-effort removal of contact data before a text leaves the application.

Names and street addresses are not detected. Every pattern is written to run in linear time:
possessive quantifiers, bounded repetitions and a left boundary that limits start positions.
"""

import re

# Every symbol allowed before the "@", so that no piece of an address is left behind.
_LOCAL = r"[\w.!#$%&'’*+/=?^`{|}~-]"
_EMAIL = re.compile(rf"(?<!{_LOCAL}){_LOCAL}++@[\w-]++(?:\.[\w-]++)++")

_EXPLICIT_URL = re.compile(r"(?<!\w)(?:https?://|www\.)[^\s<>\"]++", re.IGNORECASE)
_BARE_URL = re.compile(r"(?<![\w.-])[\w-]++(?:\.[\w-]++)++(?:/[^\s<>\"]*+)?")
# Without a scheme, these endings are treated as a site only when a path follows...
_TLDS_WITH_PATH = frozenset({"com", "br", "org", "io", "dev", "me", "app"})
# ...and these even alone. "io" and "net" stay out because of "Socket.IO" and "ASP.NET".
_TLDS_ALONE = frozenset({"com", "br", "org"})
_PRODUCT_NAMES = frozenset({"socket.io"})
_TRAILING_PUNCTUATION = ".,;:!?)]}'"

_FORMATTED_CPF = re.compile(
    r"(?<!\d)(?:\d{3}\.\d{3}\.\d{3}[-. ]?\d{2}|\d{3} ?\d{3} ?\d{3}-\d{2})(?!\d)"
)
_BARE_CPF = re.compile(r"(?<!\d)\d{11}(?!\d)")

_SEP = r"[ \t]{0,2}[.\-–]?[ \t]{0,2}"
_AREA = r"0?[1-9]{2}"
_PHONE = re.compile(
    rf"(?<![\w+])(?:\+?55{_SEP})?"
    rf"(?:(?:\({_AREA}\)|{_AREA}){_SEP}(?:9{_SEP}\d{{4}}|[2-5]\d{{3}}){_SEP}\d{{4}}"
    # Without area code only mobiles count: eight digits alone look like "2019-2024".
    r"|9\d{4}[-. ]?\d{4})(?!\d)"
)
_YEAR_RANGE = re.compile(r"(?:19|20)\d\d[ \t]{0,2}[.\-–]?[ \t]{0,2}(?:19|20)\d\d$")


def _split_punctuation(found: str) -> tuple[str, str]:
    url = found.rstrip(_TRAILING_PUNCTUATION)
    return url, found[len(url) :]


def _replace_explicit_url(found: re.Match[str]) -> str:
    return "[URL]" + _split_punctuation(found[0])[1]


def _replace_bare_url(found: re.Match[str]) -> str:
    url, punctuation = _split_punctuation(found[0])
    host, slash, _ = url.partition("/")
    tlds = _TLDS_WITH_PATH if slash else _TLDS_ALONE
    if host.lower() in _PRODUCT_NAMES or host.rsplit(".", 1)[-1].lower() not in tlds:
        return found[0]
    return "[URL]" + punctuation


def _replace_phone(found: re.Match[str]) -> str:
    # "11 2019-2024" is a number followed by a period of years, not a landline.
    if not found[0].startswith(("+", "(")) and _YEAR_RANGE.search(found[0]):
        return found[0]
    return "[PHONE]"


def redact_contacts(text: str) -> str:
    """Replace e-mail, URL, CPF and Brazilian phone numbers with markers."""
    text = _EMAIL.sub("[EMAIL]", text)
    text = _EXPLICIT_URL.sub(_replace_explicit_url, text)
    text = _BARE_URL.sub(_replace_bare_url, text)
    text = _FORMATTED_CPF.sub("[CPF]", text)
    text = _PHONE.sub(_replace_phone, text)
    return _BARE_CPF.sub("[CPF]", text)
