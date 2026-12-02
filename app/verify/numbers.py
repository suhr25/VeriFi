"""Deterministic decimal arithmetic, unit conversion and rounding for claim checks.

Rounding rules (shown to the user on every result):

* All arithmetic uses ``decimal.Decimal`` at 34 significant digits; floats are
  never used for a comparison.
* A stated figure is checked at the precision it was stated in. "10%" is
  supported when the computed change rounds (half-up) to 10 at 0 decimals,
  i.e. lies in [9.5, 10.5). "₹7,769 crore" is supported when the source value,
  converted to crore, rounds to 7,769.
* "About / around / roughly / nearly / approximately / ~ X" allows one unit
  of the last stated digit either side: "about 10%" accepts 9% to 11%.
* "Over / more than / above X" needs computed > X; "at least X" needs >= X;
  "under / less than / below X" needs < X; "at most X" needs <= X.
* If the filing states a value less precisely than the claim (an XBRL
  ``decimals`` attribute coarser than the claim's last digit), the check is
  done at the filing's precision and that is said explicitly.
* Growth is (current - prior) / prior x 100 and is only computed when the
  prior value is positive; a zero or negative base is reported as unsuitable.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

PRECISION = 34

MULTIPLIERS: dict[str, Decimal] = {
    "lakh crore": Decimal("1e12"),
    "crore": Decimal("1e7"),
    "lakh": Decimal("1e5"),
    "thousand": Decimal("1e3"),
    "million": Decimal("1e6"),
    "billion": Decimal("1e9"),
    "trillion": Decimal("1e12"),
    "unit": Decimal("1"),
}

UNIT_ALIASES: list[tuple[str, str]] = [
    (r"lakh\s*(?:crore|cr)s?|lac\s*(?:crore|cr)s?|l\s*cr", "lakh crore"),
    (r"crores?|cr\.?", "crore"),
    (r"lakhs?|lacs?", "lakh"),
    (r"thousand|k", "thousand"),
    (r"millions?|mn|mln", "million"),
    (r"billions?|bn", "billion"),
    (r"trillions?|tn", "trillion"),
]

CURRENCY_ALIASES: list[tuple[str, str]] = [
    (r"₹|rs\.?|inr|rupees?", "INR"),
    (r"us\$|\$|usd|dollars?", "USD"),
    (r"€|eur|euros?", "EUR"),
    (r"£|gbp|pounds?", "GBP"),
]

QUALIFIERS: list[tuple[str, str]] = [
    (r"at least|no less than|not less than", "gte"),
    (r"at most|no more than|not more than|up to", "lte"),
    (r"over|more than|above|exceeding|in excess of|upwards of|greater than", "gt"),
    (r"under|less than|below|short of", "lt"),
    (r"about|around|roughly|nearly|almost|approximately|approx\.?|close to|some|~", "approx"),
]

QUALIFIER_TEXT = {
    "exact": "as stated (rounded to the claim's precision)",
    "approx": "approximately",
    "gt": "more than",
    "gte": "at least",
    "lt": "less than",
    "lte": "at most",
}


def D(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(str(value))


def parse_number(literal: str) -> tuple[Decimal, int] | None:
    """'64,479.25' -> (Decimal('64479.25'), 2). Indian and western grouping both accepted."""
    cleaned = literal.replace(",", "").strip()
    if not re.fullmatch(r"[-+]?\d+(?:\.\d+)?", cleaned):
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    decimals = len(cleaned.split(".")[1]) if "." in cleaned else 0
    return value, decimals


def unit_key(text: str | None) -> str | None:
    if not text:
        return None
    t = text.strip().lower()
    for pattern, key in UNIT_ALIASES:
        if re.fullmatch(pattern, t):
            return key
    return t if t in MULTIPLIERS else None


def currency_key(text: str | None) -> str | None:
    if not text:
        return None
    t = text.strip().lower()
    for pattern, key in CURRENCY_ALIASES:
        if re.fullmatch(pattern, t):
            return key
    return None


def step(decimals: int) -> Decimal:
    return Decimal(1).scaleb(-decimals)


def round_half_up(value: Decimal, decimals: int) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = PRECISION
        return value.quantize(step(decimals), rounding=ROUND_HALF_UP)


def pct_change(current: Decimal, prior: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = PRECISION
        return (current - prior) / prior * Decimal(100)


def divide(a: Decimal, b: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = PRECISION
        return a / b


def compare(computed: Decimal, stated: Decimal, decimals: int, qualifier: str) -> tuple[bool, str]:
    """Applies the module's rounding rules. Returns (holds, rule text)."""
    if qualifier == "gt":
        return computed > stated, f"needs more than {stated}"
    if qualifier == "gte":
        return computed >= stated, f"needs at least {stated}"
    if qualifier == "lt":
        return computed < stated, f"needs less than {stated}"
    if qualifier == "lte":
        return computed <= stated, f"needs at most {stated}"
    if qualifier == "approx":
        tol = step(decimals)
        return abs(computed - stated) <= tol, f"accepts {stated - tol} to {stated + tol} (one unit of the last stated digit)"
    rounded = round_half_up(computed, decimals)
    half = step(decimals) / 2
    return rounded == stated, f"accepts {stated - half} up to but not including {stated + half}, i.e. values that round half-up to {stated}"


def xbrl_decimals_step(decimals_attr: str | None) -> Decimal | None:
    """XBRL decimals="-7" means the filer rounded to 10^7 (Rs 1 crore)."""
    if decimals_attr is None or decimals_attr.upper() == "INF":
        return None
    try:
        return Decimal(1).scaleb(-int(decimals_attr))
    except ValueError:
        return None


def _group_indian(integer: str) -> str:
    if len(integer) <= 3:
        return integer
    head, tail = integer[:-3], integer[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def fmt_indian(value: Decimal, decimals: int = 0) -> str:
    q = round_half_up(value, decimals)
    sign = "-" if q < 0 else ""
    text = f"{abs(q):f}"
    integer, _, frac = text.partition(".")
    return sign + _group_indian(integer) + (("." + frac) if decimals > 0 else "")


def fmt_crore(rupees: Decimal, decimals: int = 0) -> str:
    crore = divide(rupees, MULTIPLIERS["crore"])
    return f"₹{fmt_indian(crore, decimals)} crore"


def fmt_amount(value: Decimal, unit: str, decimals: int = 0) -> str:
    if unit == "INR_per_share":
        return f"₹{fmt_indian(value, max(decimals, 2))} per share"
    return fmt_crore(value, decimals)


def fmt_pct(value: Decimal, decimals: int = 2, signed: bool = True) -> str:
    q = round_half_up(value, decimals)
    sign = "+" if signed and q > 0 else ""
    return f"{sign}{q:f}%"


def plain(value: Decimal) -> str:
    """Exact, un-rounded decimal text for showing calculation inputs."""
    if value == 0:
        return "0"
    text = f"{value.normalize():f}" if value == value.to_integral() else f"{value:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text
