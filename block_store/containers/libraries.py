"""
Libraries Container - Unified data, formula, and domain library hub

Groups all data-lookup, formula-execution, ML, and template blocks, says which
of the listed domain libraries are installed, and works a short list of numpy
functions that take figures only.
"""

import importlib.metadata
import importlib.util
import logging
import math
from typing import Any, Dict, List

from app.core.universal_base import UniversalContainer

logger = logging.getLogger(__name__)


# ── Domain library registry ────────────────────────────────────────────────────
# Each entry: module_name → (pip_name, description, category)
DOMAIN_LIBRARY_REGISTRY: Dict[str, tuple] = {
    # Math / Science
    "sympy":        ("sympy",              "Symbolic mathematics",                        "math"),
    "numpy":        ("numpy",              "Numerical computing",                         "math"),
    "scipy":        ("scipy",              "Scientific computing",                        "math"),
    "mpmath":       ("mpmath",             "Arbitrary-precision arithmetic",              "math"),
    # Data
    "pandas":       ("pandas",             "DataFrame / tabular data",                    "data"),
    "openpyxl":     ("openpyxl",           "Excel read/write",                           "data"),
    "xlrd":         ("xlrd",               "Legacy XLS reading",                         "data"),
    "pyarrow":      ("pyarrow",            "Apache Arrow / Parquet",                     "data"),
    "polars":       ("polars",             "Fast DataFrame (Rust-backed)",                "data"),
    # Units
    "pint":         ("pint",               "Unit conversion & dimensional analysis",      "units"),
    # Engineering / Construction
    "ezdxf":        ("ezdxf",              "DXF/DWG drawing parsing",                    "aec"),
    "shapely":      ("shapely",            "2D geometry / area calculations",             "aec"),
    "ifcopenshell": ("ifcopenshell",       "IFC BIM model processing",                   "aec"),
    "triangle":     ("triangle",           "Delaunay triangulation",                     "aec"),
    "sectionproperties": ("sectionproperties", "Structural section properties",          "aec"),
    # Finance / Quant
    "QuantLib":     ("QuantLib",           "Quantitative finance library",               "finance"),
    "pyfolio":      ("pyfolio",            "Portfolio performance analytics",            "finance"),
    "ta":           ("ta",                 "Technical analysis indicators",              "finance"),
    "riskfolio":    ("Riskfolio-Lib",      "Portfolio optimization",                     "finance"),
    # Thermodynamics / HVAC
    "CoolProp":     ("CoolProp",           "Fluid & thermodynamic properties",           "hvac"),
    "psychrolib":   ("PsychroLib",         "Psychrometric calculations",                 "hvac"),
    # Geotechnical
    "geopy":        ("geopy",              "Geocoding / geodesic distance",              "geotech"),
    "pyproj":       ("pyproj",             "Cartographic projection",                    "geotech"),
    "fiona":        ("fiona",              "GIS vector data I/O",                        "geotech"),
    "rasterio":     ("rasterio",           "Raster GIS data",                           "geotech"),
    # ML / Statistics
    "sklearn":      ("scikit-learn",       "Machine learning",                           "ml"),
    "xgboost":      ("xgboost",            "Gradient boosting",                         "ml"),
    "lightgbm":     ("lightgbm",           "Fast gradient boosting",                    "ml"),
    "statsmodels":  ("statsmodels",        "Statistical modeling & econometrics",        "ml"),
    # PDF / Documents
    "fitz":         ("pymupdf",            "PDF text & image extraction",                "docs"),
    "pdfplumber":   ("pdfplumber",         "PDF table extraction",                       "docs"),
    "docx":         ("python-docx",        "Word document processing",                   "docs"),
    "reportlab":    ("reportlab",          "PDF generation",                            "docs"),
    # Image / Vision
    "cv2":          ("opencv-python",      "Computer vision",                            "vision"),
    "PIL":          ("pillow",             "Image processing",                           "vision"),
    "skimage":      ("scikit-image",       "Image analysis",                            "vision"),
    # NLP
    "spacy":        ("spacy",              "NLP: named entity recognition",              "nlp"),
    "nltk":         ("nltk",               "Natural language toolkit",                   "nlp"),
    "transformers": ("transformers",       "HuggingFace transformers",                   "nlp"),
    # Serialization
    "yaml":         ("PyYAML",             "YAML parsing",                              "util"),
    "toml":         ("toml",               "TOML parsing",                              "util"),
    "orjson":       ("orjson",             "Fast JSON serialization",                   "util"),
    # Monitoring
    "mlflow":       ("mlflow",             "ML experiment tracking",                    "mlops"),
    "prometheus_client": ("prometheus-client", "Prometheus metrics",                   "mlops"),
}

#: All that library_compute runs. Each takes figures and gives figures: none opens a file, reads text as code, or
#: makes more than it was given. A function comes onto this list only when all of that is true of it.
COMPUTE_FUNCTIONS: Dict[str, tuple] = {
    "numpy": ("mean", "median", "std", "var", "min", "max", "sum", "percentile", "interp", "corrcoef", "dot", "linalg.det", "linalg.solve"),
}


def _only_figures(value: Any) -> bool:
    """Numbers, true and false, and lists of them."""
    if isinstance(value, list):
        return all(_only_figures(v) for v in value)
    return isinstance(value, (int, float)) and abs(value) < 1e308


def _all_finite(value: Any) -> bool:
    return all(_all_finite(v) for v in value) if isinstance(value, list) else isinstance(value, (int, float)) and math.isfinite(value)


class LibrariesContainer(UniversalContainer):
    """
    Libraries Container: unified data, formula, and domain library hub.

    Routes to:
    - sympy_reasoning  → symbolic variance analysis
    - boq_processor    → Excel/CSV BOQ parsing
    - spec_analyzer    → PDF spec extraction
    - formula_executor → chat-to-code formula execution
    - historical_benchmark → RS Means cost lookup
    - recommendation_template → rule-based recommendations
    - learning_engine  → tier promotion + coefficient tuning
    - drawing_qto      → DXF quantity take-off
    - primavera_parser → XER schedule parsing
    - bim_extractor    → IFC BIM extraction
    - library_info     → domain library registry info
    - library_compute  → one of COMPUTE_FUNCTIONS, on figures
    """

    name = "libraries"
    version = "1.0.0"
    description = (
        "Data and formula hub: formulas, bills, specifications, benchmarks, drawings, schedules and BIM by their blocks, "
        f"and which of {len(DOMAIN_LIBRARY_REGISTRY)} listed domain libraries are installed"
    )
    layer = 3
    tags = ["container", "libraries", "data", "formulas", "math", "domain"]
    requires = [
        "sympy_reasoning",
        "boq_processor",
        "spec_analyzer",
        "formula_executor",
        "historical_benchmark",
        "recommendation_template",
        "learning_engine",
        "drawing_qto",
        "primavera_parser",
        "bim_extractor",
    ]

    default_config: Dict[str, Any] = {}

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": (
                '{"action": "formula_execute", "formula_description": "concrete volume", '
                '"input_values": {"length_m": 10, "width_m": 8, "thickness_m": 0.2}}'
            ),
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "result", "type": "json", "label": "Result"},
                {"name": "library_used", "type": "text", "label": "Library"},
            ],
        },
        "quick_actions": [
            {"icon": "🧮", "label": "Run Formula", "prompt": "Calculate concrete volume for a 10x8m slab 200mm thick"},
            {"icon": "💰", "label": "Benchmark Lookup", "prompt": "What is the benchmark rate for concrete C30?"},
            {"icon": "📚", "label": "Library Info", "prompt": "List all available domain libraries"},
            {"icon": "📊", "label": "BOQ Parse", "prompt": "Parse and summarize this Bill of Quantities"},
        ],
    }

    # ── Route table ────────────────────────────────────────────────────────────

    async def route(self, action: str, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        action = data.get("action") or p.get("action") or action

        handlers = {
            # Formula & Math
            "sympy_reason":        self._delegate("sympy_reasoning"),
            "formula_execute":     self._delegate("formula_executor"),
            "formula_list":        self._formula_list,
            # BOQ / Data
            "boq_process":         self._delegate("boq_processor"),
            # Specs
            "spec_analyze":        self._delegate("spec_analyzer"),
            # Benchmarks
            "benchmark_lookup":    self._delegate("historical_benchmark"),
            # Recommendations
            "recommend":           self._delegate("recommendation_template"),
            "rule_list":           self._rule_list,
            # ML / Learning
            "learn":               self._delegate("learning_engine"),
            "tier_status":         self._tier_status,
            # Drawings
            "drawing_qto":         self._delegate("drawing_qto"),
            # Schedule
            "primavera_parse":     self._delegate("primavera_parser"),
            # BIM
            "bim_extract":         self._delegate("bim_extractor"),
            # Domain Libraries
            "library_info":        self._library_info,
            "library_compute":     self._library_compute,
            "library_check":       self._library_check,
            # Meta
            "health_check":        self._health_check,
            "list_actions":        self._list_actions,
        }

        handler = handlers.get(action)
        if not handler:
            return {
                "status": "error",
                "error": f"Unknown library action: '{action}'",
                "available_actions": list(handlers.keys()),
            }

        if callable(handler) and not asyncio_iscoroutinefunction(handler):
            result = handler(input_data, params)
        else:
            result = await handler(input_data, params)
        return result

    # ── Delegation helpers ─────────────────────────────────────────────────────

    def _delegate(self, block_name: str):
        """Return an async handler that delegates to a registered block."""
        async def _handler(input_data: Any, params: Dict) -> Dict:
            # "action" named what this container does. Handed on, it is taken for one of the block's own, and refused.
            # With the container's in the input, another one in params is the block's.
            mine = (input_data.get("action") if isinstance(input_data, dict) else None) or (params or {}).get("action")
            given, settings = ({k: v for k, v in source.items() if k != "action" or v != mine} if isinstance(source, dict) else source
                               for source in (input_data, params or {}))
            return await self._ask(block_name, given, settings)
        return _handler

    async def _ask(self, block_name: str, input_data: Any, params: Dict) -> Dict:
        """The block's own answer, a refusal included. Every block the Store
        holds can be asked, not only those a kit has registered. Each is made once
        and kept: a new one for each call would forget what it was taught with it."""
        kept = self.__dict__.setdefault("_asked_blocks", {})
        block = self.resolve_block(block_name) or kept.get(block_name)
        if block is None:
            from app.blocks import get_block
            block_cls = get_block(block_name)
            if not block_cls:
                return {"status": "error", "error": f"the Store holds no block '{block_name}'"}
            block = kept[block_name] = block_cls()
        return await block.process(input_data, params)

    # ── Formula helpers ────────────────────────────────────────────────────────

    async def _formula_list(self, input_data: Any, params: Dict) -> Dict:
        return await self._ask("formula_executor", {"operation": "list"}, {k: v for k, v in (params or {}).items() if k != "action"})

    # ── Rule helpers ───────────────────────────────────────────────────────────

    async def _rule_list(self, input_data: Any, params: Dict) -> Dict:
        return await self._ask("recommendation_template", {"operation": "list_rules"}, {k: v for k, v in (params or {}).items() if k != "action"})

    # ── Learning helpers ───────────────────────────────────────────────────────

    async def _tier_status(self, input_data: Any, params: Dict) -> Dict:
        return await self._ask("learning_engine", {"operation": "status"}, {k: v for k, v in (params or {}).items() if k != "action"})

    # ── Domain library actions ─────────────────────────────────────────────────

    async def _library_info(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        category_filter = data.get("category") or (params or {}).get("category", "")

        by_category: Dict[str, List[Dict]] = {}
        for mod_name, (pip_name, description, category) in DOMAIN_LIBRARY_REGISTRY.items():
            if category_filter and category != category_filter:
                continue
            if category not in by_category:
                by_category[category] = []
            by_category[category].append({
                "module": mod_name,
                "pip_install": pip_name,
                "description": description,
                "available": self._is_available(mod_name),
            })

        total = sum(len(v) for v in by_category.values())
        available = sum(
            1 for libs in by_category.values()
            for lib in libs if lib["available"]
        )

        return {
            "status": "success",
            "total_libraries": total,
            "available_libraries": available,
            "categories": by_category,
            "category_list": list(by_category.keys()),
        }

    async def _library_check(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        module_name = data.get("module") or (params or {}).get("module", "")
        if not isinstance(module_name, str) or not module_name.strip():
            return {"status": "error", "error": "module name required"}
        info = DOMAIN_LIBRARY_REGISTRY.get(module_name)
        if info is None:
            return {"status": "error", "error": f"'{module_name}' is not one of the listed libraries; library_info lists them"}

        available = self._is_available(module_name)
        version = ""
        if available:
            try:
                version = importlib.metadata.version(info[0])
            except importlib.metadata.PackageNotFoundError:
                logger.info("libraries: %s is there and does not say its version", module_name)

        return {
            "status": "success",
            "module": module_name,
            "pip_install": info[0],
            "description": info[1],
            "available": available,
            "version": version,
        }

    async def _library_compute(self, input_data: Any, params: Dict) -> Dict:
        """
        Run one of COMPUTE_FUNCTIONS on figures.
        Input: {"library": "numpy", "function": "percentile", "args": [[3, 5, 8], 90]}
        """
        given = {**(params or {}), **(input_data if isinstance(input_data, dict) else {})}
        library, function, args, kwargs = (given.get(k) for k in ("library", "function", "args", "kwargs"))
        if not isinstance(library, str) or not isinstance(function, str) or function not in COMPUTE_FUNCTIONS.get(library, ()):
            return {
                "status": "error",
                "error": "library_compute runs only the functions it lists, by library and function",
                "functions": {name: list(functions) for name, functions in COMPUTE_FUNCTIONS.items()},
            }
        kwargs = {} if kwargs is None else kwargs
        if not isinstance(args, list) or not args or not isinstance(kwargs, dict):
            return {"status": "error", "error": "args must be a list that holds the figures, and kwargs an object"}
        if not all(_only_figures(v) for v in [*args, *kwargs.values()]):
            return {"status": "error", "error": "args and kwargs hold figures and lists of figures only"}
        if not self._is_available(library):
            return {"status": "error", "error": f"Library '{library}' not installed. Run: pip install {DOMAIN_LIBRARY_REGISTRY[library][0]}"}

        work: Any = importlib.import_module(library)
        for part in function.split("."):
            work = getattr(work, part)
        try:
            result = work(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 - whatever the library says of the figures
            return {"status": "error", "error": f"{function} cannot be worked on these figures: {e}"}
        result = result.tolist() if hasattr(result, "tolist") else result
        if not _all_finite(result):
            return {"status": "error", "error": f"{function} gives no finite figure for these"}
        return {"status": "success", "library": library, "function": function, "result": result, "args": args}

    # ── Health & meta ──────────────────────────────────────────────────────────

    async def _health_check(self, input_data: Any, params: Dict) -> Dict:
        from app.blocks import get_block
        sub_status = {b: ("registered" if get_block(b) else "missing") for b in self.requires}

        available_libs = sum(1 for mod in DOMAIN_LIBRARY_REGISTRY if self._is_available(mod))
        return {
            "status": "success",
            "container": self.name,
            "version": self.version,
            "sub_blocks": sub_status,
            "domain_libraries_available": available_libs,
            "domain_libraries_total": len(DOMAIN_LIBRARY_REGISTRY),
        }

    async def _list_actions(self, input_data: Any, params: Dict) -> Dict:
        return {
            "status": "success",
            "actions": {
                "formula_math": ["sympy_reason", "formula_execute", "formula_list"],
                "data_parsing": ["boq_process", "spec_analyze", "drawing_qto", "primavera_parse", "bim_extract"],
                "benchmarks": ["benchmark_lookup"],
                "recommendations": ["recommend", "rule_list"],
                "machine_learning": ["learn", "tier_status"],
                "domain_libraries": ["library_info", "library_check", "library_compute"],
                "meta": ["health_check", "list_actions"],
            },
        }

    @staticmethod
    def _is_available(module_name: str) -> bool:
        """Whether it is installed. It is looked for and not loaded: loading runs its code, and some take seconds."""
        return importlib.util.find_spec(module_name) is not None


def asyncio_iscoroutinefunction(func) -> bool:
    import asyncio
    return asyncio.iscoroutinefunction(func)
