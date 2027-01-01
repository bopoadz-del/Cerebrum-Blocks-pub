"""A product's market data for ppm_licensing_resolver, for the tests: the block holds no market's rules of its own."""

import json

MARKETS = json.loads(r'''
{
 "kind": "ppm_markets",
 "source": {
  "origin": "a product's market data, for the tests",
  "evidence_class": "B",
  "document_status": "UNVERIFIED",
  "note": "UNVERIFIED Class B (expert recall from Domain Encoding Sheet, Sep 2026). Do not treat sheet numbers or timings as Class A. Promote only when the owner uploads brand standards, manning, OS&E matrices, licence trackers, or PPM records."
 },
 "demo_markets": [
  "uae",
  "generic",
  "dubai",
  "abu_dhabi",
  "abudhabi",
  "sharjah",
  "ajman"
 ],
 "unsupported_markets": [
  "ksa",
  "saudi",
  "saudi_arabia"
 ],
 "market_aliases": {
  "uae": "uae",
  "dubai": "uae",
  "abu_dhabi": "uae",
  "abudhabi": "uae",
  "sharjah": "uae",
  "ajman": "uae",
  "generic": "generic",
  "ksa": "ksa",
  "saudi": "ksa",
  "saudi_arabia": "ksa"
 },
 "market_labels": {
  "uae": "UAE",
  "generic": "generic",
  "ksa": "KSA"
 },
 "markets": {
  "uae": {
   "licensing": {
    "licenses": [
     {
      "id": "UAE-DED",
      "name": "DED / DET trade license (hotel activity)",
      "authority": "DED_or_DET",
      "emirate": "all",
      "prerequisites": []
     },
     {
      "id": "UAE-EJARI",
      "name": "Ejari / tenancy registration (Dubai) or Tawtheeq (Abu Dhabi)",
      "authority": "rera_or_adrec",
      "prerequisites": [
       "UAE-DED"
      ]
     },
     {
      "id": "UAE-UTIL",
      "name": "Utility accounts (DEWA / ADDC / SEWA + district cooling)",
      "authority": "utility",
      "prerequisites": [
       "UAE-DED",
       "UAE-EJARI"
      ],
      "class_b_note": "Meters and account numbers are required before Civil Defense inspection pacing."
     },
     {
      "id": "UAE-ISP",
      "name": "Etisalat / du primary + failover circuits",
      "authority": "telecom",
      "prerequisites": [
       "UAE-DED"
      ],
      "lead_time_days": 60,
      "class_b_note": "ISP lead time is a recurring M12 blocker; order at M02/M03, not at cutover."
     },
     {
      "id": "UAE-CCTV",
      "name": "Police-linked CCTV and control-room approval",
      "authority": "police",
      "prerequisites": [
       "UAE-DED"
      ],
      "class_b_note": "Public-area and fire-command-room coverage is a commonly missed Civil Defense / occupancy prerequisite."
     },
     {
      "id": "UAE-CD",
      "name": "Civil Defense fire NOC",
      "authority": "civil_defense",
      "prerequisites": [
       "UAE-DED",
       "UAE-UTIL",
       "UAE-CCTV",
       "fire_pump_class_a",
       "fire_alarm_cx",
       "emergency_lighting_cx"
      ]
     },
     {
      "id": "UAE-DTCM",
      "name": "DTCM hotel classification (Dubai) / DCT (Abu Dhabi)",
      "authority": "DTCM_or_DCT",
      "prerequisites": [
       "UAE-DED",
       "UAE-CD",
       "UAE-ISP"
      ],
      "class_b_note": "Star classification inspects guest Wi-Fi, rooms, and public areas after fire NOC."
     },
     {
      "id": "UAE-DM-FOOD",
      "name": "Municipality food establishment permit",
      "authority": "DM_or_ADFCA",
      "prerequisites": [
       "UAE-DED"
      ]
     },
     {
      "id": "UAE-POOL",
      "name": "Swimming pool / spa permit",
      "authority": "municipality_health",
      "prerequisites": [
       "UAE-DM-FOOD"
      ]
     },
     {
      "id": "UAE-ESTAB",
      "name": "Establishment immigration card",
      "authority": "ICP_or_GDRFA",
      "prerequisites": [
       "UAE-DED"
      ]
     },
     {
      "id": "UAE-MUSIC",
      "name": "Music / public performance",
      "authority": "copyright_society_uae",
      "prerequisites": [
       "UAE-DTCM"
      ],
      "optional": true
     },
     {
      "id": "UAE-SIGNAGE",
      "name": "External signage permit",
      "authority": "municipality",
      "prerequisites": [
       "UAE-DED"
      ],
      "optional": true
     }
    ],
    "prerequisites": {
     "UAE-UTIL": [
      "UAE-DED",
      "UAE-EJARI"
     ],
     "UAE-ISP": [
      "UAE-DED"
     ],
     "UAE-CCTV": [
      "UAE-DED"
     ],
     "UAE-CD": [
      "UAE-DED",
      "UAE-UTIL",
      "UAE-CCTV",
      "fire_pump_class_a",
      "fire_alarm_cx",
      "emergency_lighting_cx"
     ],
     "UAE-DTCM": [
      "UAE-DED",
      "UAE-CD",
      "UAE-ISP"
     ],
     "UAE-DM-FOOD": [
      "UAE-DED"
     ],
     "UAE-POOL": [
      "UAE-DM-FOOD"
     ],
     "UAE-ESTAB": [
      "UAE-DED"
     ],
     "UAE-EJARI": [
      "UAE-DED"
     ],
     "fire_pump_class_a": [
      "INV-FIRE-PUMP-COVERS-CLIPS:clear",
      "INV-FIRE-PUMP-SERIAL-MISMATCH:clear",
      "INV-FIRE-PUMP-STALE-TEST:clear"
     ],
     "soft_opening": [
      "UAE-DED",
      "UAE-CD",
      "UAE-DTCM",
      "UAE-UTIL",
      "UAE-CCTV"
     ]
    },
    "pacer_first": {
     "id": "UAE-CD",
     "kind": "fire_cd"
    },
    "soft_opening_gates": [
     "UAE-CD",
     "UAE-DTCM"
    ]
   },
   "ppm": {
    "authoritative_frequencies": false,
    "note": "Jurisdiction floor only: fire, lift, pressure vessel, water hygiene. Frequencies are NOT estimated here. Refer to the named statute text and the operator SOP layer.",
    "duties": [
     {
      "id": "STAT-FIRE",
      "asset_types": [
       "fire_pump",
       "fire_alarm",
       "emergency_lighting",
       "kitchen_hood"
      ],
      "authority": "civil_defense",
      "legacy_task_id": "PPM-CD-FIRE-PUMP"
     },
     {
      "id": "STAT-LIFT",
      "asset_types": [
       "elevator"
      ],
      "authority": "emirates_authority",
      "legacy_task_id": "PPM-LIFT"
     },
     {
      "id": "STAT-PRESSURE",
      "asset_types": [
       "pressure_vessel",
       "generator"
      ],
      "authority": "civil_defense_and_operator",
      "legacy_task_id": "PPM-GENSET"
     },
     {
      "id": "STAT-WATER",
      "asset_types": [
       "domestic_water",
       "backflow_preventer"
      ],
      "authority": "municipality_health",
      "legacy_task_id": "PPM-LEGIONELLA"
     }
    ],
    "tasks": [
     {
      "id": "PPM-CD-FIRE-PUMP",
      "asset_type": "fire_pump",
      "authority": "civil_defense",
      "require_sop": true,
      "require_witness": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-FIRE"
     },
     {
      "id": "PPM-CD-ALARM",
      "asset_type": "fire_alarm",
      "authority": "civil_defense",
      "require_sop": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-FIRE"
     },
     {
      "id": "PPM-CD-ELIGHT",
      "asset_type": "emergency_lighting",
      "authority": "civil_defense",
      "require_sop": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-FIRE"
     },
     {
      "id": "PPM-LIFT",
      "asset_type": "elevator",
      "authority": "emirates_authority",
      "require_sop": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-LIFT"
     },
     {
      "id": "PPM-HOOD",
      "asset_type": "kitchen_hood",
      "authority": "civil_defense",
      "require_sop": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-FIRE"
     },
     {
      "id": "PPM-LEGIONELLA",
      "asset_type": "domestic_water",
      "authority": "municipality_health",
      "require_sop": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-WATER"
     },
     {
      "id": "PPM-BACKFLOW",
      "asset_type": "backflow_preventer",
      "authority": "dewa_or_adwea",
      "require_sop": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-WATER"
     },
     {
      "id": "PPM-GENSET",
      "asset_type": "generator",
      "authority": "civil_defense",
      "require_sop": true,
      "cadence_authoritative": false,
      "statutory_duty": "STAT-PRESSURE"
     }
    ]
   }
  },
  "generic": {
   "licensing": {
    "licenses": [
     {
      "id": "GEN-TRADE",
      "name": "Trade / establishment license",
      "authority": "local_municipality",
      "prerequisites": []
     },
     {
      "id": "GEN-UTIL",
      "name": "Utility accounts (power, water, district cooling)",
      "authority": "utility_companies",
      "prerequisites": [
       "GEN-TRADE"
      ],
      "class_b_note": "Account opening is a common critical-path miss; meters and contract numbers are required before fire occupancy inspection."
     },
     {
      "id": "GEN-ISP",
      "name": "Primary + failover ISP circuits",
      "authority": "telecom",
      "prerequisites": [
       "GEN-TRADE"
      ],
      "lead_time_days": 60,
      "class_b_note": "Circuit lead time regularly exceeds FF&E install. Order at design freeze, not at systems cutover."
     },
     {
      "id": "GEN-CCTV",
      "name": "CCTV / security control-room permit",
      "authority": "police_or_municipality",
      "prerequisites": [
       "GEN-TRADE"
      ],
      "class_b_note": "Camera coverage of public areas and the fire command room is a commonly missed occupancy prerequisite."
     },
     {
      "id": "GEN-FIRE",
      "name": "Fire safety occupancy",
      "authority": "fire_service",
      "prerequisites": [
       "GEN-TRADE",
       "GEN-UTIL",
       "GEN-CCTV",
       "fire_pump_class_a_or_b"
      ]
     },
     {
      "id": "GEN-FOOD",
      "name": "Food premises permit",
      "authority": "health",
      "prerequisites": [
       "GEN-TRADE"
      ]
     },
     {
      "id": "GEN-TOURISM",
      "name": "Tourism / lodging permit",
      "authority": "tourism_board",
      "prerequisites": [
       "GEN-TRADE",
       "GEN-FIRE"
      ]
     },
     {
      "id": "GEN-STAR",
      "name": "Star / classification inspection",
      "authority": "tourism_board",
      "prerequisites": [
       "GEN-TOURISM",
       "GEN-ISP"
      ],
      "class_b_note": "Classification inspects rooms, public areas, and guest Wi-Fi. Incomplete ISP or model rooms block the star rating, not just the trade license."
     },
     {
      "id": "GEN-POOL",
      "name": "Pool / spa health",
      "authority": "health",
      "prerequisites": [
       "GEN-FOOD"
      ],
      "optional": true
     },
     {
      "id": "GEN-MUSIC",
      "name": "Public performance / music",
      "authority": "copyright_society",
      "prerequisites": [
       "GEN-TRADE"
      ],
      "optional": true
     }
    ],
    "prerequisites": {
     "GEN-FIRE": [
      "GEN-TRADE",
      "GEN-UTIL",
      "GEN-CCTV",
      "fire_pump_class_a_or_b"
     ],
     "GEN-TOURISM": [
      "GEN-TRADE",
      "GEN-FIRE"
     ],
     "GEN-STAR": [
      "GEN-TOURISM",
      "GEN-ISP"
     ],
     "soft_opening": [
      "GEN-TRADE",
      "GEN-FIRE",
      "GEN-TOURISM"
     ]
    },
    "pacer_first": {
     "id": "GEN-FIRE",
     "kind": "fire_cd"
    },
    "soft_opening_gates": [
     "GEN-FIRE",
     "GEN-TOURISM"
    ]
   },
   "ppm": {
    "authoritative_frequencies": false,
    "refuse_outside_floor": false,
    "tasks": [],
    "duties": [
     {
      "id": "STAT-FIRE",
      "asset_types": [
       "fire_pump",
       "fire_alarm"
      ],
      "authority": "fire_service"
     },
     {
      "id": "STAT-LIFT",
      "asset_types": [
       "elevator"
      ],
      "authority": "lift_authority"
     },
     {
      "id": "STAT-PRESSURE",
      "asset_types": [
       "pressure_vessel"
      ],
      "authority": "pressure_vessel"
     },
     {
      "id": "STAT-WATER",
      "asset_types": [
       "domestic_water"
      ],
      "authority": "water_hygiene"
     }
    ],
    "note": "Statutory floor only. Operator SOP is mandatory. Frequencies are never estimated."
   }
  }
 }
}
''')


def use(monkeypatch, tmp_path, markets=None, name="markets.json"):
    """Give the block this market data as the product's own, named in PPM_MARKETS_PATH."""
    path = tmp_path / name
    path.write_text(json.dumps(MARKETS if markets is None else markets), encoding="utf-8")
    monkeypatch.setenv("PPM_MARKETS_PATH", str(path))
    return path
