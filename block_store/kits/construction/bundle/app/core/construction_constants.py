"""Construction-domain constants and lookup tables.

All construction blocks that used hardcoded magic numbers should import
their defaults from here. The values are intentionally **defaults** —
callers can (and should) override via params for project-specific data.

What a grade ("C30/37") or a standard ("ASTM A615") means is in the
spec_analyzer block's own folder (kspecread/grades.py), its only reader.
"""

# ─────────────────────────────────────────────────────────────────────────
# DEFAULT NUMERIC CONSTANTS
# ─────────────────────────────────────────────────────────────────────────

# Quantity heuristics — used as fallbacks when real geometric data is absent.
DEFAULT_CEILING_HEIGHT_M = 3.0          # ceiling height assumption for vol = area * h
DEFAULT_SLAB_THICKNESS_M = 0.15         # concrete slab thickness fallback
DEFAULT_REBAR_RATIO_KG_PER_M3 = 120     # rebar-per-concrete-volume rule of thumb

# Cash-flow / cost defaults (when no project-specific data is supplied).
DEFAULT_OVERHEAD_PCT = 0.10              # 10% project overhead
DEFAULT_PROFIT_PCT = 0.08                # 8% profit
DEFAULT_CONTINGENCY_PCT = 0.05           # 5% contingency
DEFAULT_RETENTION_PCT = 0.05             # 5% retention typical
DEFAULT_ADVANCE_PAYMENT_PCT = 0.10       # 10% advance / mobilization
DEFAULT_PAYMENT_DELAY_DAYS = 30          # net-30 typical

# Scenario multipliers for risk-adjusted forecasts (caller can override).
DEFAULT_OPTIMISTIC_MULT = 1.10
DEFAULT_PESSIMISTIC_MULT = 0.85

# Working-day assumptions — these should ultimately come from the P6
# CALENDAR table; constants here are the fallback when calendar parsing
# isn't available.
DEFAULT_HOURS_PER_WORKDAY = 8.0
DEFAULT_WORKDAYS_PER_WEEK = 5
DEFAULT_WORKDAYS_PER_MONTH = 21
DEFAULT_WORKDAYS_PER_YEAR = 250

# Carbon defaults — embodied CO2-equivalent rules of thumb (kgCO2e per unit).
# These vary substantially by mix design; treat as ROM-only.
DEFAULT_CONCRETE_KGCO2_PER_M3 = 250
DEFAULT_STEEL_KGCO2_PER_KG = 2.3
