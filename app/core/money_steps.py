"""The smallest step of a currency, so that an amount keeps the decimals its money has.

ISO 4217 gives most currencies two decimals, the dinars and the Omani rial three, and some none. A code this file does not
name has two.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

_NONE = frozenset("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF".split())
_THREE = frozenset("BHD IQD JOD KWD LYD OMR TND".split())
_FOUR = frozenset("CLF UYW".split())
#: What a sum in floating point leaves behind an amount, and no money is.
_DUST = Decimal("1e-9")


def decimals(currency: str) -> int:
    code = currency.strip().upper()
    return 0 if code in _NONE else 3 if code in _THREE else 4 if code in _FOUR else 2


def to_step(value: Decimal, currency: str) -> Decimal:
    """Rounded half up to the currency's own decimals: for a figure that was worked out."""
    return value.quantize(Decimal(1).scaleb(-decimals(currency)), rounding=ROUND_HALF_UP)


def exact(value: Decimal, currency: str, name: str = "amount") -> Decimal:
    """An amount somebody said, in the currency's own decimals. A finer one cannot be paid and is refused, not rounded."""
    out = to_step(value, currency)
    if abs(out - value) > _DUST:
        raise ValueError(f"{name} {value} is finer than {currency.strip().upper()} goes: it has {decimals(currency)} decimals")
    return out
