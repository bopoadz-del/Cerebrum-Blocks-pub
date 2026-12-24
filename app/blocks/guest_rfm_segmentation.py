"""RFM Guest Segmentation â€” deterministic recency/frequency/monetary scoring,
ported from <private-repo>-v2 ``guest_intelligence/segmentation.py``.

Ported exactly: rfm_score()'s bucket ladder (recency <= thresholds,
frequency/monetary >= thresholds) and the segment labels
(champions / loyal / promising / at_risk) with ``advisory: True`` on every
result, plus the RfmScorer threshold holder. The donor's dead first
``f = bucket(-frequency + 1, ...)`` assignment is dropped: it is
immediately overwritten by the deterministic ladder and never observable.

The donor is pure advisory analytics over numbers; this block refuses
(non-numeric or absent inputs) rather than guessing a bucket. The thresholds,
and the currency the money ones are in, are the product's: none is built in,
and an amount in another currency is refused, not compared.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple

from app.core.product_says import terms
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "guest_rfm_segmentation", "status": status, "result": result, "error": error, "detail": detail}


def _as_float(value: Any, name: str) -> float:
    if value is None or (isinstance(value, bool)):
        raise ValueError(f"{name} is required and must be numeric")
    try:
        found = float(value)
        if not math.isfinite(found) or found < 0:
            raise ValueError
        return found
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be numeric and not negative, got {value!r}") from None


def rfm_score(
    recency_days: float,
    frequency: int,
    monetary: float,
    *,
    r_thresholds: Tuple[float, float],
    f_thresholds: Tuple[int, int],
    m_thresholds: Tuple[float, float],
) -> Dict[str, Any]:
    r = 3 if recency_days <= r_thresholds[0] else 2 if recency_days <= r_thresholds[1] else 1
    f = 3 if frequency >= f_thresholds[0] else 2 if frequency >= f_thresholds[1] else 1
    m = 3 if monetary >= m_thresholds[0] else 2 if monetary >= m_thresholds[1] else 1
    total = r + f + m
    segment = "champions" if total >= 8 else "loyal" if total >= 6 else "promising" if total >= 4 else "at_risk"
    return {
        "r": r,
        "f": f,
        "m": m,
        "score": total,
        "segment": segment,
        "advisory": True,
    }


class RfmScorer:
    def __init__(
        self,
        r_thresholds: Tuple[float, float],
        f_thresholds: Tuple[int, int],
        m_thresholds: Tuple[float, float],
    ) -> None:
        self.r_thresholds = r_thresholds
        self.f_thresholds = f_thresholds
        self.m_thresholds = m_thresholds

    def score(self, recency_days: float, frequency: int, monetary: float) -> Dict[str, Any]:
        return rfm_score(
            recency_days,
            frequency,
            monetary,
            r_thresholds=self.r_thresholds,
            f_thresholds=self.f_thresholds,
            m_thresholds=self.m_thresholds,
        )


class GuestRfmSegmentationBlock(UniversalBlock):
    """Deterministic RFM guest segmentation ported from <private-repo>-v2."""

    name = "guest_rfm_segmentation"
    version = "1.0.0"
    description = (
        "RFM guest segmentation ported from <private-repo>-v2 "
        "guest_intelligence/segmentation.py: rfm_score() bucket ladder over "
        "recency, frequency and monetary with the champions/loyal/promising/"
        "at_risk segment labels. The thresholds and their currency are the "
        "product's (r_thresholds, f_thresholds, m_thresholds, currency); an "
        "amount in another currency is refused. Every result is marked "
        "advisory (no trained model); non-numeric or missing inputs are "
        "refused, never guessed."
    )
    layer = 3
    tags = ["hotel", "crm", "segmentation", "rfm", "guest", "hotelops-v2"]
    requires = []

    TERMS = ("r_thresholds", "f_thresholds", "m_thresholds", "currency")
    default_config = {}

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "score", "recency_days": 12, "frequency": 6, "monetary": 9000, "currency": "SAR", "r_thresholds": [30, 90], "f_thresholds": [5, 2], "m_thresholds": [5000, 1500]}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def _thresholds(self, said: Dict[str, Any]) -> List[Tuple[float, float]]:
        missing = [name for name in self.TERMS if not said.get(name)]
        if missing:
            raise ValueError(f"{', '.join(missing)}: needed, and the product's to set; none is built in")
        found = []
        for name in self.TERMS[:3]:
            pair = said[name]
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"{name} must be two numbers")
            best, middle = (_as_float(x, name) for x in pair)
            if (best > middle) if name == "r_thresholds" else (best < middle):
                raise ValueError(f"{name}: the first is that of the best bucket, the second that of the middle one")
            found.append((best, middle))
        return found

    def _score_payload(self, payload: Dict[str, Any], said: Dict[str, Any]) -> Dict[str, Any]:
        recency = _as_float(payload.get("recency_days"), "recency_days")
        frequency_raw = payload.get("frequency")
        if frequency_raw is None or isinstance(frequency_raw, bool):
            raise ValueError("frequency is required and must be numeric")
        try:
            frequency = int(frequency_raw)
            if frequency < 0 or frequency != float(frequency_raw):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"frequency must be numeric, a whole number, got {frequency_raw!r}") from None
        monetary = _as_float(payload.get("monetary"), "monetary")
        r_t, f_t, m_t = self._thresholds(said)
        currency = str(said["currency"]).strip().upper()
        if payload.get("currency") and str(payload["currency"]).strip().upper() != currency:
            raise ValueError(f"the amount is in {payload['currency']} and the thresholds are in {currency}; they are not compared")
        return {**rfm_score(recency, frequency, monetary, r_thresholds=r_t, f_thresholds=f_t, m_thresholds=m_t), "currency": currency}

    async def process(self, input_data, params=None):
        params = params or {}
        inside = input_data if isinstance(input_data, dict) else {}
        payload = {**params, **inside}
        action = str(payload.get("action", "score")).lower()
        try:
            said = terms(inside, params, self.config, self.TERMS)
            if action == "score":
                return _envelope("ok", self._score_payload(payload, said))
            if action == "batch":
                guests = payload.get("guests")
                if not isinstance(guests, list):
                    return _envelope("refused", error="guests must be a list of profile dicts", detail={"action": action})
                scored: List[Dict[str, Any]] = []
                for idx, guest in enumerate(guests):
                    if not isinstance(guest, dict):
                        return _envelope("refused", error=f"guests[{idx}] is not a dict", detail={"action": action})
                    try:
                        row = self._score_payload(guest, said)
                    except ValueError as exc:
                        return _envelope("refused", error=str(exc), detail={"index": idx, "action": action})
                    row["guest_id"] = guest.get("guest_id") or guest.get("id")
                    scored.append(row)
                return _envelope("ok", {"segments": scored, "count": len(scored)})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["score", "batch"]})
        except ValueError as exc:
            return _envelope("refused", error=str(exc), detail={"action": action})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        answer = (await super().execute(input_data, params))["result"]
        return answer if "block_id" in answer else _envelope("refused", error=answer["error"])
