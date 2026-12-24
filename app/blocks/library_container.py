"""Library Container Block — formula-backend registry.

Layer 4 block that wraps four scientific/finance Python libraries behind a
single async interface so other blocks (and the SPA) can:

  - probe which backends are installed (``list_backends``);
  - browse a curated catalogue of construction-domain formulas
    (``formula_catalogue``);
  - evaluate an expression against a chosen backend (``evaluate``).

Every backend imports lazily at the call site, so a missing dependency
surfaces as a structured error instead of an ImportError at module load.
That matters because CoolProp and QuantLib-Python are heavy native deps
that may legitimately be absent in slim deploys (Render Starter, CI).

WHAT ``evaluate`` WORKS OUT
---------------------------
Always: this block's own catalogue formulas, and a sum of numbers, ``+ - * /
// % ** ^``, brackets and names whose values are given as numbers (for pint
also as a figure with its unit, "0.05 m**3/s"). A parser that knows nothing
else reads it; no text is run.

Everything else, such as ``solve(...)`` or "100 meter / 2 second", is read by
the library itself, and sympy reads text as Python. It runs only where the
operator has set ``SANDBOX_ALLOW_IN_PROCESS=1``, in a child process with a
time limit (app/core/sandbox.py). The separate runner cannot take it: it has
Python's own library only.
"""

from __future__ import annotations

import ast
import importlib.util
import math
import operator
import re
from typing import Any, Dict, List, Optional

from app.core.http_errors import UNAVAILABLE
from app.core.sandbox import IN_PROCESS_SETTING, NOT_RUN, run_here
from app.core.one_call import NotOneCall, one_call
from app.core.universal_base import UniversalBlock


_BACKEND_NAMES = ("sympy", "pint", "coolprop", "quantlib")


def _backend_status(name: str) -> Dict[str, Any]:
    """Return ``{name, available, version}`` for a single backend."""
    try:
        if name == "sympy":
            import sympy  # type: ignore
            return {"name": name, "available": True, "version": getattr(sympy, "__version__", "unknown")}
        if name == "pint":
            import pint  # type: ignore
            return {"name": name, "available": True, "version": getattr(pint, "__version__", "unknown")}
        if name == "coolprop":
            import CoolProp  # type: ignore
            return {"name": name, "available": True, "version": getattr(CoolProp, "__version__", "unknown")}
        if name == "quantlib":
            import QuantLib  # type: ignore
            return {"name": name, "available": True, "version": getattr(QuantLib, "__version__", "unknown")}
    except Exception:
        return {"name": name, "available": False, "version": None}
    return {"name": name, "available": False, "version": None}


# Curated catalogue of illustrative formulas — one per backend, plus a few
# extras to give the SPA something to render. Each entry is keyed by a slug
# so the formula_executor can dispatch by name.
_FORMULA_CATALOGUE: List[Dict[str, Any]] = [
    {
        "name": "concrete_mix_water_cement_ratio",
        "backend": "sympy",
        "description": "Solve W/C ratio for target compressive strength via Abrams' law.",
        "expression": "k1 / k2 ** wc_ratio",
        "sample_input": {"k1": 96.5, "k2": 8.2, "wc_ratio": 0.5},
        "unit": "MPa",
    },
    {
        "name": "earned_value_eac",
        "backend": "sympy",
        "description": "Estimate-at-Completion from BAC and CPI.",
        "expression": "bac / cpi",
        "sample_input": {"bac": 1_000_000, "cpi": 0.85},
        "unit": "USD",
    },
    {
        "name": "pipe_flow_velocity",
        "backend": "pint",
        "description": "Linear velocity from volumetric flow rate and pipe area.",
        "expression": "flow / area",
        "sample_input": {"flow": "0.05 m**3/s", "area": "0.01 m**2"},
        "unit": "m/s",
    },
    {
        "name": "hvac_water_density",
        "backend": "coolprop",
        "description": "Density of liquid water at temperature/pressure (CoolProp PropsSI).",
        "expression": "PropsSI('D','T',T,'P',P,'Water')",
        "sample_input": {"T": 298.15, "P": 101325},
        "unit": "kg/m**3",
    },
    {
        "name": "refrigerant_enthalpy",
        "backend": "coolprop",
        "description": "Specific enthalpy of R134a at given temperature/pressure.",
        "expression": "PropsSI('H','T',T,'P',P,'R134a')",
        "sample_input": {"T": 273.15, "P": 200_000},
        "unit": "J/kg",
    },
    {
        "name": "present_value_simple",
        "backend": "quantlib",
        "description": "Illustrative present-value via QuantLib SimpleQuote.",
        "expression": "quote_value",
        "sample_input": {"quote_value": 950_000.0},
        "unit": "USD",
    },
]


#: A sum longer than this is not one a person wrote; it also keeps the parser's work small.
_LONGEST_SUM = 200
_SECONDS = 10
_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow, ast.UAdd: operator.pos, ast.USub: operator.neg,
}
_UNIT = r"[A-Za-zµ°]+(?:(?:\*\*|\^)-?\d)?"
_FIGURE_WITH_UNIT = re.compile(rf"\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d{{1,3}})?)\s*({_UNIT}(?:\s*[*/]\s*{_UNIT})*)\s*")


class _NotASum(Exception):
    """The text holds more than numbers, operators, brackets and given names."""


def _parse_sum(expression: str, names: Any) -> ast.expr:
    if len(expression) > _LONGEST_SUM:
        raise _NotASum
    try:
        tree = ast.parse(expression.strip().replace("^", "**"), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise _NotASum from None
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            continue
        if isinstance(node, ast.Name) and node.id in names:
            continue
        if isinstance(node, (ast.BinOp, ast.UnaryOp)) and type(node.op) in _OPERATORS:
            continue
        if not isinstance(node, (ast.operator, ast.unaryop, ast.expr_context)):
            raise _NotASum
    return tree


def _work_sum(node: ast.expr, values: Dict[str, Any]) -> Any:
    """Floats throughout: a power of whole numbers could grow without end, a float overflows at once."""
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.UnaryOp):
        return _OPERATORS[type(node.op)](_work_sum(node.operand, values))
    return _OPERATORS[type(node.op)](_work_sum(node.left, values), _work_sum(node.right, values))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) <= 1e308


def _given_values(variables: Dict[str, Any], ureg: Any) -> Dict[str, Any]:
    """The names' values as floats, or as figures with units where there is a registry to read them; the others are left out."""
    values: Dict[str, Any] = {}
    for name, value in variables.items():
        if _is_number(value):
            values[name] = float(value)
        elif ureg is not None and isinstance(value, str) and len(value) <= 80 and (read := _FIGURE_WITH_UNIT.fullmatch(value)):
            values[name] = ureg.Quantity(float(read.group(1)), ureg.Unit(read.group(2)))
    return values


#: What each library is given to read, in the child process. The caller's text is a value here, except for the two
#: libraries whose expressions are themselves calls.
_READ_BY_THE_LIBRARY = {
    "sympy": """import sympy
found = sympy.sympify(expression)
if isinstance(found, sympy.Basic):
    for name, value in variables.items():
        found = found.subs(sympy.Symbol(name), value)
try:
    number = float(found)
except (TypeError, ValueError):
    number = None
result = {"result": str(found) if number is None else number, "raw": str(found)}
""",
    "pint": """import pint
ureg = pint.UnitRegistry()
named = {}
for name, value in variables.items():
    named[name] = ureg.Quantity(value) if isinstance(value, str) else value
found = ureg.Quantity(ureg.parse_expression(expression, **named))
result = {"magnitude": float(found.magnitude), "unit": str(found.units), "dimensionality": str(found.dimensionality)}
""",
    "coolprop": "from CoolProp.CoolProp import PropsSI\nresult = {{'result': (\n{expression}\n)}}\n",
    "quantlib": "import QuantLib as ql\nquote_value = variables.get('quote_value', 0.0)\nquote = ql.SimpleQuote(float(quote_value))\n"
                "result = {{'result': (\n{expression}\n)}}\n",
}
_MODULES = {"sympy": "sympy", "pint": "pint", "coolprop": "CoolProp", "quantlib": "QuantLib"}


class LibraryContainerBlock(UniversalBlock):
    """Registry of formula backends + curated construction-domain formulas."""

    name = "library_container"
    version = "1.0"
    description = "Formula backend registry: SymPy, Pint, CoolProp, QuantLib"
    layer = 4
    tags = ["library", "formula", "construction", "domain", "registry"]
    requires: List[str] = []

    default_config: Dict[str, Any] = {}

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": (
                '{"action": "evaluate", "backend": "sympy", '
                '"expression": "a + b", "variables": {"a": 1, "b": 2}}'
            ),
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "backend", "type": "string", "label": "Backend"},
                {"name": "available", "type": "boolean", "label": "Available"},
                {"name": "version", "type": "string", "label": "Version"},
                {"name": "result", "type": "any", "label": "Result"},
            ],
        },
        "quick_actions": [
            {"icon": "📚", "label": "List backends",
             "prompt": '{"action": "list_backends"}'},
            {"icon": "📐", "label": "Catalogue",
             "prompt": '{"action": "formula_catalogue"}'},
            {"icon": "🧮", "label": "Evaluate",
             "prompt": '{"action": "evaluate", "backend": "sympy", "expression": "a + b", "variables": {"a": 1, "b": 2}}'},
        ],
    }

    server_words = ()  # a word it does not know is refused, the server's too
    takes = ("action", "backend", "expression", "variables")

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        try:
            data = one_call(input_data, params, self.takes)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}

        # what there is to work out is worked out, or refused: a list of the backends would be no answer to it
        given = sorted(set(data) - {"action"})
        action = data.get("action") or ("evaluate" if given else "list_backends")
        if given and action in ("status", "health", "list_backends", "formula_catalogue"):
            return {"status": "error", "error": f"{action} does not take {', '.join(given)}"}
        # Health check used by the platform's wake-up probe.
        if action in ("status", "health"):
            return {"status": "success", "ready": True}

        if action == "list_backends":
            return self._list_backends()
        if action == "formula_catalogue":
            return self._formula_catalogue()
        if action == "evaluate":
            backend, expression, variables = data.get("backend"), data.get("expression"), data.get("variables") or {}
            if not backend:
                return {"status": "error", "error": "Missing 'backend' (one of sympy/pint/coolprop/quantlib)"}
            if expression is None:
                return {"status": "error", "error": "Missing 'expression'"}
            if not isinstance(backend, str) or backend.lower().strip() not in _BACKEND_NAMES:
                return {"status": "error", "error": f"Unknown backend {backend!r}"}
            if _is_number(expression):
                expression = repr(expression)
            if not isinstance(expression, str) or not expression.strip():
                return {"status": "error", "error": "'expression' must be text, and not only spaces"}
            if not isinstance(variables, dict) or not all(isinstance(k, str) and k.isidentifier() for k in variables):
                return {"status": "error", "error": "'variables' must be an object of name -> value"}
            return await self._evaluate(backend.lower().strip(), expression.strip(), variables)

        return {"status": "error", "error": f"Unknown action {action!r}"}

    # ── action handlers ─────────────────────────────────────────────────

    def _list_backends(self) -> Dict[str, Any]:
        backends = [_backend_status(name) for name in _BACKEND_NAMES]
        return {
            "status": "success",
            "action": "list_backends",
            "backends": backends,
            "total": len(backends),
            "available": sum(1 for b in backends if b["available"]),
        }

    def _formula_catalogue(self) -> Dict[str, Any]:
        return {
            "status": "success",
            "action": "formula_catalogue",
            "formulas": list(_FORMULA_CATALOGUE),
            "total": len(_FORMULA_CATALOGUE),
        }

    async def _evaluate(self, backend: str, expression: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        if importlib.util.find_spec(_MODULES[backend]) is None:
            return {"status": "error", "backend": backend, "error": f"Backend {backend} not installed", "error_kind": UNAVAILABLE}
        said = {"backend": backend, "expression": expression}
        try:
            return {"status": "success", **said, **self._work_out(backend, expression, variables)}
        except _NotASum:
            pass  # more than a sum: the library itself has to read it, below
        except Exception as e:  # noqa: BLE001 - division by zero, units that do not go together, a figure too large
            return {"status": "error", **said, "error": f"{backend} evaluation failed: {e or type(e).__name__}"}

        script = _READ_BY_THE_LIBRARY[backend]
        given: Dict[str, Any] = {"variables": variables}
        if backend in ("sympy", "pint"):
            given["expression"] = expression
        else:
            script, given = script.format(expression=expression), {**variables, "variables": variables}
        run = await run_here(script, given, _SECONDS)
        if run.error_type == NOT_RUN:
            return {
                "status": "error", **said, "error_kind": UNAVAILABLE,
                "error": "This is not a plain sum of numbers, operators and given names, and to have a library read a caller's text can "
                         f"run it as code. The operator can set {IN_PROCESS_SETTING}=1 to allow that on this machine, where such text "
                         "can reach what the server can. The separate runner cannot take it: it has Python's own library only",
            }
        if not run.success or not isinstance(run.result, dict):
            return {"status": "error", **said, "error": f"{backend} evaluation failed: {run.error}"}
        return {"status": "success", **said, **run.result}

    @staticmethod
    def _work_out(backend: str, expression: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        """A sum, or one of the catalogue's own formulas. _NotASum when it is neither."""
        ureg = None
        if backend == "pint":
            import pint
            ureg = pint.UnitRegistry()
        values = _given_values(variables, ureg)
        own = next((f["expression"] for f in _FORMULA_CATALOGUE if f["backend"] == backend and f["expression"] == expression), None)
        if own is not None and backend == "coolprop":
            from CoolProp.CoolProp import PropsSI
            missing = [name for name in ("T", "P") if name not in values]
            if missing:
                raise ValueError(f"{', '.join(missing)} must be given as a number")
            found: Any = eval(own, {"__builtins__": {}}, {**values, "PropsSI": PropsSI})  # noqa: S307 - the catalogue's own text
        else:
            found = _work_sum(_parse_sum(expression, values), values)
        if ureg is not None and hasattr(found, "magnitude"):
            if not math.isfinite(found.magnitude):
                raise ValueError("there is no finite answer")
            return {"magnitude": float(found.magnitude), "unit": str(found.units), "dimensionality": str(found.dimensionality)}
        if isinstance(found, complex) or not math.isfinite(found):
            raise ValueError("there is no finite answer in real numbers")
        return {"result": float(found), **({"raw": str(found)} if backend == "sympy" else {})}
