"""Every company listed on NSE - the directory behind verifying any listed
company on demand, not only the sector dashboards' companies.

The list is NSE's equity master (EQUITY_L.csv: symbol, company name). A copy
ships in sample_data/ so offline mode and tests work; the live copy is cached
in data/ and refreshed weekly.

Matching a name in free text, longest phrase first:
  * a company's full name ("Reliance Industries", "One 97 Communications");
  * the start of a name ("Sun Pharma" -> Sun Pharmaceutical Industries). When
    several companies start that way ("Reliance", "Tata"), the match is
    ambiguous and the caller asks which one is meant - never a guess;
  * the NSE symbol, written in capitals ("IRCTC", "RELIANCE"). Lower-case
    symbols are ignored because many are ordinary words (TOTAL, GLOBAL, STAR);
  * a few well-known former or brand names (Zomato -> ETERNAL).
"""
from __future__ import annotations

import csv
import io
import logging
import re
import threading
import time
from dataclasses import dataclass, field

from app.config import BASE_DIR, get_settings
from app.schemas.industry import IndustryCompanyRef

logger = logging.getLogger(__name__)

LIST_URL = "https://nsearchives.nseindia.in/content/equities/EQUITY_L.csv"
BUNDLED = BASE_DIR / "sample_data" / "nse_listed_companies.csv"
CACHED = BASE_DIR / "data" / "nse_listed_companies.csv"
MAX_AGE_S = 7 * 24 * 3600
MAX_OPTIONS = 8

# Brand or former names people still use, which the exchange list doesn't carry.
ALIASES = {
    "zomato": "ETERNAL", "paytm": "PAYTM", "nykaa": "NYKAA", "irctc": "IRCTC", "lic": "LICI",
    "life insurance corporation": "LICI", "sbi": "SBIN", "hul": "HINDUNILVR", "l&t": "LT", "larsen": "LT",
    "ril": "RELIANCE", "ongc": "ONGC", "ntpc": "NTPC", "bhel": "BHEL", "gail": "GAIL", "hal": "HAL",
    "bel": "BEL", "iocl": "IOC", "indian oil": "IOC", "bpcl": "BPCL", "hpcl": "HINDPETRO", "coal india": "COALINDIA",
    "policybazaar": "POLICYBZR", "pb fintech": "POLICYBZR", "delhivery": "DELHIVERY", "swiggy": "SWIGGY",
    "jio financial": "JIOFIN", "dmart": "DMART", "avenue supermarts": "DMART", "hdfc amc": "HDFCAMC",
    "sun pharma": "SUNPHARMA", "bajaj finserv": "BAJAJFINSV", "kotak": "KOTAKBANK", "kotak bank": "KOTAKBANK",
}

# Words a claim uses that also begin company names ("Total ...", "India ...").
# A name start made of one of these alone is too weak to count as a company.
_COMMON = set("""
a an and the of in on for to by at as is was were be has had have its it this that with from than more less about over under
revenue revenues sales income profit profits loss earnings eps margin margins growth grew rose fell up down quarter quarterly
year annual yearly total net gross operating crore crores lakh rupees rs inr usd dollar dollars billion million percent
s q1 q2 q3 q4 fy h1 h2 yoy qoq said says reported posted recorded saw consolidated standalone company companies firm stock share shares
india indian bharat national state new first global united general international standard capital
power steel bank finance financial gold silver star prime value best good great high time trend data asia
""".split())
# Common words that, capitalised after a name, are part of that name.
_NAME_WORDS = {"bank", "finance", "financial", "power", "steel", "india", "indian", "capital", "gold", "global",
               "international", "national", "united", "general", "standard", "star", "prime", "asia", "inds", "co", "corp"}
# Capitalised abbreviations in claims that are not meant as NSE symbols.
_NOT_SYMBOLS = {"EPS", "PAT", "PBT", "EBITDA", "EBIT", "YOY", "QOQ", "INR", "USD", "FY", "TTM", "NII", "NPA", "GNPA",
                "NNPA", "CAGR", "GDP", "RBI", "SEBI", "NSE", "BSE", "IPO", "CEO", "CFO", "MD", "AGM", "OPM", "ROE", "ROCE"}

_SYNONYMS = {
    "pharmaceuticals": "pharma", "pharmaceutical": "pharma", "laboratories": "labs", "laboratory": "labs",
    "technologies": "tech", "technology": "tech", "corporation": "corp", "company": "co", "industries": "inds",
    "industry": "inds", "international": "intl", "limited": "", "ltd": "", "pvt": "", "private": "",
}


def _norm(text: str) -> str:
    text = text.lower().replace("&", " and ")
    text = re.sub(r"[^\w\s]", " ", text)
    words = [_SYNONYMS.get(w, w) for w in text.split()]
    words = [w for w in words if w]
    if len(words) > 1 and words[0] == "the":  # "The Federal Bank" is "Federal Bank"
        words = words[1:]
    return " ".join(words)


def _pretty(name: str) -> str:
    name = name.strip()
    if name.isupper():
        name = name.title()
    return re.sub(r"\s+(Limited|Ltd\.?)$", "", name, flags=re.I).strip()


@dataclass
class Listed:
    symbol: str
    name: str  # as the exchange lists it, minus "Limited"
    core: str  # normalised name used for matching

    def ref(self) -> IndustryCompanyRef:
        return IndustryCompanyRef(name=self.name, short_name=self.name, symbol=f"{self.symbol}.NS", nse=self.symbol,
                                  tier="NSE-listed", aliases=[])


@dataclass
class Directory:
    companies: dict[str, Listed]
    by_core: dict[str, str] = field(default_factory=dict)  # full normalised name -> symbol
    by_prefix: dict[str, list[str]] = field(default_factory=dict)  # normalised name start -> symbols

    def __post_init__(self) -> None:
        for c in self.companies.values():
            self.by_core.setdefault(c.core, c.symbol)
            words = c.core.split()
            for n in range(1, len(words)):
                self.by_prefix.setdefault(" ".join(words[:n]), []).append(c.symbol)


@dataclass
class Mention:
    """A company named in a claim: one symbol, or several when the name is ambiguous."""
    phrase: str
    symbols: list[str]
    start: int = 0
    end: int = 0

    @property
    def ambiguous(self) -> bool:
        return len(self.symbols) > 1


_lock = threading.Lock()
_cache: tuple[float, Directory] | None = None


def _parse(text: str) -> dict[str, Listed]:
    out: dict[str, Listed] = {}
    for row in csv.DictReader(io.StringIO(text)):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        sym, name = row.get("SYMBOL"), row.get("NAME OF COMPANY")
        if sym and name:
            out[sym] = Listed(symbol=sym, name=_pretty(name), core=_norm(name))
    return out


def _download() -> str | None:
    if get_settings().effective_demo_mode:
        return None
    try:
        from app.industry.nse import _get

        text = _get(LIST_URL).text
        if "SYMBOL" not in text[:200]:
            return None
        CACHED.parent.mkdir(parents=True, exist_ok=True)
        CACHED.write_text(text, encoding="utf-8")
        return text
    except Exception as exc:  # noqa: BLE001 - fall back to the stored copy
        logger.warning("Couldn't refresh the NSE company list (%s); using the stored copy.", exc)
        return None


def directory() -> Directory:
    """The company directory, refreshed from NSE at most once a week."""
    global _cache
    with _lock:
        if _cache and time.time() - _cache[0] < MAX_AGE_S:
            return _cache[1]
        text = None
        if CACHED.exists() and time.time() - CACHED.stat().st_mtime < MAX_AGE_S:
            text = CACHED.read_text(encoding="utf-8")
        text = text or _download()
        if not text:
            source = CACHED if CACHED.exists() else BUNDLED
            text = source.read_text(encoding="utf-8") if source.exists() else ""
        _cache = (time.time(), Directory(_parse(text)))
        return _cache[1]


def lookup(text: str | None) -> Listed | None:
    """An exact NSE symbol, alias or full company name."""
    if not text or not text.strip():
        return None
    d = directory()
    raw = text.strip().removesuffix(".NS").removesuffix(".ns")
    if raw.upper() in d.companies:
        return d.companies[raw.upper()]
    key = _norm(raw)
    sym = ALIASES.get(raw.lower()) or ALIASES.get(key) or d.by_core.get(key)
    if sym in d.companies:
        return d.companies[sym]
    # The start of exactly one company's name, typed on its own ("Titan").
    # It must be the whole input: "Acme Widgets" is not Acme Solar Holdings.
    mentions = find_mentions(raw)
    if len(mentions) == 1 and not mentions[0].ambiguous and _norm(mentions[0].phrase) == key:
        return d.companies.get(mentions[0].symbols[0])
    return None


def find_mentions(text: str) -> list[Mention]:
    """Companies named in free text, in order of appearance. A name shared by
    several companies comes back as one ambiguous mention."""
    d = directory()
    # Words, without possessives ("Reliance's") or trailing full stops.
    tokens = []
    for m in re.finditer(r"[A-Za-z0-9&.\-]+", text):
        word = m.group(0).rstrip(".-")
        if word:
            tokens.append((word, m.start(), m.start() + len(word)))
    found: list[tuple[int, Mention]] = []
    used = [False] * len(tokens)

    def phrase(i: int, j: int) -> str:
        return _norm(" ".join(t[0] for t in tokens[i:j]))

    for n in range(min(8, len(tokens)), 0, -1):
        for i in range(0, len(tokens) - n + 1):
            if any(used[i:i + n]):
                continue
            key = phrase(i, i + n)
            if not key:
                continue
            original = text[tokens[i][1]:tokens[i + n - 1][2]]
            symbols: list[str] = []
            alias = ALIASES.get(original.lower()) or ALIASES.get(key)
            if alias and alias in d.companies:
                symbols = [alias]
            elif key in d.by_core and (n > 1 or key not in _COMMON):
                symbols = [d.by_core[key]]
            elif n == 1 and original.isupper() and original in d.companies and original not in _NOT_SYMBOLS:
                symbols = [original]
            elif key in d.by_prefix and not (n == 1 and (key in _COMMON or len(key) < 4)) and not all(
                    w in _COMMON for w in key.split()):
                # "Acme Widgets": the next word carries on a name VeriFi doesn't
                # know, so "Acme" alone must not be read as Acme Solar.
                # A capitalised word that isn't claim vocabulary continues the
                # name ("Acme Widgets", "Federal Bank"); "Reliance did" doesn't.
                nxt_raw = tokens[i + n][0] if i + n < len(tokens) else ""
                nxt = _norm(nxt_raw)
                if nxt_raw[:1].isupper() and nxt.isalpha() and (nxt not in _COMMON or nxt in _NAME_WORDS):
                    continue
                cands = d.by_prefix[key]
                # Closest names first: fewest words beyond the phrase typed.
                symbols = sorted(cands, key=lambda s: (len(d.companies[s].core.split()), d.companies[s].name))[:MAX_OPTIONS]
            if symbols:
                found.append((tokens[i][1], Mention(phrase=original, symbols=symbols,
                                                    start=tokens[i][1], end=tokens[i + n - 1][2])))
                for k in range(i, i + n):
                    used[k] = True
    found.sort(key=lambda x: x[0])
    return [m for _, m in found]


def get(symbol: str) -> Listed | None:
    return directory().companies.get((symbol or "").upper())


def count() -> int:
    return len(directory().companies)
