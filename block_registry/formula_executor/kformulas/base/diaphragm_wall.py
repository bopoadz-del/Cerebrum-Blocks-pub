"""Diaphragm wall panels: concrete volume."""
from __future__ import annotations
from ..registry import Param, formula
from typing import Dict


@formula(
    owner='base',
    display_name='Diaphragm wall panel volume',
    description='Concrete volume of diaphragm wall panels, with an allowance for tremie overbreak.',
    inputs={
        'panel_length': Param('m', 0, 100, label='panel length'),
        'wall_thickness': Param('m', 0, 5, label='wall thickness'),
        'excavation_depth': Param('m', 0, 200, label='excavation depth'),
        'panel_count': Param('nr', 1, 10000, label='number of panels'),
        'waste_factor': Param('factor', 1, 2, label='tremie waste factor (1.10 for +10 percent)'),
    },
    outputs={'panel_count': '-', 'volume_per_panel_m3': 'm3', 'total_volume_m3': 'm3', 'volume_with_waste_m3': 'm3', 'waste_factor': '-'},
)
def diaphragm_wall_panel_volume(
    panel_length: float, wall_thickness: float,
    excavation_depth: float, panel_count: int = 1,
    waste_factor: float = 1.10,
) -> Dict[str, float]:
    """Concrete volume for diaphragm wall panels with tremie waste: 10% (waste_factor
    1.10) unless the caller gives another factor, and the result says so."""
    if panel_length <= 0 or wall_thickness <= 0 or excavation_depth <= 0:
        return {"error": "panel length, wall thickness and excavation depth must be > 0."}
    if panel_count <= 0:
        return {"error": "number of panels must be > 0."}
    vol = panel_length * wall_thickness * excavation_depth
    total = vol * panel_count
    return {
        "panel_count": panel_count,
        "volume_per_panel_m3": round(vol, 2),
        "total_volume_m3": round(total, 2),
        "volume_with_waste_m3": round(total * waste_factor, 2),
        "waste_factor": waste_factor,
    }
