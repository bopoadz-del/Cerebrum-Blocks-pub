"""The rates that are held: each for one thing, per one unit, with what it covers and the names it goes by.

They are general knowledge of the size of a price, without a date, a place or a publication, and every answer says so.
"""

from __future__ import annotations

from typing import Any, NamedTuple

#: What a rate covers, said with every figure so that rates of different kinds are not added up blindly.
BASIS_NOTE = {
    "material": "supply only \u2014 placing/fixing labour NOT included",
    "all_in": "supply-and-fix (material + labour) in place",
    "plant_labour": "plant + labour only \u2014 no material",
}


class Rate(NamedTuple):
    item: str
    unit: str
    usd: str  # exact, as text
    basis: str
    note: str
    names: tuple[str, ...]

    def covers(self) -> dict[str, Any]:
        return {"basis": self.basis, "basis_note": BASIS_NOTE[self.basis], "note": self.note}


RATES = (
    Rate("concrete", "m3", "150", "material", "Ready-mix concrete supply, typical 30 MPa (excl. place/pour/finish).",
         ("concrete", "ready mix concrete", "ready mixed concrete", "readymix concrete", "concrete supply", "ready mix concrete supply")),
    Rate("reinforcing steel", "kg", "1", "material", "Reinforcing steel / rebar supply (excl. cut/bend/fix).",
         ("rebar", "steel rebar", "reinforcing steel", "reinforcement steel", "reinforcement", "reinforcing bar", "reinforcement bar", "steel reinforcement", "rebar supply")),
    Rate("structural steel", "kg", "2.5", "material", "Fabricated structural steel sections supply (excl. erection).",
         ("structural steel", "structural steelwork", "fabricated structural steel", "structural steel section", "structural steel supply")),
    Rate("formwork", "m2", "35", "all_in", "Traditional formwork, incl. labour for erection/stripping.", ("formwork", "traditional formwork", "shuttering")),
    Rate("blockwork", "m2", "45", "all_in", "Concrete masonry unit blockwork, supply and lay.",
         ("blockwork", "concrete blockwork", "concrete masonry", "concrete masonry unit", "cmu blockwork", "concrete masonry unit blockwork", "masonry blockwork")),
    Rate("plaster", "m2", "18", "all_in", "Internal plaster finish, applied.", ("plaster", "plastering", "internal plaster", "internal plastering", "plaster finish")),
    Rate("paint", "m2", "12", "all_in", "Emulsion paint, two coats, applied.", ("paint", "painting", "emulsion paint", "emulsion painting")),
    Rate("tiles", "m2", "60", "all_in", "Ceramic floor/wall tiles, incl. fixing.",
         ("tile", "tiling", "ceramic tile", "ceramic tiling", "floor tile", "wall tile", "ceramic floor tile", "ceramic wall tile")),
    Rate("excavation", "m3", "15", "plant_labour", "Bulk excavation, machine (plant + operator).",
         ("excavation", "bulk excavation", "machine excavation", "earthwork", "bulk earthwork")),
    Rate("backfill", "m3", "20", "all_in", "Imported granular backfill and compaction.",
         ("backfill", "backfilling", "granular backfill", "imported backfill", "imported granular backfill")),
    Rate("asphalt", "m2", "40", "all_in", "Asphalt paving, 50 mm, laid.", ("asphalt", "asphalt paving", "asphalt 50 mm", "asphalt paving 50 mm")),
)
