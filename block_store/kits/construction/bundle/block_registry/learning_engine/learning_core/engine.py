"""The learning engine: a correction for each formula from what it predicted and what it turned out to be.

It reads the store, changes what it read and writes it back as one turn (see ``stores``), so engines that share a store
do not write over each other. It says ``saved`` only when a store that lasts has taken the change.

A formula is learned for each customer apart: a call that names a customer records, fits, promotes, shows and resets what
was recorded with that name and nothing else, and one that names none does so with what was recorded without a name.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from fractions import Fraction
from typing import Any, Dict, List, Optional

from .credibility import CredibilityRecord, CredibilityScorer, CredibilityTier
from .onecall import NotOneCall, one_call
from .stores import MemoryLearningStore
from .units import factor

logger = logging.getLogger(__name__)

# Tier thresholds: min_executions → tier label. The error limit that goes with
# them is one setting for every tier, ``promotion_mae_threshold``.
_TIER_RULES = [
    (0,   "bronze"),   # new formulas start here
    (10,  "silver"),   # enough samples to train
    (50,  "gold"),     # good convergence
    (200, "platinum"), # high confidence
]

_TIERS = tuple(tier for _runs, tier in _TIER_RULES)

#: What a product may set, and what holds when it does not.
SETTINGS = {"promotion_mae_threshold": 0.05, "min_samples_for_training": 5}

#: Past this no figure of a formula can be stated to its last whole unit.
_LARGEST = 1e15

_IN_MEMORY = ("held in memory only: it is gone when this engine is. Hand the engine a store that lasts "
              "(storage_backend, or store_path when it is run as a part of its own)")

_OPERATIONS = ("record_correction", "tune", "promote", "status", "reset")
#: The words of one correction. ``unit`` and ``currency`` are of both figures; another word is refused by its name.
CORRECTION = ("formula_id", "predicted", "actual", "unit", "predicted_unit", "actual_unit", "currency", "predicted_currency", "actual_currency", "customer")
TAKES = ("operation", "text", "correction_data", "execution_history", *CORRECTION, *SETTINGS)
#: Names of one field: every other block calls its operation an action, and a Store that is handed a bare text puts it under ``text``.
SAME = (("operation", "action"), ("text", "input", "url"))


def _number(value: Any) -> Optional[float]:
    """The finite number a prediction or a measurement is, or None. 0 is a number; True and "abc" are not."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and "," in value and not re.fullmatch(r"\s*[-+]?\d{1,3}(,\d{3})+(\.\d*)?\s*", value):
        return None  # "12,5" is not 125
    try:
        number = float(value.replace(",", "") if isinstance(value, str) else value)
    except (TypeError, ValueError, OverflowError):
        logger.debug("learning: %.40r is not a number", value)
        return None
    return number if math.isfinite(number) else None


def read_correction(given: Dict[str, Any], what: str = "the correction") -> Dict[str, Any]:
    """``{"predicted", "actual", "unit", "currency", "customer"}`` of one correction, both figures in the unit of the first.
    ValueError with the reason when they cannot be compared: a unit left out in silence is learned as a fault of the formula."""
    out: Dict[str, Any] = {}
    for key in ("predicted", "actual"):
        number = _number(given.get(key))
        if number is None:
            raise ValueError(f"{key} must be a number (got {str(given.get(key))[:40]!r})")
        if abs(number) > _LARGEST:
            raise ValueError(f"{key} is too large to learn from")
        out[key] = number
    for word in ("unit", "currency"):
        said = {}
        for key in ("predicted", "actual"):
            own, both = given.get(f"{key}_{word}"), given.get(word)
            for value in (own, both):
                if value is not None and (not isinstance(value, str) or not value.strip()):
                    raise ValueError(f"the {word} of {what} must be text, such as {'m3' if word == 'unit' else 'EUR'!r}")
            if own is not None and both is not None and own.strip() != both.strip():
                raise ValueError(f"{word} is {both.strip()!r} and {key}_{word} is {own.strip()!r}: give one")
            said[key] = (own or both or "").strip()
        if not all(said.values()) and any(said.values()):
            raise ValueError(f"only one of the two figures has a {word}: give {word} for both, or predicted_{word} and actual_{word}")
        if word == "currency" and said["predicted"].casefold() != said["actual"].casefold():
            raise ValueError(f"predicted is in {said['predicted']} and actual in {said['actual']}: two currencies are not compared, for no rate between them is held")
        if said["predicted"]:
            out[word] = said["predicted"].upper() if word == "currency" else said["predicted"]
        if word == "unit" and said["predicted"] != said["actual"]:
            by = factor(said["actual"], said["predicted"])
            if by is None:
                raise ValueError(f"predicted is in {said['predicted']} and actual in {said['actual']}: no exact factor is held between the two, so they are not compared")
            out["actual"] = _times(out["actual"], by)
    customer = given.get("customer")
    if customer is not None:
        if not isinstance(customer, str) or not customer.strip():
            raise ValueError("customer must be text: who the correction is of")
        out["customer"] = customer.strip()
    return out


def _times(number: float, by: Fraction) -> float:
    return float(Fraction(str(number)) * by)


def _first(*values: Any) -> Any:
    """The first value that was given; a 0 was given."""
    return next((v for v in values if v is not None), None)


def _new_formula() -> Dict[str, Any]:
    return {"samples": [], "tier": _TIERS[0], "coefficients": {"bias": 0.0, "scale": 1.0}, "executions": 0, "created_at": time.time()}


def _whole_state(loaded: Any) -> Dict[str, Any]:
    """What a store gave back, as the engine works with it. ValueError, in words, when it is no learning state."""
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError("it holds no learning state")
    for name, kind in (("formulas", dict), ("history", list), ("drift_events", list), ("pending_retrains", list)):
        if not isinstance(loaded.get(name, kind()), kind):
            raise ValueError(f"its {name} are not {'an object by formula' if kind is dict else 'a list'}")
    loaded.setdefault("formulas", {})
    loaded.setdefault("history", [])
    of_customers = loaded.get("customers", {})
    if not isinstance(of_customers, dict) or not all(isinstance(formulas, dict) for formulas in of_customers.values()):
        raise ValueError("its customers are not an object with the formulas of each")
    for name, formula in [pair for formulas in (loaded["formulas"], *of_customers.values()) for pair in formulas.items()]:
        if not isinstance(formula, dict):
            raise ValueError(f"what it holds for {name!r} is no object")
        for key, value in _new_formula().items():
            formula.setdefault(key, value)
        pairs = formula["samples"] if isinstance(formula["samples"], list) else [None]
        if not all(isinstance(s, dict) and None not in (_number(s.get("predicted")), _number(s.get("actual"))) for s in pairs):
            raise ValueError(f"the corrections of {name!r} are not a list with a predicted and an actual number in each")
        numbers = formula["coefficients"].values() if isinstance(formula["coefficients"], dict) else [None]
        if formula["tier"] not in _TIERS or not isinstance(formula["executions"], int) or None in [_number(n) for n in numbers]:
            raise ValueError(f"the tier, the runs or the coefficients of {name!r} cannot be read")
    return loaded


def _error(reason: str, **more: Any) -> Dict[str, Any]:
    return {"status": "error", "error": reason, **more}


class LearningEngine:
    """One engine on one store. ``store`` is an object with ``load`` and ``save`` (see ``stores``); without one the engine
    keeps to memory and says so. The settings are those of ``SETTINGS``."""

    def __init__(self, store: Any = None, **settings: Any) -> None:
        self.config: Dict[str, Any] = {**SETTINGS, **settings, "storage_backend": store}
        self._begin()

    def _begin(self) -> None:
        self._memory_store: Optional[MemoryLearningStore] = None
        # Held from reading the state to saving it. Re-entrant: one operation may call another.
        self._state_lock = threading.RLock()
        self._saved, self._refused, self._loaded = False, False, True
        self._why = ""
        self._credibility_scorer = CredibilityScorer()
        self._state: Dict = self._load_state()

    @property
    def _store(self) -> Any:
        """The store this engine was handed, or its own memory."""
        backend = self.config.get("storage_backend")
        if backend is not None:
            return backend
        if self._memory_store is None:
            self._memory_store = MemoryLearningStore()
        return self._memory_store

    @contextmanager
    def _turn(self) -> Iterator[None]:
        """From reading the store to writing it, alone: what another engine saved in between is never written over."""
        with self._state_lock, getattr(self._store, "exclusive", nullcontext)():
            self._state = self._load_state()
            yield

    def _limits(self, params: Dict) -> tuple:
        """(the error a tier needs to stay under, the corrections a fit needs), as this call or the product set them."""
        given = {name: _first(params.get(name), self.config.get(name), default) for name, default in SETTINGS.items()}
        limit, least = _number(given["promotion_mae_threshold"]), _number(given["min_samples_for_training"])
        if limit is None or limit <= 0:
            raise ValueError("promotion_mae_threshold must be a number above 0, such as 0.05 for an error of 5%")
        if least is None or least < 2 or not float(least).is_integer():
            raise ValueError("min_samples_for_training must be a whole number of 2 or more")
        return limit, int(least)

    # ── what a product may put in place of these ───────────────────────

    def _log_drift(self, event: Dict[str, Any], sample_size: int) -> None:
        """A formula has become less accurate; the event is in the state already."""
        logger.warning("learning: %s went from an accuracy of %.3f to %.3f", event["formula_id"], event["from_accuracy"], event["to_accuracy"])

    #: Has the formula of that name fitted anew somewhere else, and says whether somebody took it. Without one, or when
    #: nobody did, the formula waits in ``pending_retrains``. A customer's formula comes with the customer's name behind it.
    _retrain: Optional[Callable[..., bool]] = None

    # ── whose formulas ─────────────────────────────────────────────────

    def _formulas(self, customer: Optional[str] = None) -> Dict[str, Any]:
        """The formulas learned from this customer's corrections, or from those that were recorded with no customer named."""
        if customer is None:
            return self._state["formulas"]
        return self._state.setdefault("customers", {}).setdefault(customer, {})

    def _part_by_customer(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """A store of before has the corrections of all customers in one formula, each with its customer's name on it. Each
        goes to its customer, and every part is fitted and ranked anew from its own corrections alone."""
        try:
            limit, least = self._limits({})
        except ValueError:  # the call itself is refused for it
            limit, least = SETTINGS["promotion_mae_threshold"], SETTINGS["min_samples_for_training"]
        for formula_id, formula in list(state["formulas"].items()):
            parts: Dict[Optional[str], List[Dict]] = {}
            for sample in formula["samples"]:
                parts.setdefault(sample.get("customer") or None, []).append(sample)
            if not set(parts) - {None}:
                continue
            del state["formulas"][formula_id]
            for customer, samples in parts.items():
                own = state["formulas"] if customer is None else state.setdefault("customers", {}).setdefault(str(customer), {})
                samples = own.get(formula_id, {}).get("samples", []) + samples
                part = {**_new_formula(), **{k: formula[k] for k in ("unit", "currency", "created_at") if k in formula}, "samples": samples, "executions": len(samples)}
                if len(samples) >= least:
                    part["coefficients"], part["last_mae"] = self._fit_linear(samples)
                part["tier"] = self._compute_tier(part, limit)[0]
                part["credibility"] = self._credibility_scorer.evaluate_promotion(
                    CredibilityRecord(item_id=formula_id), self._accuracy_from_samples(samples), len(samples), reason="parted by customer",
                ).to_dict()
                own[formula_id] = part
        return state

    # ── credibility helpers ────────────────────────────────────────────

    def _credibility_record(self, formula_id: str, customer: Optional[str] = None) -> CredibilityRecord:
        """Load or initialise the CredibilityRecord for ``formula_id``."""
        formula = self._formulas(customer).setdefault(formula_id, _new_formula())
        cred = formula.get("credibility")
        if isinstance(cred, dict) and cred.get("item_id"):
            try:
                return CredibilityRecord.from_dict(cred)
            except Exception:
                logger.exception("learning: the kept credibility of %r cannot be read; it starts anew", formula_id)
        return CredibilityRecord(item_id=formula_id)

    def _sample_count(self, formula_id: str, customer: Optional[str] = None) -> int:
        """How many corrections are recorded for ``formula_id``."""
        formula = self._formulas(customer).get(formula_id) or {}
        return len(formula.get("samples", []))

    def get_correction_history(self, formula_id: str, customer: Optional[str] = None) -> List[Dict]:
        """Return the raw correction samples (predicted/actual/ts) for
        ``formula_id``, of the customer named or of those recorded with no
        name. Public so the retrain Celery task can pull it."""
        with self._turn():
            if not self._loaded:
                raise RuntimeError(self._unread())
            formula = self._formulas(customer).get(formula_id) or {}
            return list(formula.get("samples", []))

    def set_coefficients(self, formula_id: str, coefficients: Dict[str, float], customer: Optional[str] = None) -> bool:
        """Keep a new fit for ``formula_id``. Used by the retrain task. True when a store that lasts has taken it."""
        with self._turn():
            if not self._loaded:
                raise RuntimeError(self._unread())
            self._formulas(customer).setdefault(formula_id, _new_formula())["coefficients"] = dict(coefficients)
            self._save_state()
            return self._saved

    def get_coefficient_mae(self, formula_id: str, history: List[Dict], customer: Optional[str] = None) -> Optional[float]:
        """Return the MAE of the currently-stored coefficients evaluated
        against ``history``. Returns ``None`` when no usable coefficients
        are persisted yet (the retrain task treats that as "any fit is
        an improvement")."""
        formula = self._formulas(customer).get(formula_id) or {}
        coeffs = formula.get("coefficients") or {}
        scale = float(coeffs.get("scale", coeffs.get("multiplier", 1.0) or 1.0))
        bias = float(coeffs.get("bias", 0.0))
        errs: List[float] = []
        for h in history:
            try:
                p = float(h.get("predicted", 0))
                a = float(h.get("actual", 0))
            except (TypeError, ValueError):
                continue
            errs.append(abs((p * scale + bias) - a))
        if not errs:
            return None
        return sum(errs) / len(errs)

    @staticmethod
    def _accuracy_from_samples(samples: List[Dict]) -> float:
        """Compute rolling accuracy in [0, 1] from predicted/actual pairs.

        Defined as ``1 - MAPE`` (mean absolute percentage error), clamped.
        Empty samples → 0.0 so it doesn't masquerade as perfect.
        """
        if not samples:
            return 0.0
        errs: List[float] = []
        for s in samples:
            try:
                p = float(s["predicted"])
                a = float(s["actual"])
            except (KeyError, TypeError, ValueError):
                continue
            if a == 0:
                # Avoid divide-by-zero; treat as exact when both are 0.
                errs.append(0.0 if p == 0 else 1.0)
            else:
                errs.append(min(1.0, abs(a - p) / abs(a)))
        if not errs:
            return 0.0
        mape = sum(errs) / len(errs)
        return max(0.0, min(1.0, 1.0 - mape))

    def _update_credibility(self, formula_id: str, reason: Optional[str] = None, customer: Optional[str] = None) -> Dict[str, Any]:
        """Recompute and persist the credibility record for ``formula_id``.

        Returns a dict shaped for the action response:
            {tier, previous_tier, accuracy, sample_size, promoted}
        """
        formula = self._formulas(customer)[formula_id]
        record = self._credibility_record(formula_id, customer)
        previous_tier = record.tier

        accuracy = self._accuracy_from_samples(formula.get("samples", []))
        sample_size = len(formula.get("samples", []))
        record = self._credibility_scorer.evaluate_promotion(
            record, accuracy, sample_size, reason=reason,
        )
        formula["credibility"] = record.to_dict()
        promoted = (
            int(record.tier) < int(previous_tier)
            if previous_tier is not None else False
        )
        return {
            "tier": record.tier.name,
            "tier_value": int(record.tier),
            "previous_tier": previous_tier.name,
            "previous_tier_value": int(previous_tier),
            "accuracy": record.accuracy,
            "sample_size": record.sample_size,
            "promoted": record.tier != previous_tier,  # True on either direction change
            "promoted_up": promoted,
        }

    def _load_state(self) -> Dict:
        """What is stored. While the storage cannot be read, ``_loaded`` is False and nothing is worked or saved:
        an empty state saved over a stored one would lose it."""
        self._loaded, self._why = True, ""
        try:
            return self._part_by_customer(_whole_state(self._store.load()))
        except Exception as exc:
            logger.exception("learning: the stored state cannot be read; it is left as it is")
            self._loaded = False
            # json's own error is a ValueError too, and says nothing to whoever reads the answer
            self._why = f": {exc}" if type(exc) is ValueError else ""
        return {"formulas": {}, "history": []}

    def _unread(self) -> str:
        return f"what was learned before cannot be read from the storage{self._why}; nothing is worked and nothing is written over it"

    def _save_state(self) -> None:
        """Write the state. ``_saved`` says whether a store that lasts has it, ``_refused`` whether the store failed."""
        self._saved = self._refused = False
        if not self._loaded:
            return
        if not any(self._state.setdefault("customers", {}).values()):
            del self._state["customers"]
        else:
            self._state["customers"] = {name: formulas for name, formulas in self._state["customers"].items() if formulas}
        try:
            self._store.save(self._state)
            self._saved = bool(getattr(self._store, "durable", True))
        except Exception:
            logger.exception("learning: the state could not be saved")
            self._refused = True

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        try:
            data = one_call({"text": input_data} if isinstance(input_data, str) else input_data, params, TAKES, SAME)
            correction = data.get("correction_data")
            if isinstance(correction, dict):  # a figure of the correction may stand in it or beside it, and is one figure
                data["correction_data"] = one_call(correction, {k: data[k] for k in CORRECTION if k in data}, CORRECTION)
        except NotOneCall as exc:
            return _error(str(exc))
        params = data
        text = data["text"].strip() if isinstance(data.get("text"), str) else None
        operation = data.get("operation") or text
        if not operation and data.get("correction_data"):
            operation = "record_correction"
        if not operation:
            return _error(f"name the operation. Use: {', '.join(_OPERATIONS)}")
        if operation not in _OPERATIONS:
            return _error(f"Unknown operation: {str(operation)[:60]}. Use: {', '.join(_OPERATIONS)}")
        formula_id = data.get("formula_id")
        if formula_id is not None and not (isinstance(formula_id, str) and formula_id.strip()):
            return _error("formula_id must be the formula's name")
        correction = data.get("correction_data")
        customer = _first(correction.get("customer") if isinstance(correction, dict) else None, data.get("customer"))
        if customer is not None and not (isinstance(customer, str) and customer.strip()):
            return _error("customer must be text: who the corrections are of")
        customer = customer.strip() if customer else None

        try:
            self._limits(params)
        except ValueError as why:
            return _error(str(why))
        try:
            with self._turn():
                if not self._loaded:
                    return _error(self._unread())
                if operation == "status":
                    return self._get_status(formula_id.strip() if formula_id else None, customer)
                if operation == "reset":
                    result = self._reset_formula(formula_id, customer)
                elif operation == "record_correction":
                    result = await self._record_correction(data, params, customer)
                elif operation == "tune":
                    result = await self._tune_coefficients(data, params, customer)
                else:
                    result = await self._evaluate_promotion(data, params, customer)
                if result.get("status") != "success":
                    return result
                if self._refused:
                    self._state = self._load_state()
                    return _error("the storage did not take the change; what it held before stands and nothing of this call is kept", saved=False)
                if customer:
                    result["customer"] = customer
                result["saved"] = self._saved
                if not self._saved:
                    result["note"] = _IN_MEMORY
                return result
        except OSError as exc:
            logger.exception("learning: the storage could not be reached")
            return _error(f"the storage could not be reached: {exc}; nothing was read and nothing was changed", saved=False)

    def _as_the_formula(self, formula_id: str, read: Dict[str, Any], customer: Optional[str]) -> Dict[str, Any]:
        """The correction in the unit that the formula's earlier ones are in: a fit over two units is a fit of neither."""
        formula = self._formulas(customer).get(formula_id) or {}
        if not formula.get("samples"):
            return read
        for word in ("unit", "currency"):
            held, new = formula.get(word), read.get(word)
            if (held is None) != (new is None):
                raise ValueError(f"the corrections of {formula_id!r} so far {f'are in {held}: give {word} with this one' if held else f'say no {word}: leave it out here too, or reset the formula and begin with it'}")
            if held is None or held == new:
                continue
            by = factor(new, held) if word == "unit" else None
            if by is None:
                raise ValueError(f"the corrections of {formula_id!r} so far are in {held}, and this one is in {new}: they are not compared")
            read = {**read, "predicted": _times(read["predicted"], by), "actual": _times(read["actual"], by), word: held}
        return read

    async def _record_correction(self, data: Dict, params: Dict, customer: Optional[str] = None) -> Dict:
        correction = data.get("correction_data") or {}
        if not isinstance(correction, dict):
            return _error("correction_data must be an object with formula_id, predicted and actual")
        formula_id = correction.get("formula_id") or data.get("formula_id") or params.get("formula_id")
        given = {key: _first(correction.get(key), data.get(key)) for key in CORRECTION}

        if not formula_id:
            return _error("formula_id required")
        if not isinstance(formula_id, str) or not formula_id.strip():
            return _error("formula_id must be the formula's name")
        if given["predicted"] is None or given["actual"] is None:
            return _error("predicted and actual values required")
        formula_id = formula_id.strip()
        try:
            read = self._as_the_formula(formula_id, read_correction(given), customer)
        except ValueError as why:
            return _error(str(why))
        kept = {k: v for k, v in read.items() if k not in ("unit", "currency")}
        limit, least = self._limits(params)

        formula = self._formulas(customer).setdefault(formula_id, _new_formula())
        formula.update({k: read[k] for k in ("unit", "currency") if k in read})
        formula["samples"].append({**kept, "ts": time.time()})
        formula["executions"] += 1

        # Auto-tune if enough samples
        tuned = False
        if len(formula["samples"]) >= least:
            coefficients, mae = self._fit_linear(formula["samples"])
            formula["coefficients"] = coefficients
            formula["last_mae"] = mae
            tuned = True

        tier, promoted = self._compute_tier(formula, limit)
        if promoted:
            formula["tier"] = tier

        # ── credibility + drift detection ─────────────────────────────
        # Snapshot the credibility record BEFORE recompute so we can:
        #   1. compare current accuracy against accuracy_at_promotion
        #   2. detect tier transitions (record.tier vs updated.tier)
        # `_credibility_record` returns a fresh CredibilityRecord copy
        # built from persisted state — mutating it is safe.
        record_before = self._credibility_record(formula_id, customer)
        previous_tier = record_before.tier
        # Capture the pre-evaluation baseline because evaluate_promotion
        # rewrites accuracy_at_promotion on tier change.
        baseline_at_promotion = record_before.accuracy_at_promotion

        new_accuracy = self._accuracy_from_samples(formula.get("samples", []))
        new_sample_size = self._sample_count(formula_id, customer)

        # `detect_drift` gates on `record.sample_size`. The persisted
        # record carries the previous eval's sample count; bump it to
        # `max(persisted, current)` so a stream of fresh corrections
        # actually counts toward the min_samples floor without losing
        # prior history that lived in `formula["credibility"]`.
        if new_sample_size > record_before.sample_size:
            record_before.sample_size = new_sample_size
        drift_detected = self._credibility_scorer.detect_drift(
            record_before, new_accuracy,
        )

        # Recompute tier with the latest stats (mutates record_before).
        updated = self._credibility_scorer.evaluate_promotion(
            record_before, new_accuracy, new_sample_size,
            reason="correction recorded",
        )
        formula["credibility"] = updated.to_dict()

        if drift_detected:
            self._handle_drift_event(
                formula_id=formula_id,
                baseline_accuracy=baseline_at_promotion,
                new_accuracy=new_accuracy,
                new_sample_size=new_sample_size,
                tier_before=previous_tier,
                tier_after=updated.tier,
                customer=customer,
            )

        self._save_state()
        answer = {
            "status": "success",
            "formula_id": formula_id,
            "tier_level": formula["tier"],
            "updated_coefficients": formula["coefficients"],
            "promotion_flag": promoted,
            "sample_count": len(formula["samples"]),
            "auto_tuned": tuned,
            "tier_gated_by": formula["tier_gated_by"],
            "credibility": {
                "tier": str(updated.tier),
                "tier_name": updated.tier.name,
                "previous_tier": str(previous_tier),
                "previous_tier_name": previous_tier.name,
                "accuracy": new_accuracy,
                "sample_size": new_sample_size,
                "drift_detected": drift_detected,
                "promoted": updated.tier != previous_tier,
            },
        }
        # Last, on what is saved: whoever fits it anew reads and writes the same store.
        if drift_detected and updated.tier > CredibilityTier.OPERATIONAL and not self._refused:
            self._enqueue_retrain(formula_id, customer)
        return answer

    def _handle_drift_event(
        self,
        *,
        formula_id: str,
        baseline_accuracy: float,
        new_accuracy: float,
        new_sample_size: int,
        tier_before: CredibilityTier,
        tier_after: CredibilityTier,
        customer: Optional[str] = None,
    ) -> None:
        """Note the drift in the state, for whoever checks, and tell the product. What the product does with it never
        stops a correction from being recorded."""
        event = {
            "formula_id": formula_id,
            "at": time.time(),
            "from_accuracy": float(baseline_accuracy),
            "to_accuracy": float(new_accuracy),
            "tier_before": str(tier_before),
            "tier_after": str(tier_after),
            **({"customer": customer} if customer else {}),
        }
        self._state.setdefault("drift_events", []).append(event)
        try:
            self._log_drift(event, new_sample_size)
        except Exception:
            logger.exception("learning: the drift could not be logged")

    def _enqueue_retrain(self, formula_id: str, customer: Optional[str] = None) -> None:
        """Ask for a new fit. When nobody takes it the formula waits in ``pending_retrains``, in the state."""
        whose = (customer,) if customer else ()
        try:
            taken = self._retrain is not None and self._retrain(formula_id, *whose)
        except Exception:
            logger.exception("learning: nobody took the retraining; it is noted as pending")
            taken = False
        self._state = self._load_state()  # the new fit may be in the store already
        if not taken and self._loaded:
            self._state.setdefault("pending_retrains", []).append(
                {"formula_id": formula_id, "at": time.time(), **({"customer": customer} if customer else {})})
            kept = self._saved  # the correction itself is saved already, and that is what the answer speaks of
            self._save_state()
            self._saved, self._refused = kept, False

    async def _tune_coefficients(self, data: Dict, params: Dict, customer: Optional[str] = None) -> Dict:
        formula_id = data.get("formula_id") or params.get("formula_id")
        execution_history = data.get("execution_history") or []
        if not isinstance(execution_history, list) or not all(
            isinstance(h, dict) and None not in (_number(h.get("predicted")), _number(h.get("actual"))) for h in execution_history
        ):
            return _error("execution_history must be a list of objects, each with a predicted and an actual number")

        unknown = self._not_recorded(formula_id, customer)
        if unknown:
            return unknown
        try:
            execution_history = [read_correction(one_call(h, None, (*CORRECTION, "ts")), "execution_history") for h in execution_history]
            for h in execution_history:
                if h.get("customer", customer) != customer:
                    raise ValueError(f"an entry is of the customer {h['customer']!r}, and this call {f'is for {customer!r}' if customer else 'names no customer'}")
            if formula_id:
                execution_history = [self._as_the_formula(formula_id, h, customer) for h in execution_history]
        except ValueError as why:
            return _error(f"execution_history: {why}")
        targets = [formula_id] if formula_id else list(self._formulas(customer))
        if execution_history and len(targets) > 1:
            return _error(f"give formula_id: the execution_history is of one formula, and {len(targets)} are recorded")
        limit, _least = self._limits(params)
        results = {}

        for fid in targets:
            formula = self._formulas(customer)[fid]
            samples = formula["samples"] + execution_history
            if len(samples) < 2:
                results[fid] = {"skipped": True, "reason": "insufficient samples"}
                continue
            coefficients, mae = self._fit_linear(samples)
            formula["coefficients"] = coefficients
            formula["last_mae"] = mae
            tier, promoted = self._compute_tier(formula, limit)
            if promoted:
                formula["tier"] = tier
            results[fid] = {
                "coefficients": coefficients,
                "mae": mae,
                "tier_level": formula["tier"],
                "promotion_flag": promoted,
                "tier_gated_by": formula["tier_gated_by"],
            }

        tuned = [v for v in results.values() if not v.get("skipped")]
        if not tuned:
            return _error("nothing was tuned: a formula needs at least 2 recorded corrections", tune_results=results, formulas_tuned=0)
        self._save_state()
        return {
            "status": "success",
            "tune_results": results,
            "formulas_tuned": len(tuned),
            "tier_level": list({v["tier_level"] for v in tuned}),
            "updated_coefficients": {k: v.get("coefficients", {}) for k, v in results.items()},
            "promotion_flag": any(v.get("promotion_flag") for v in results.values() if isinstance(v, dict)),
        }

    async def _evaluate_promotion(self, data: Dict, params: Dict, customer: Optional[str] = None) -> Dict:
        formula_id = data.get("formula_id") or params.get("formula_id")
        unknown = self._not_recorded(formula_id, customer)
        if unknown:
            return unknown
        limit, _least = self._limits(params)
        results = {}
        targets = [formula_id] if formula_id else list(self._formulas(customer))

        for fid in targets:
            formula = self._formulas(customer)[fid]
            old_tier = formula["tier"]
            tier, promoted = self._compute_tier(formula, limit)
            if promoted:
                formula["tier"] = tier
            credibility = self._update_credibility(fid, reason="promotion eval", customer=customer)
            results[fid] = {
                "old_tier": old_tier,
                "new_tier": formula["tier"],
                "promoted": promoted,
                "executions": formula["executions"],
                "sample_count": len(formula["samples"]),
                "tier_gated_by": formula["tier_gated_by"],
                "credibility": credibility,
            }

        self._save_state()
        return {
            "status": "success",
            "promotion_results": results,
            "tier_level": list({v["new_tier"] for v in results.values()}),
            "updated_coefficients": {},
            "promotion_flag": any(v["promoted"] for v in results.values()),
            "credibility_promotion_flag": any(
                v["credibility"]["promoted"] for v in results.values()
            ),
        }

    def _not_recorded(self, formula_id: Optional[str], customer: Optional[str]) -> Optional[Dict]:
        """The refusal when there is nothing recorded to work on."""
        whose = f" of the customer {customer!r}" if customer else " without a customer's name" if self._state.get("customers") else ""
        if formula_id and formula_id not in self._formulas(customer):
            return _error(f"no correction{whose} is recorded for {formula_id!r}")
        return None if self._formulas(customer) else _error(f"no correction{whose} is recorded yet")

    def _get_status(self, only: Optional[str], customer: Optional[str]) -> Dict:
        """Of every formula, or of the one that was named: whoever was given one formula does not see the others. The same
        for a customer; without one it is said that there are formulas of customers, and not whose."""
        formulas = {fid: f for fid, f in self._formulas(customer).items() if only in (None, fid)}
        apart = not customer and bool(self._state.get("customers"))
        summary = {}
        credibility_dist: Dict[str, int] = {}
        for fid, formula in formulas.items():
            cred = formula.get("credibility") or {}
            summary[fid] = {
                "tier": formula["tier"],
                "executions": formula["executions"],
                "samples": len(formula["samples"]),
                "coefficients": formula["coefficients"],
                "last_mae": formula.get("last_mae"),
                **{word: formula[word] for word in ("unit", "currency") if formula.get(word)},
                "credibility": cred,
            }
            cred_name = cred.get("tier_name")
            if cred_name:
                credibility_dist[cred_name] = credibility_dist.get(cred_name, 0) + 1
        tier_dist: Dict[str, int] = {}
        for f in formulas.values():
            t = f["tier"]
            tier_dist[t] = tier_dist.get(t, 0) + 1
        return {
            "status": "success",
            "total_formulas": len(formulas),
            "tier_distribution": tier_dist,
            "credibility_distribution": credibility_dist,
            "formula_summary": summary,
            "tier_level": list(tier_dist.keys()),
            "updated_coefficients": {},
            "promotion_flag": False,
            "kept_in": "a store that lasts" if getattr(self._store, "durable", True) else "memory only",
            **({"customer": customer} if customer else {}),
            **({"note": "what was recorded with a customer's name is not shown: name the customer"} if apart else {}),
        }

    def _reset_formula(self, formula_id: Optional[str], customer: Optional[str]) -> Dict:
        if not formula_id:
            return {"status": "error", "error": "formula_id required for reset"}
        unknown = self._not_recorded(formula_id, customer)
        if unknown:
            return unknown
        del self._formulas(customer)[formula_id]
        self._save_state()
        return {
            "status": "success",
            "formula_id": formula_id,
            "tier_level": "bronze",
            "updated_coefficients": {},
            "promotion_flag": False,
        }

    def _fit_linear(self, samples: List[Dict]) -> tuple:
        """The line actual = scale * predicted + bias with the least squared error, and its mean error as a share of the
        mean actual. Corrections that all start from one prediction draw no line: they give the scale alone."""
        xs, ys = ([float(s[key]) for s in samples] for key in ("predicted", "actual"))
        mean_x, mean_y = math.fsum(xs) / len(xs), math.fsum(ys) / len(ys)
        spread = math.fsum((x - mean_x) ** 2 for x in xs)
        if min(xs) == max(xs) or not spread:
            scale = mean_y / mean_x if mean_x else 1.0
            bias = 0.0 if mean_x else mean_y
        else:
            scale = math.fsum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / spread
            bias = mean_y - scale * mean_x
        error = math.fsum(abs(scale * x + bias - y) for x, y in zip(xs, ys))
        size = math.fsum(abs(y) for y in ys)
        # a bias smaller than the last place of the figures is what is left of the arithmetic, not a correction
        if abs(bias) <= 1e-12 * max(abs(mean_y), abs(scale * mean_x)):
            bias = 0.0
        share = error / size if size else float(error > 0)
        return {"scale": float(f"{scale:.10g}"), "bias": float(f"{bias:.10g}")}, round(share, 5)

    def _compute_tier(self, formula: Dict, limit: float) -> tuple:
        """The tier a formula has earned: enough runs AND an error under the limit.

        200 runs that are 40% out are no platinum formula. While the error is
        unknown or at the limit or above, nothing is promoted; a tier already
        held is kept. ``tier_gated_by`` says what holds the formula where it is
        (``mae_threshold``, ``exec_count``, or None at the top).
        """
        order = list(_TIERS)
        current = formula["tier"]
        error = formula.get("last_mae")

        earned = order[0]
        if error is not None and error < limit:
            earned = [tier for runs, tier in _TIER_RULES if formula["executions"] >= runs][-1]
            formula["tier_gated_by"] = None if earned == order[-1] else "exec_count"
        else:
            formula["tier_gated_by"] = "mae_threshold"
        if order.index(earned) <= order.index(current):
            return current, False
        return earned, True
