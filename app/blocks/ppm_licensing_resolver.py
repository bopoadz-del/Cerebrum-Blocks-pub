"""PPM + Licensing Compliance Resolver â€” refuse-by-design statutory floor,
ported from <private-repo> ``reasoning/ppm_resolver.py`` +
``reasoning/licensing.py`` + ``reasoning/market_router.py`` +
``reasoning/guard.py``.

No market's rules stand in this code. The market sets, their source record and
every market's licences, prerequisites and statutory PPM floor are the
product's data: a JSON document named in the config (markets_path) or in
PPM_MARKETS_PATH. Without it every market is refused, and a market the data
gives no rules for is refused with that reason; no other market's rules
stand in.

Ported:
- guard_request(): only the markets the data names are served, its
  unsupported ones refused; Aconex/Procore/BIM source systems are refused.
- MarketRouter.normalize/licensing_pack/ppm_pack over the product's data.
- PPMResolver.resolve(): a frequency table that claims to be authoritative
  is refused; an unnamed operator SOP is refused ('Frequencies are never
  estimated from the sheet.'); an asset outside the market's statutory floor
  is refused unless the data says otherwise (refuse_outside_floor). An
  issued work order is stored, and work_orders lists them.
- LicensingEngine.evaluate(): three-valued fold (FAIL > UNPROVABLE > PASS,
  from reasoning/evidence.py combine_verdicts) over the real prerequisite
  graph; the master pacer is the unfinished licence the data names first
  (pacer_first), else the blocking licence with the most missing
  prerequisites. Computed, never looked up.
- The data's own source record (evidence class, status, caveat) on every
  emitted work order and evaluation.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.own_answer import own_answer
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "ppm_licensing_resolver", "status": status, "result": result, "error": error, "detail": detail}


# ---------------------------------------------------------------- sheet.py

def evidence(scope: Dict[str, Any]) -> Dict[str, Any]:
    """What the product's market data says of where its rules come from, on every answer drawn from them."""
    source = scope.get("source") or {}
    return {
        "evidence_class": source.get("evidence_class"),
        "source": source.get("origin"),
        "document_status": source.get("document_status"),
        "caveat": source.get("note"),
    }


# ---------------------------------------------------------------- evidence.py (fold)

class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNPROVABLE = "UNPROVABLE"


def combine_verdicts(verdicts: Iterable[Verdict]) -> Verdict:
    """FAIL beats UNPROVABLE beats PASS (conservative three-valued fold)."""
    values = list(verdicts)
    if any(v is Verdict.FAIL for v in values):
        return Verdict.FAIL
    if any(v is Verdict.UNPROVABLE for v in values):
        return Verdict.UNPROVABLE
    if values and all(v is Verdict.PASS for v in values):
        return Verdict.PASS
    return Verdict.UNPROVABLE


# ---------------------------------------------------------------- guard.py

# Market scope and every market's rules are the product's data, never this block's: a JSON document named in the
# block's config (markets_path) or in PPM_MARKETS_PATH. It carries the market sets, their source record, and under
# "markets" each market's licensing (licenses, prerequisites, pacer_first, soft_opening_gates) and PPM floor (duties,
# tasks). A market the data gives no rules for is refused, and no other market's rules stand in.
MARKETS_ENV = "PPM_MARKETS_PATH"
NO_MARKET_DATA = ("no market data: the product gives its own in markets_path or PPM_MARKETS_PATH; "
                  "this block holds no market's rules")


def load_market_scope(path: Optional[Path] = None) -> Dict[str, Any]:
    """The whole market scope: sets, alias -> canonical market, labels, and each market's rules."""
    named = path or os.getenv(MARKETS_ENV)
    if not named:
        raise GuardError("market_data_missing", NO_MARKET_DATA)
    path = Path(named)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GuardError("market_data_missing", f"the market data {path.name} cannot be read ({type(exc).__name__})") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: market data is an object")
    source = doc.get("source")
    if not isinstance(source, dict) or not source.get("origin"):
        raise ValueError(f"{path}: market sets carry no source record")
    sets = []
    for key in ("demo_markets", "unsupported_markets"):
        value = doc.get(key, [])
        if not isinstance(value, list):
            raise ValueError(f"{path}: {key} must be a list of market codes, got {type(value).__name__}")
        codes = set()
        for m in value:
            if not isinstance(m, str) or not m.strip():
                raise ValueError(f"{path}: {key} holds a blank or non-string market code: {m!r}")
            codes.add(m.strip().lower())
        sets.append(codes)
    demo, unsupported = sets
    if not demo:
        raise ValueError(f"{path}: no demo markets declared")
    if demo & unsupported:
        raise ValueError(f"{path}: markets both demo and unsupported: {sorted(demo & unsupported)}")
    aliases = {str(k).strip().lower(): str(v).strip().lower()
               for k, v in (doc.get("market_aliases") or {}).items()}
    for code in demo | unsupported:
        aliases.setdefault(code, code)
    labels = {str(k).lower(): str(v) for k, v in (doc.get("market_labels") or {}).items()}
    markets = doc.get("markets") or {}
    if not isinstance(markets, dict) or any(not isinstance(v, dict) for v in markets.values()):
        raise ValueError(f"{path}: markets must be an object of market -> its rules")
    return {
        "demo": demo,
        "unsupported": unsupported,
        "aliases": aliases,
        "labels": labels,
        "markets": {str(k).strip().lower(): v for k, v in markets.items()},
        "source": {**source, "path": str(path)},
    }


def load_markets(path: Optional[Path] = None) -> Tuple[set, set, Dict[str, Any]]:
    """Return (demo markets, unsupported markets, source record)."""
    scope = load_market_scope(path)
    return scope["demo"], scope["unsupported"], scope["source"]


def _label(scope: Dict[str, Any], code: str) -> str:
    canon = scope["aliases"].get(code, code)
    return scope["labels"].get(canon, canon)


def _supported_labels(scope: Dict[str, Any]) -> List[str]:
    seen: List[str] = []
    for code in sorted(scope["demo"]):
        label = _label(scope, code)
        if label not in seen:
            seen.append(label)
    return sorted(seen)


def market_messages(scope: Dict[str, Any], code: str) -> Dict[str, str]:
    labels = _supported_labels(scope)
    return {
        "unsupported": f"{_label(scope, code)} is unsupported and stripped. "
                       f"Supported markets: {' and '.join(labels)} only.",
        "not_demo": f"Pilot demo fixtures are {' + '.join(labels)} only.",
        "not_supported": f"Supported markets: {' and '.join(labels)} only.",
    }


FORBIDDEN_SOURCES = {"aconex", "procore", "bim", "bim_ifc", "navisworks", "revit"}


class GuardError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> Dict[str, Any]:
        return {"refused": True, "code": self.code, "message": self.message}


def guard_request(
    *,
    market: Optional[str] = None,
    source_system: Optional[str] = None,
    asset_sources: Optional[Iterable[str]] = None,
    construction_pm: bool = False,
    demo_only: bool = False,
    markets_path: Optional[Path] = None,
) -> None:
    if market:
        scope = load_market_scope(markets_path)  # the product's, read per call
        demo, unsupported = scope["demo"], scope["unsupported"]
        code = market.strip().lower()
        msg = market_messages(scope, code)
        if code in unsupported:
            raise GuardError(
                "market_unsupported",
                msg["unsupported"],
            )
        if demo_only and code not in demo:
            raise GuardError(
                "market_not_demo_geography",
                msg["not_demo"],
            )
        if code not in demo:
            raise GuardError(
                "market_unsupported",
                msg["not_supported"],
            )
    if construction_pm:
        raise GuardError(
            "construction_pm_out_of_scope",
            "Aconex/Procore/BIM parse is out of scope. Use CSV/JSON/CMMS ingest.",
        )
    sources = [source_system] if source_system else []
    if asset_sources:
        sources.extend([asset_sources] if isinstance(asset_sources, str) else asset_sources)
    for src in sources:
        if not isinstance(src, str):
            raise GuardError("source_not_a_name", f"A source is a name in text, not {type(src).__name__}.")
        if src.strip().lower() in FORBIDDEN_SOURCES:
            raise GuardError(
                "construction_pm_out_of_scope",
                f"Source {src!r} is construction-PM/BIM and is refused.",
            )


# ---------------------------------------------------------------- market_router.py

class MarketRouter:
    """Routes a market to its rules. Aliases, labels and every market's rules come from the product's market data,
    read at each call."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path

    def scope(self) -> Dict[str, Any]:
        return load_market_scope(self.path)

    def normalize(self, market: Optional[str], *, demo_only: bool = False) -> str:
        scope = self.scope()
        code = (market or "generic").lower().strip()
        guard_request(market=code, demo_only=demo_only, markets_path=scope["source"]["path"])
        canon = scope["aliases"].get(code, code)
        if canon in {scope["aliases"].get(c, c) for c in scope["demo"]}:
            return canon
        raise GuardError("market_unsupported", market_messages(scope, code)["not_supported"])

    def rules(self, market: Optional[str], kind: str) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
        """The market's code, its rules of this kind, and the scope; refused where the data gives none."""
        code = self.normalize(market)
        scope = self.scope()
        rules = (scope["markets"].get(code) or {}).get(kind)
        if not isinstance(rules, dict) or not rules:
            raise GuardError("market_data_missing", f"{_label(scope, code)} has no {kind} rules in the product's market data; "
                                                    "no other market's rules stand in")
        return code, rules, scope

    def licensing_pack(self, market: Optional[str]) -> Dict[str, Any]:
        code, rules, scope = self.rules(market, "licensing")
        if not isinstance(rules.get("licenses"), list) or not rules["licenses"]:
            raise GuardError("market_data_missing", f"{_label(scope, code)} has no licenses in the product's market data")
        return {
            "market": code,
            "licenses": rules["licenses"],
            "prerequisites": rules.get("prerequisites") or {},
            "pacer_first": rules.get("pacer_first"),
            "soft_opening_gates": rules.get("soft_opening_gates"),
            **evidence(scope),
        }

    def ppm_pack(self, market: Optional[str]) -> Dict[str, Any]:
        code, rules, scope = self.rules(market, "ppm")
        return {"market": code, "layer": "statutory_floor", **rules, **evidence(scope)}


# ---------------------------------------------------------------- ppm_resolver.py

class PPMRefuse(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> Dict[str, Any]:
        return {"refused": True, "code": self.code, "message": self.message}


@dataclass
class PPMWorkOrder:
    task_id: str
    asset_type: str
    market: str
    sop_present: bool
    authority: str
    statutory_duty: Optional[str] = None
    cadence_days: Optional[int] = None
    cadence_authoritative: bool = False
    evidence: Optional[Dict[str, Any]] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "asset_type": self.asset_type,
            "cadence_days": self.cadence_days,
            "cadence_authoritative": False,
            "cadence_note": "Frequency is not estimated. Refer to the named operator SOP and the statute.",
            "market": self.market,
            "sop_present": self.sop_present,
            "authority": self.authority,
            "statutory_duty": self.statutory_duty,
            "status": "issued",
            **(self.evidence or {}),
        }


class PPMResolver:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.router = MarketRouter(path)

    def _duty_for(self, pack: Dict[str, Any], asset_type: str) -> Optional[Dict[str, Any]]:
        for duty in pack.get("duties") or []:
            if asset_type in (duty.get("asset_types") or []):
                return duty
        return None

    def resolve(
        self,
        *,
        market: str,
        asset_type: str,
        operator_sop: Optional[str],
        task_id: Optional[str] = None,
    ) -> PPMWorkOrder:
        pack = self.router.ppm_pack(market)
        code = pack["market"]
        proof = {k: pack.get(k) for k in ("evidence_class", "source", "document_status", "caveat")}
        if pack.get("authoritative_frequencies"):
            raise PPMRefuse(
                "generic_frequency_refused",
                "A generic frequency table cannot be treated as authoritative.",
            )

        tasks = pack.get("tasks") or []
        match = None
        for row in tasks:
            if task_id and row["id"] == task_id:
                match = row
                break
            if row.get("asset_type") == asset_type:
                match = row
                break
        duty = self._duty_for(pack, asset_type)

        if match is None and duty is None and pack.get("refuse_outside_floor", True):
            raise PPMRefuse(
                "statutory_missing",
                f"No statutory-floor duty for asset_type={asset_type!r} in "
                f"{_label(self.router.scope(), code)} in the product's market data.",
            )

        named = operator_sop and operator_sop.strip() and len(operator_sop.strip()) > 8
        if not named:
            raise PPMRefuse(
                "sop_missing",
                "Named operator SOP is required. See domain_kit/ppm/operator_sop/README.md. "
                "Frequencies are never estimated from the sheet.",
            )

        if match:
            return PPMWorkOrder(
                task_id=match["id"],
                asset_type=match.get("asset_type", asset_type),
                market=code,
                sop_present=True,
                authority=match.get("authority", "operator_sop"),
                statutory_duty=match.get("statutory_duty") or (duty or {}).get("id"),
                evidence=proof,
            )
        return PPMWorkOrder(
            task_id=task_id or (duty or {}).get("legacy_task_id") or f"PPM-{asset_type.upper()}",
            asset_type=asset_type,
            market=code,
            sop_present=True,
            authority=(duty or {}).get("authority", "operator_sop"),
            statutory_duty=(duty or {}).get("id"),
            evidence=proof,
        )


# ---------------------------------------------------------------- licensing.py

class LicensingEngine:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.router = MarketRouter(path)

    def evaluate(self, market: str, satisfied: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """`satisfied` maps license/prereq id -> PASS|FAIL|UNPROVABLE.

        A license is what is said of it folded with every prerequisite's own
        verdict: FAIL over UNPROVABLE over PASS. One nobody spoke of is not PASS
        because its prerequisites are, and one said to be PASS is not while a
        prerequisite fails or is unproven."""
        pack = self.router.licensing_pack(market)
        satisfied = {k: v.upper() for k, v in (satisfied or {}).items()}
        results: List[Dict[str, Any]] = []
        mapped = pack.get("prerequisites") or {}
        needs = {
            lic["id"]: list(dict.fromkeys([*(lic.get("prerequisites") or []), *mapped.get(lic["id"], [])]))
            for lic in pack["licenses"]
        }
        known = {*needs, *mapped, *(item for items in (*needs.values(), *mapped.values()) for item in items)}
        strange = sorted(str(k) for k in satisfied if k not in known)
        if strange:
            raise PPMRefuse("unknown_id", f"No license or prerequisite of this market has the id {', '.join(strange)}.")

        def verdict(item: str) -> Verdict:
            said = Verdict(satisfied[item]) if item in satisfied else Verdict.UNPROVABLE
            return combine_verdicts([said, *(verdict(n) for n in needs.get(item, []))])

        for lic in pack["licenses"]:
            missing = [item for item in needs[lic["id"]] if item not in satisfied]
            own = verdict(lic["id"])
            results.append(
                {
                    "id": lic["id"],
                    "name": lic["name"],
                    "verdict": own.value,
                    "missing_prerequisites": missing,
                    "optional": bool(lic.get("optional")),
                }
            )
        blocking = [r for r in results if r["verdict"] != "PASS" and not r["optional"]]
        overall = combine_verdicts(Verdict(r["verdict"]) for r in results if not r["optional"])
        # Which licence paces first, and which gate the soft opening, are the market data's to say.
        first = pack.get("pacer_first") if isinstance(pack.get("pacer_first"), dict) else {}
        first_rows = [r for r in results if r["id"] == first.get("id")]
        pacer = None
        if first_rows and first_rows[0]["verdict"] != "PASS":
            pacer = first_rows[0]["id"]
        elif blocking:
            pacer = max(blocking, key=lambda r: len(r["missing_prerequisites"]))["id"]
        gates = pack.get("soft_opening_gates")
        proof = {k: pack.get(k) for k in ("evidence_class", "source", "document_status", "caveat")}
        return {
            "market": pack["market"],
            "overall": overall.value,
            "licenses": results,
            # None where the market data names no gate of the soft opening: not said, never assumed.
            "soft_opening_blocked": None if gates is None else any(r["id"] in set(gates) and r["verdict"] != "PASS" for r in results),
            "blocking": blocking,
            "master_pacer": {
                "license_id": pacer,
                "kind": first.get("kind", "first") if pacer and pacer == first.get("id") else "licensing_path",
                "method": "computed_from_prerequisite_graph",
                **proof,
            },
            **proof,
        }


class PpmLicensingResolverBlock(UniversalBlock):
    """Refuse-by-design PPM/licensing resolver ported from <private-repo>."""

    name = "ppm_licensing_resolver"
    version = "1.0.0"
    description = (
        "PPM + licensing compliance resolver ported from <private-repo> "
        "reasoning/ppm_resolver.py + licensing.py + market_router.py + guard.py. "
        "Every market's rules are the product's data (markets_path, or "
        "PPM_MARKETS_PATH): the markets it serves and refuses, each market's "
        "licences and prerequisites, and its statutory PPM floor. Without that "
        "data every market is refused; a market it gives no rules for is "
        "refused with that reason. Aconex/Procore/BIM sources refused, "
        "frequency tables refused as authority, unnamed operator SOP refused "
        "(frequencies are never estimated from the sheet), an issued work order "
        "is stored (work_orders lists them), and a three-valued FAIL > "
        "UNPROVABLE > PASS fold over the prerequisite graph with a computed "
        "master pacer. Every answer carries the data's own source record."
    )
    layer = 3
    tags = ["hotel", "compliance", "ppm", "licensing", "refuse-by-design", "hotelops"]
    requires = []

    default_config = {"markets_path": ""}
    one_call = True
    keeps = ("_orders",)

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "resolve_ppm", "market": "uae", "asset_type": "fire_pump", "operator_sop": "Operator ABC SOP v3"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        named = self.config.get("markets_path") or None
        self.router = MarketRouter(named)
        self.ppm = PPMResolver(named)
        self.licensing = LicensingEngine(named)
        self._orders: List[Dict[str, Any]] = []

    @only_what_is_said
    async def process(self, input_data, params=None):
        payload = input_data  # what stands beside the input is in it: one_call
        action = str(payload.get("action", "resolve_ppm")).lower()
        try:
            if action == "resolve_ppm":
                if not payload.get("market"):
                    return _envelope("refused", error="market is required", detail={"action": action})
                if not payload.get("asset_type"):
                    return _envelope("refused", error="asset_type is required", detail={"action": action})
                order = self.ppm.resolve(
                    market=str(payload["market"]),
                    asset_type=str(payload["asset_type"]),
                    operator_sop=payload.get("operator_sop"),
                    task_id=payload.get("task_id"),
                )
                # Answered "issued", so it is kept: the next call, and the next program, know it was.
                issued = {**order.as_dict(), "order_no": len(self._orders) + 1}
                self._orders.append(issued)
                return _envelope("ok", issued)
            if action == "work_orders":
                market = payload.get("market")
                code = self.router.normalize(str(market)) if market else None
                return _envelope("ok", {"work_orders": [o for o in self._orders if code is None or o["market"] == code]})
            if action == "evaluate_licensing":
                if not payload.get("market"):
                    return _envelope("refused", error="market is required", detail={"action": action})
                satisfied = payload.get("satisfied")
                if satisfied is not None and not isinstance(satisfied, dict):
                    return _envelope("refused", error="satisfied must be a dict of id -> PASS|FAIL|UNPROVABLE", detail={"action": action})
                return _envelope("ok", self.licensing.evaluate(str(payload["market"]), satisfied))
            if action == "guard":
                if not any(payload.get(k) for k in ("market", "source_system", "asset_sources", "construction_pm")):
                    return _envelope("refused", error="there is nothing to guard: give market, source_system, asset_sources or construction_pm", detail={"action": action})
                if payload.get("asset_sources") is not None and not isinstance(payload["asset_sources"], (str, list)):
                    return _envelope("refused", error="asset_sources is a list of names", detail={"action": action})
                guard_request(
                    market=payload.get("market"),
                    source_system=payload.get("source_system"),
                    asset_sources=payload.get("asset_sources"),
                    construction_pm=bool(payload.get("construction_pm", False)),
                    demo_only=bool(payload.get("demo_only", False)),
                )
                return _envelope("ok", {"guarded": True, "market": payload.get("market"), "source_system": payload.get("source_system")})
            if action == "normalize_market":
                return _envelope("ok", {"code": self.router.normalize(payload.get("market"), demo_only=bool(payload.get("demo_only", False)))})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["resolve_ppm", "work_orders", "evaluate_licensing", "guard", "normalize_market"]})
        except (PPMRefuse, GuardError) as exc:
            return _envelope("refused", result=exc.as_dict(), error=exc.code, detail={"action": action})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        return await own_answer(self, input_data, params)
