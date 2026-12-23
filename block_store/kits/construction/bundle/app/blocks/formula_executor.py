"""Formula Executor Block: the Store's face of the formulas in ``block_registry/formula_executor/kformulas``.

The formulas, their units, ranges and refusals are all in that folder, which is what a product copies. Here is only
what the Store itself adds: its block class, and code a caller brings along (``custom_code``), which runs in the
Store's sandbox, never bare.
"""

import logging
import os
import re
from typing import Any, Dict, Optional

from app.core.universal_base import UniversalBlock
from block_registry.formula_executor.kformulas import ask, list_formulas

logger = logging.getLogger(__name__)

#: Names a caller's code may use without importing them, as before, and the setting that allows each.
_READY_NAMES = {
    "math": ("import math", None),
    "np": ("import numpy as np", "allow_numpy"),
    "numpy": ("import numpy", "allow_numpy"),
    "sp": ("import sympy as sp", "allow_sympy"),
    "sympy": ("import sympy", "allow_sympy"),
}


class FormulaExecutorBlock(UniversalBlock):
    name = "formula_executor"
    version = "2.0.0"
    description = (
        "Runs a named formula for quantities, costs, payments, earned value or dates: converts units, refuses what is "
        "missing or out of range, and lists every default it used"
    )
    layer = 3
    tags = ["domain", "construction", "formula", "math", "code", "units", "sandbox"]
    requires = []

    default_config = {
        "max_code_lines": 50,
        "timeout_seconds": 10,
        "allow_sympy": True,
        "allow_numpy": True,
    }

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"formula_key": "concrete_volume", "input_values": {"length_m": 10, "width_m": 8, "thickness_m": "200 mm"}}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "execution_result", "type": "json", "label": "Result"},
                {"name": "unit", "type": "json", "label": "Unit"},
                {"name": "units", "type": "json", "label": "Unit of each figure"},
                {"name": "defaults_used", "type": "json", "label": "Defaults used"},
            ],
        },
        "quick_actions": [
            {"icon": "🧮", "label": "Calculate", "prompt": "Calculate concrete volume for a 10x8m slab, 200mm thick"},
            {"icon": "📚", "label": "Formula Library", "prompt": "Show all available construction formulas"},
            {"icon": "💰", "label": "Cost Formula", "prompt": "Calculate total cost from quantities and rates"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if input_data is not None and not isinstance(input_data, dict):
            return {"status": "error", "error": "give an object with formula_key and input_values"}
        request = {**params, **{k: v for k, v in (input_data or {}).items() if v is not None}}
        if request.get("action") in ("status", "health"):
            return {"status": "success", "ready": True, "total_formulas": list_formulas()["total_formulas"]}
        if request.get("action") in ("list", "describe") and not request.get("operation"):
            request["operation"] = request["action"]
        both = [source.get("input_values") for source in (params, input_data or {})]
        if all(v is None or isinstance(v, dict) for v in both):
            request["input_values"] = {**(both[0] or {}), **(both[1] or {})}

        code = request.get("custom_code")
        if code is not None and not request.get("formula_key"):
            if not isinstance(code, str) or not code.strip():
                return {"status": "error", "error": "custom_code is empty: give the code to run, or a formula_key"}
            if not isinstance(request["input_values"], dict):
                return {"status": "error", "error": "input_values must be an object of name -> value"}
            return await self._run_custom(code, request["input_values"], str(request.get("formula_description") or ""))
        return ask(request)

    async def _run_custom(self, code: str, variables: Dict, description: str) -> Dict:
        lines = [line for line in code.strip().splitlines() if line.strip()]
        max_lines = int(self.config.get("max_code_lines", 50))
        if len(lines) > max_lines:
            return {"status": "error", "error": f"Code too long: {len(lines)} lines (max {max_lines})"}
        timeout = int(self.config.get("timeout_seconds", 10))

        sandbox_url = os.getenv("SANDBOX_RUNNER_URL")
        if sandbox_url:
            answer = await self._exec_via_runner(
                sandbox_url, code=code, variables=variables, description=description, timeout_s=timeout,
            )
            if answer is not None:
                return answer
            # fall through on runner failure

        # The jailed runner of formula_executor_v2: no attribute reach, no imports beyond its list, a time limit.
        from app.blocks.formula_executor_v2 import _run_sandboxed_with_timeout

        ready = [
            line for name, (line, setting) in _READY_NAMES.items()
            if (setting is None or self.config.get(setting, True)) and re.search(rf"\b{name}\b", code)
        ]
        given = {k: v for k, v in variables.items() if isinstance(v, (int, float, str, bool, list, dict))}
        run = _run_sandboxed_with_timeout("\n".join([*ready, code]), given, timeout)
        if not run.success:
            return {"status": "error", "error": f"Execution error: {run.error}", "input_values": variables}
        if run.result is None:
            return {"status": "error", "error": "the code ran and set no result", "input_values": variables}
        return {
            "status": "success",
            "generated_code": code,
            "execution_result": run.result,
            "unit_validated_output": self._validate_units(run.result, variables, description),
            "input_values": variables,
            "description": description,
        }

    async def _exec_via_runner(
        self,
        url: str,
        *,
        code: str,
        variables: Dict,
        description: str,
        timeout_s: int,
    ):
        """POST to the sandbox runner and shape the response to match the
        in-process _execute_sandbox return value. Returns None on network /
        HTTP errors so the caller can fall back to in-process exec."""
        try:
            import httpx
        except ImportError:
            logger.warning("httpx not installed; cannot use SANDBOX_RUNNER_URL")
            return None

        # Only forward JSON-safe variable types; numpy arrays / sympy
        # symbols can't survive a JSON round-trip.
        safe_inputs = {
            k: v for k, v in (variables or {}).items()
            if isinstance(v, (int, float, str, bool, list, dict)) or v is None
        }

        payload = {
            "language": "python",
            "code": code,
            "input_values": safe_inputs,
            "timeout_s": int(timeout_s) if timeout_s else 10,
        }
        try:
            async with httpx.AsyncClient(timeout=payload["timeout_s"] + 5) as client:
                resp = await client.post(f"{url.rstrip('/')}/exec", json=payload)
        except (httpx.HTTPError, OSError) as e:
            logger.warning("sandbox runner network error: %s; falling back", e)
            return None

        if resp.status_code != 200:
            logger.warning(
                "sandbox runner returned %s; falling back",
                resp.status_code,
            )
            return None

        try:
            data = resp.json()
        except ValueError:
            logger.warning("sandbox runner returned non-JSON; falling back")
            return None

        if data.get("status") != "ok":
            return {
                "status": "error",
                "error": (
                    "Execution timeout"
                    if data.get("timed_out")
                    else (data.get("stderr") or "Execution error")
                ),
                "input_values": variables,
            }

        raw_result = data.get("result")
        # Pint unit validation still runs regardless of execution path.
        unit_output = self._validate_units(raw_result, variables, description)
        return {
            "status": "success",
            "generated_code": code,
            "execution_result": raw_result,
            "unit_validated_output": unit_output,
            "input_values": variables,
            "description": description,
        }

    # Pint can't parse "m3" — only "m**3" or "m^3". Map common construction
    # shorthand (and unicode superscripts) to Pint's syntax.
    _PINT_UNIT_ALIASES: Dict[str, str] = {
        "m3": "m**3",
        "m³": "m**3",
        "m2": "m**2",
        "m²": "m**2",
        "ft3": "ft**3",
        "ft³": "ft**3",
        "ft2": "ft**2",
        "ft²": "ft**2",
    }

    # Currencies aren't dimensional under Pint's default registry; treat
    # them as opaque tokens with same-unit-only equality checks.
    _CURRENCY_TOKENS = {"SAR", "USD", "EUR", "AED", "GBP", "JPY"}

    @classmethod
    def _normalise_unit_token(cls, token: str) -> str:
        token = token.strip()
        return cls._PINT_UNIT_ALIASES.get(token, token)

    @classmethod
    def _detect_target_unit(cls, description: str) -> Optional[str]:
        """Scan a free-text description for a recognised target unit token.

        Order matters: composite tokens (m³, m3, ft³…) are tried first so
        the bare 'm' / 'kg' fallbacks don't eat them. Bare letter tokens
        require a word boundary so 'compute' and 'time' don't accidentally
        match 'm'/'cm'.
        """
        import re

        if not description:
            return None

        composite = (
            "m³", "m3", "ft³", "ft3", "m²", "m2", "ft²", "ft2",
        )
        word_units = ("mm", "cm", "kg", "lb", "m")
        currencies = ("SAR", "USD", "EUR", "AED", "GBP", "JPY")

        desc_lower = description.lower()

        # Composite tokens — substring match is safe since they aren't
        # English words.
        for tok in composite:
            if tok.lower() in desc_lower:
                return tok

        # Currencies — case-sensitive, substring match.
        for tok in currencies:
            if tok in description:
                return tok

        # Word-boundary match for bare letter units so 'compute' doesn't
        # match 'm', and 'completed' doesn't match 'cm'.
        for tok in word_units:
            if re.search(rf"\b{re.escape(tok)}\b", desc_lower):
                return tok

        return None

    def _validate_units(self, result: Any, variables: Dict, description: str) -> Dict:
        """Dimensional unit check using Pint.

        Accepts ``result`` as either a quantity-shaped dict
        ``{"value": <number>, "unit": <str>}`` or a raw scalar.

        Returns a dict with keys: unit_check, result_unit, target_unit,
        result_in_target, reason. ``unit_check`` is one of:
          - "ok"          — result and target are dimensionally compatible
          - "mismatch"    — incompatible dimensions
          - "no_target"   — couldn't infer a target unit from description
          - "skipped"     — Pint not installed or non-quantity input
        """
        # Lazy import — block must still load if Pint isn't on PYTHONPATH.
        try:
            import pint
        except ImportError:
            return {
                "unit_check": "skipped",
                "result_unit": None,
                "target_unit": None,
                "result_in_target": None,
                "reason": "pint not installed",
            }

        target_token = self._detect_target_unit(description or "")

        # Only quantity-shaped dicts get the full dimensional check.
        if not (isinstance(result, dict) and "value" in result and "unit" in result):
            return {
                "unit_check": "skipped",
                "result_unit": None,
                "target_unit": target_token,
                "result_in_target": None,
                "reason": "result is not a {value, unit} quantity",
            }

        result_unit_raw = str(result.get("unit", "")).strip()
        try:
            result_value = float(result.get("value"))
        except (TypeError, ValueError):
            return {
                "unit_check": "skipped",
                "result_unit": result_unit_raw or None,
                "target_unit": target_token,
                "result_in_target": None,
                "reason": "result value is not numeric",
            }

        if target_token is None:
            return {
                "unit_check": "no_target",
                "result_unit": result_unit_raw or None,
                "target_unit": None,
                "result_in_target": None,
                "reason": "no recognisable target unit in description",
            }

        # Currency: same-token equality, no Pint conversion.
        if target_token in self._CURRENCY_TOKENS or result_unit_raw.upper() in self._CURRENCY_TOKENS:
            ok = result_unit_raw.upper() == target_token.upper()
            return {
                "unit_check": "ok" if ok else "mismatch",
                "result_unit": result_unit_raw or None,
                "target_unit": target_token,
                "result_in_target": result_value if ok else None,
                "reason": (
                    "currency tokens match"
                    if ok
                    else f"currency mismatch: result {result_unit_raw!r} vs target {target_token!r}"
                ),
            }

        # Dimensional check via Pint.
        ureg = pint.UnitRegistry()
        try:
            result_unit = ureg.Unit(self._normalise_unit_token(result_unit_raw))
        except Exception as e:
            return {
                "unit_check": "skipped",
                "result_unit": result_unit_raw or None,
                "target_unit": target_token,
                "result_in_target": None,
                "reason": f"pint could not parse result unit {result_unit_raw!r}: {e}",
            }

        try:
            target_unit = ureg.Unit(self._normalise_unit_token(target_token))
        except Exception as e:
            return {
                "unit_check": "skipped",
                "result_unit": result_unit_raw or None,
                "target_unit": target_token,
                "result_in_target": None,
                "reason": f"pint could not parse target unit {target_token!r}: {e}",
            }

        quantity = ureg.Quantity(result_value, result_unit)
        if quantity.dimensionality != target_unit.dimensionality:
            return {
                "unit_check": "mismatch",
                "result_unit": str(result_unit),
                "target_unit": str(target_unit),
                "result_in_target": None,
                "reason": (
                    f"dimensional mismatch: result is {quantity.dimensionality}, "
                    f"target is {target_unit.dimensionality}"
                ),
            }

        try:
            converted = quantity.to(target_unit)
        except Exception as e:
            return {
                "unit_check": "mismatch",
                "result_unit": str(result_unit),
                "target_unit": str(target_unit),
                "result_in_target": None,
                "reason": f"conversion failed: {e}",
            }

        return {
            "unit_check": "ok",
            "result_unit": str(result_unit),
            "target_unit": str(target_unit),
            "result_in_target": float(converted.magnitude),
            "reason": f"converted to {target_unit}",
        }
