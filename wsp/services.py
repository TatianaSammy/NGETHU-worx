"""Domain calculation engines, threshold evaluators, and reference data for WSP.

Centralizes all Nairobi City Water & Sewerage Company (NCWSC) Water Safety
Planning operational formulas, regulatory alert thresholds, Weighted
Arithmetic Water Quality Index (WQI) computations, 52-week CT disinfection
interpolation, and weighted WSP audit/implementation rubrics.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ==============================================================================
# 1. ORGANIZATIONAL STRUCTURE & REFERENCE CATALOGS
# ==============================================================================

OPERATIONAL_UNIT_CATEGORIES: List[Tuple[str, str]] = [
    ("catchment", "Catchment"),
    ("dam", "Dam"),
    ("treatment_plant", "Treatment plant"),
    ("region", "Region"),
]

DEPARTMENT_UNITS: Dict[str, List[str]] = {
    "Production": [
        "Sasumua",
        "Kabete",
        "Kikuyu Springs",
        "Ngethu",
        "Ndakaini",
    ],
    "Distribution network": [
        "Informal Settlement",
        "North Eastern",
        "Eastern",
        "Western",
        "Southern",
        "Northern",
        "Central",
    ],
}

COMPLIANCE_LOCATIONS: Dict[str, List[str]] = {
    "Catchments": [
        "Sasumua",
        "Kikuyu I",
        "Kikuyu II",
        "Ndakaini",
        "Ruiru Dam",
    ],
    "Treatment Plants": [
        "Sasumua",
        "Kikuyu I",
        "Kikuyu II",
        "Kabete",
        "Ngethu",
    ],
    "Distribution Regions": [
        "Northern",
        "Southern",
        "Western",
        "Eastern",
        "Informal Settlement",
        "Central",
    ],
    "Boreholes": [
        "BH-01 Karen Hardy",
        "BH-02 Langata South",
        "BH-03 Runda Estate",
        "BH-04 Gigiri Annex",
        "BH-05 Rosslyn Lone Tree",
        "BH-06 Kitisuru Springs",
        "BH-07 Lavington Valley",
        "BH-08 Kilimani Dennis Pritt",
        "BH-09 Dagoretti Corner",
        "BH-10 Kawangware Market",
        "BH-11 Kangemi Central",
        "BH-12 Uthiru 87",
        "BH-13 Kinoo 87",
        "BH-14 Kasarani Mwiki",
        "BH-15 Roysambu Zimmerman",
        "BH-16 Kahawa West",
        "BH-17 Kahawa Sukari",
        "BH-18 Embakasi Tassia",
        "BH-19 Donholm Phase 8",
        "BH-20 Kayole Spine",
        "BH-21 Komarock Estate",
        "BH-22 Umoja Innercore",
        "BH-23 Dandora Phase IV",
        "BH-24 Huruma Mathare",
        "BH-25 Kibera Soweto",
        "BH-26 Mukuru Kwa Njenga",
        "BH-27 South B Plainsview",
        "BH-28 South C Mugoya",
        "BH-29 Industrial Area Lunga",
        "BH-30 Ruai Sewage Boundary",
    ],
}

QUARTER_LABELS: List[Tuple[str, str]] = [
    ("Q1", "Jan - March"),
    ("Q2", "April - July"),
    ("Q3", "July - September"),
    ("Q4", "October - December"),
]

# Nairobi Water reservoirs & facilities with coordinates for Sanitary Survey map
NAIROBI_RESERVOIRS: List[Dict[str, Any]] = [
    {
        "code": "RES-GIG",
        "name": "Gigiri Reservoir",
        "category": "reservoir",
        "lat": -1.2367,
        "lon": 36.8012,
        "capacity_m3": 90000,
    },
    {
        "code": "RES-KAB",
        "name": "Kabete Reservoir & Treatment Works",
        "category": "treatment_plant",
        "lat": -1.2571,
        "lon": 36.7315,
        "capacity_m3": 115000,
    },
    {
        "code": "RES-NGE",
        "name": "Ngethu Water Treatment Works",
        "category": "treatment_plant",
        "lat": -0.9776,
        "lon": 36.9394,
        "capacity_m3": 440000,
    },
    {
        "code": "RES-SAS",
        "name": "Sasumua Dam & Treatment Plant",
        "category": "dam",
        "lat": -0.7512,
        "lon": 36.6634,
        "capacity_m3": 60000,
    },
    {
        "code": "RES-NDA",
        "name": "Ndakaini Dam Intake",
        "category": "dam",
        "lat": -0.8191,
        "lon": 36.8473,
        "capacity_m3": 70000000,
    },
    {
        "code": "RES-RUI",
        "name": "Ruiru Dam Reservoir",
        "category": "dam",
        "lat": -1.0352,
        "lon": 36.8019,
        "capacity_m3": 2900000,
    },
    {
        "code": "RES-KIK",
        "name": "Kikuyu Springs Complex",
        "category": "catchment",
        "lat": -1.2465,
        "lon": 36.6637,
        "capacity_m3": 12000,
    },
    {
        "code": "RES-KAR",
        "name": "Karen Tank & Booster",
        "category": "reservoir",
        "lat": -1.3264,
        "lon": 36.7114,
        "capacity_m3": 18000,
    },
    {
        "code": "RES-KIL",
        "name": "Kileleshwa Balancing Reservoir",
        "category": "reservoir",
        "lat": -1.2812,
        "lon": 36.7764,
        "capacity_m3": 25000,
    },
    {
        "code": "RES-KAS",
        "name": "Kasarani Kiwanja Reservoir",
        "category": "reservoir",
        "lat": -1.2134,
        "lon": 36.9068,
        "capacity_m3": 36000,
    },
    {
        "code": "RES-UMO",
        "name": "Umoja / Outering Reservoir",
        "category": "reservoir",
        "lat": -1.2833,
        "lon": 36.8902,
        "capacity_m3": 28000,
    },
    {
        "code": "RES-WIL",
        "name": "Wilson / Langata Reservoir",
        "category": "reservoir",
        "lat": -1.3212,
        "lon": 36.8087,
        "capacity_m3": 22000,
    },
]


# ==============================================================================
# 2. FRC & pH ALERT LEVEL EVALUATOR (EXACT NCWSC WSP RULES)
# ==============================================================================

def evaluate_frc_ph_threshold(parameter: str, value: float) -> Dict[str, Any]:
    """Evaluate FRC (mg/L) or pH reading against exact treatment-plant thresholds.

    Returns zone ('red_low', 'red_high', 'red', 'amber', 'green'), severity band,
    regulator_report flag, internal_report_timeline, internal_action, recipients,
    and UI badge color.
    """
    param = (parameter or "").strip().lower()
    val = float(value)

    if param in ("frc", "free_residual_chlorine", "cl2"):
        if val < 0.20:
            return {
                "parameter": "FRC",
                "value": round(val, 3),
                "unit": "mg/L",
                "zone": "red_low",
                "label": "Red (low) < 0.20 mg/L",
                "color": "#dc2626",
                "regulator_report": True,
                "internal_report_timeline": "Within 1 hour",
                "internal_action": (
                    "Immediate notification to treatment plant and other stakeholders. "
                    "Emergency correction + NCR; log in QC record"
                ),
                "recipients": ["QAM", "PM", "TWC"],
                "escalation": ["TD", "MD"],
            }
        if 0.20 <= val <= 0.49:
            return {
                "parameter": "FRC",
                "value": round(val, 3),
                "unit": "mg/L",
                "zone": "amber",
                "label": "Amber 0.20 - 0.49 mg/L",
                "color": "#f59e0b",
                "regulator_report": False,
                "internal_report_timeline": "Within 1 hour",
                "internal_action": (
                    "Immediate notification to treatment plant and other stakeholders; "
                    "log in QC record"
                ),
                "recipients": ["QAM", "PM", "TWC"],
                "escalation": ["TD", "MD"],
            }
        if 0.50 <= val <= 1.00:
            return {
                "parameter": "FRC",
                "value": round(val, 3),
                "unit": "mg/L",
                "zone": "green",
                "label": "Green 0.50 - 1.00 mg/L",
                "color": "#16a34a",
                "regulator_report": False,
                "internal_report_timeline": "Not applicable",
                "internal_action": "Routine monitoring only; log in QC record",
                "recipients": [],
                "escalation": [],
            }
        return {
            "parameter": "FRC",
            "value": round(val, 3),
            "unit": "mg/L",
            "zone": "red_high",
            "label": "Red (high) > 1.0 mg/L",
            "color": "#b91c1c",
            "regulator_report": True,
            "internal_report_timeline": "Within 1 hour",
            "internal_action": (
                "Immediate notification to treatment plant and other stakeholders. "
                "Emergency correction + NCR; log in QC record"
            ),
            "recipients": ["QAM", "PM", "TWC"],
            "escalation": ["TD", "MD"],
        }

    # pH evaluation
    if val < 6.5 or val > 8.5:
        return {
            "parameter": "pH",
            "value": round(val, 2),
            "unit": "pH units",
            "zone": "red",
            "label": "Red (< 6.5 or > 8.5)",
            "color": "#dc2626",
            "regulator_report": True,
            "internal_report_timeline": "Within 1 hour",
            "internal_action": (
                "Immediate notification to the treatment plant. "
                "Immediate correction + NCR; log in QC record"
            ),
            "recipients": ["QAM", "PM", "TWC"],
            "escalation": ["TD", "MD"],
        }
    if (6.5 <= val <= 6.9) or (8.1 <= val <= 8.5):
        return {
            "parameter": "pH",
            "value": round(val, 2),
            "unit": "pH units",
            "zone": "amber",
            "label": "Amber (6.5 - 6.9 or 8.1 - 8.5)",
            "color": "#f59e0b",
            "regulator_report": False,
            "internal_report_timeline": "Within 1 hour",
            "internal_action": (
                "Immediate notification to the treatment plant. "
                "Immediate correction + NCR; log in QC record"
            ),
            "recipients": ["QAM", "PM", "TWC"],
            "escalation": ["TD", "MD"],
        }
    return {
        "parameter": "pH",
        "value": round(val, 2),
        "unit": "pH units",
        "zone": "green",
        "label": "Green (7.0 - 8.0)",
        "color": "#16a34a",
        "regulator_report": False,
        "internal_report_timeline": "Not applicable",
        "internal_action": "Routine monitoring only; log in QC record",
        "recipients": [],
        "escalation": [],
    }


# ==============================================================================
# 3. WATER TREATMENT CHEMICAL DOSAGE CALCULATOR
# ==============================================================================

CHEMICAL_PACKAGING_KG: Dict[str, Dict[str, Any]] = {
    "alum": {"label": "Aluminium Sulphate", "pack_unit": "bags", "pack_kg": 50.0, "default_purity": 17.0},
    "soda_ash": {"label": "Soda Ash", "pack_unit": "bags", "pack_kg": 50.0, "default_purity": 98.0},
    "powder_chlorine": {"label": "Powder Chlorine (HTH)", "pack_unit": "tins", "pack_kg": 45.0, "default_purity": 65.0},
    "pac": {"label": "Polyaluminium Chloride (PAC)", "pack_unit": "bags", "pack_kg": 25.0, "default_purity": 30.0},
}


def calculate_chemical_dosage(
    chemical_type: str,
    optimum_dose_mg_l: float,
    plant_flow_m3_hr: float,
    purity_percent: Optional[float] = None,
    pack_size_kg: Optional[float] = None,
) -> Dict[str, Any]:
    """Calculate theoretical kg/hr, purity-corrected kg/hr, daily kg, and packs/day.

    Formula:
      theoretical_kg_hr = (dose_mg_l * flow_m3_hr) / 1000.0
      purity_fraction   = purity_percent / 100.0  (must be > 0)
      corrected_kg_hr   = theoretical_kg_hr / purity_fraction
      corrected_kg_day  = corrected_kg_hr * 24.0
    """
    chem_key = (chemical_type or "alum").strip().lower()
    spec = CHEMICAL_PACKAGING_KG.get(chem_key, CHEMICAL_PACKAGING_KG["alum"])

    dose = max(0.0, float(optimum_dose_mg_l))
    flow = max(0.0, float(plant_flow_m3_hr))
    purity = float(purity_percent) if purity_percent is not None else float(spec["default_purity"])
    purity = max(1.0, min(100.0, purity))
    purity_fraction = purity / 100.0

    theoretical_kg_hr = (dose * flow) / 1000.0
    corrected_kg_hr = theoretical_kg_hr / purity_fraction
    corrected_kg_day = corrected_kg_hr * 24.0
    unit_kg = float(pack_size_kg) if pack_size_kg else float(spec["pack_kg"])
    unit_kg = max(1.0, unit_kg)
    packs_per_day = corrected_kg_day / unit_kg

    return {
        "chemical_type": chem_key,
        "chemical_label": spec["label"],
        "optimum_dose_mg_l": round(dose, 3),
        "plant_flow_m3_hr": round(flow, 2),
        "purity_percent": round(purity, 2),
        "purity_fraction": round(purity_fraction, 4),
        "theoretical_kg_hr": round(theoretical_kg_hr, 4),
        "corrected_kg_hr": round(corrected_kg_hr, 4),
        "corrected_kg_day": round(corrected_kg_day, 2),
        "pack_unit": spec["pack_unit"],
        "pack_size_kg": round(unit_kg, 2),
        "packs_per_day": round(packs_per_day, 2),
        "solution_feed_l_hr": round(corrected_kg_hr * 10.0, 2),  # 10% w/v solution guide
    }


# ==============================================================================
# 4. CATCHMENT WEIGHTED ARITHMETIC WATER QUALITY INDEX (WQI)
# ==============================================================================

# Parameter standards (Si) & ideal baselines (V0) based on WHO / KS EAS 12
WQI_STANDARDS: Dict[str, Dict[str, float]] = {
    "ph": {"Si": 8.5, "V0": 7.0, "label": "pH"},
    "turbidity": {"Si": 5.0, "V0": 0.0, "label": "Turbidity (NTU)"},
    "ecoli": {"Si": 1.0, "V0": 0.0, "label": "E. coli (CFU/100mL)"},
    "tds": {"Si": 1000.0, "V0": 0.0, "label": "TDS (mg/L)"},
    "iron": {"Si": 0.3, "V0": 0.0, "label": "Iron Fe (mg/L)"},
    "manganese": {"Si": 0.1, "V0": 0.0, "label": "Manganese Mn (mg/L)"},
    "nitrate": {"Si": 45.0, "V0": 0.0, "label": "Nitrates NO3 (mg/L)"},
    "do": {"Si": 5.0, "V0": 14.6, "label": "Dissolved Oxygen (mg/L)"},
    "color": {"Si": 15.0, "V0": 0.0, "label": "True Color (TCU)"},
    "conductivity": {"Si": 1500.0, "V0": 0.0, "label": "Conductivity (uS/cm)"},
}


def classify_wqi_rating(wqi_score: float) -> Dict[str, str]:
    """Classify WQI score into standard quality band and badge color."""
    if wqi_score <= 25:
        return {"rating": "Excellent", "color": "#16a34a", "band": "0 - 25"}
    if wqi_score <= 50:
        return {"rating": "Good", "color": "#0ea5e9", "band": "26 - 50"}
    if wqi_score <= 75:
        return {"rating": "Average", "color": "#f59e0b", "band": "51 - 75"}
    if wqi_score <= 100:
        return {"rating": "Very Poor", "color": "#f97316", "band": "76 - 100"}
    return {"rating": "Unsuitable", "color": "#dc2626", "band": "> 100"}


def calculate_weighted_wqi(measured_values: Dict[str, float]) -> Dict[str, Any]:
    """Compute Weighted Arithmetic Water Quality Index (WQI).

    Steps:
      K   = 1 / sum(1 / S_i)
      W_i = K / S_i
      Q_i = 100 * ((V_i - V_0) / (S_i - V_0))
      WQI = sum(W_i * Q_i) / sum(W_i)
    """
    active: List[Tuple[str, float, float, float]] = []
    for key, raw_val in (measured_values or {}).items():
        if raw_val is None or raw_val == "":
            continue
        k = key.strip().lower()
        if k not in WQI_STANDARDS:
            continue
        spec = WQI_STANDARDS[k]
        active.append((k, float(raw_val), spec["Si"], spec["V0"]))

    if not active:
        return {
            "wqi_score": 0.0,
            "k_constant": 0.0,
            "rating": "No Data",
            "color": "#64748b",
            "band": "--",
            "breakdown": [],
        }

    inv_sum = sum(1.0 / s_i for _, _, s_i, _ in active)
    k_val = 1.0 / inv_sum if inv_sum else 0.0

    total_wi = 0.0
    total_wi_qi = 0.0
    breakdown = []
    for k, v_i, s_i, v_0 in active:
        w_i = k_val / s_i
        denom = s_i - v_0
        q_i = 100.0 * ((v_i - v_0) / denom) if denom != 0 else 0.0
        q_i = max(0.0, q_i)
        wi_qi = w_i * q_i
        total_wi += w_i
        total_wi_qi += wi_qi
        breakdown.append({
            "parameter": k,
            "label": WQI_STANDARDS[k]["label"],
            "Vi": round(v_i, 3),
            "Si": s_i,
            "V0": v_0,
            "Wi": round(w_i, 5),
            "Qi": round(q_i, 2),
            "WiQi": round(wi_qi, 2),
        })

    wqi_score = total_wi_qi / total_wi if total_wi > 0 else 0.0
    band = classify_wqi_rating(wqi_score)
    return {
        "wqi_score": round(wqi_score, 2),
        "k_constant": round(k_val, 5),
        "rating": band["rating"],
        "color": band["color"],
        "band": band["band"],
        "breakdown": breakdown,
    }


# ==============================================================================
# 5. DISINFECTION PROFILE (52-WEEK CT INTERPOLATION: US EPA / WHO 3-LOG GIARDIA)
# ==============================================================================

# US EPA CT values (mg*min/L) for 0.5-log Giardia cyst inactivation (multiply by 6 for 3-log,
# or reference 3-log directly). Here we store 0.5-log base values vs Temp(C) & pH, then
# return 3.0-log Giardia CT required (standardized reference table at FRC <= 0.4, 0.8, 1.2, 1.6, 2.0).
_EPA_TEMP_BREAKS = [0.5, 5.0, 10.0, 15.0, 20.0, 25.0]
_EPA_PH_BREAKS = [6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0]
# Base 3.0-log Giardia CT at ~1.0 mg/L FRC across pH columns [6.0..9.0] per Temp row:
_EPA_CT_3LOG_GRID = {
    0.5: [148.0, 176.0, 210.0, 253.0, 304.0, 365.0, 437.0],
    5.0: [104.0, 124.0, 149.0, 179.0, 216.0, 259.0, 312.0],
    10.0: [78.0, 93.0, 112.0, 134.0, 162.0, 195.0, 234.0],
    15.0: [52.0, 62.0, 75.0, 89.0, 108.0, 130.0, 156.0],
    20.0: [39.0, 47.0, 56.0, 67.0, 81.0, 97.0, 117.0],
    25.0: [26.0, 31.0, 37.0, 45.0, 54.0, 65.0, 78.0],
}


def _interp_1d(x: float, xs: List[float], ys: List[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for idx in range(len(xs) - 1):
        if xs[idx] <= x <= xs[idx + 1]:
            ratio = (x - xs[idx]) / (xs[idx + 1] - xs[idx])
            return ys[idx] + ratio * (ys[idx + 1] - ys[idx])
    return ys[-1]


def lookup_epa_ct_required(cl2_mg_l: float, ph: float, temp_c: float, target_log: float = 0.5) -> float:
    """Bilinearly interpolate US EPA / WHO CT required from Temp, pH, and FRC.

    Defaults to 0.5-log Giardia inactivation (the common filtered-plant target alongside
    4-log virus); pass target_log=3.0 for full 3-log Giardia inactivation.
    """
    temp_clamped = max(0.5, min(25.0, float(temp_c)))
    ph_clamped = max(6.0, min(9.0, float(ph)))
    cl2_clamped = max(0.2, min(3.0, float(cl2_mg_l)))

    # Interpolate along pH at each temperature bracket, then interpolate temperature
    ph_vals_by_temp = [
        _interp_1d(ph_clamped, _EPA_PH_BREAKS, _EPA_CT_3LOG_GRID[t])
        for t in _EPA_TEMP_BREAKS
    ]
    ct_3log_at_1mg = _interp_1d(temp_clamped, _EPA_TEMP_BREAKS, ph_vals_by_temp)
    # Mild chlorine residual factor (~ +12% per 1 mg/L above 1.0 mg/L per EPA tables)
    cl2_factor = 1.0 + 0.12 * (cl2_clamped - 1.0)
    ct_required = ct_3log_at_1mg * cl2_factor * (float(target_log) / 3.0)
    return round(max(1.0, ct_required), 2)


def calculate_ct_profile(
    min_cl2_mg_l: float,
    max_ph: float,
    min_temp_c: float,
    reservoir_volume_m3: float,
    peak_flow_m3_min: float,
    baffling_factor: float = 0.5,
    option_mode: str = "option1",
    target_log: float = 0.5,
) -> Dict[str, Any]:
    """Calculate TDT, T10 contact time, CT_calculated (Option 1 or Option 2), and CT_required.

    Option 1 (Plant-wide): T10 = TDT * Baffling Factor, CT_calc = C * T10
    Option 2 (Compartment conservative): applies 0.85 hydraulic efficiency margin to T10
    """
    vol = max(0.0, float(reservoir_volume_m3))
    flow = max(0.001, float(peak_flow_m3_min))
    bf = max(0.1, min(1.0, float(baffling_factor)))
    tdt = vol / flow
    mode = (option_mode or "option1").strip().lower()
    t_contact = (tdt * bf) if mode == "option1" else (tdt * bf * 0.85)
    ct_calc = float(min_cl2_mg_l) * t_contact
    ct_req = lookup_epa_ct_required(min_cl2_mg_l, max_ph, min_temp_c, target_log=target_log)
    log_ratio = (ct_calc / ct_req) if ct_req > 0 else 0.0
    compliant = ct_calc >= ct_req

    return {
        "tdt_min": round(tdt, 2),
        "t_contact_min": round(t_contact, 2),
        "ct_calculated": round(ct_calc, 2),
        "ct_required": ct_req,
        "inactivation_ratio": round(log_ratio, 2),
        "compliant": compliant,
        "status": "Compliant (CT_calc >= CT_req)" if compliant else "Deficit (Action Required)",
    }


# ==============================================================================
# 6. WSP DEVELOPMENT 12-SECTION WEIGHTED AUDIT MATRIX (TOTAL = 100%)
# ==============================================================================

WSP_DEVELOPMENT_SECTIONS: List[Dict[str, Any]] = [
    {
        "code": "team_formation",
        "title": "WSP team formation",
        "weight_pct": 5.0,
        "questions": [
            "Is the WSP team multidisciplinary?",
            "Does the WSP team meet regularly?",
            "Has the responsibilities of the WSP team been communicated?",
            "Does the WSP team regularly update its membership to reflect staff changes?",
            "Has the team identified internal and external stakeholders?",
        ],
    },
    {
        "code": "surface_sources",
        "title": "Description of surface water sources",
        "weight_pct": 10.0,
        "questions": [
            "Has the population being served been determined?",
            "Have the main sources of water been identified?",
            "Have the storage and conveyance system from the surface sources been described?",
            "Have the yields of source waters been determined?",
            "Have the abstraction systems from surface system been described?",
            "Has the type of supply been identified?",
            "Have the average hours of supply been identified?",
            "Have the areas affected by the intermittent supply been identified?",
            "Have the intended uses of the water supply been identified?",
            "Has the scope of the WSP been identified?",
        ],
    },
    {
        "code": "alternative_sources",
        "title": "Description of alternative sources",
        "weight_pct": 10.0,
        "questions": [
            "Have the alternative water sources been described?",
            "Have the storage and conveyance system from the alternate sources been described?",
            "Have the yields of alternate sources been included in the description?",
            "Have the abstraction systems from alternate source been described?",
            "Have the average hours of supply from alternate sources been identified?",
            "Have the areas served by alternate sources been identified?",
            "Have the intended uses of the alternate supply been identified?",
            "Has a schematic diagram showing the entire water supply chain been made?",
            "Have the seasonal effects on alternate sources been identified?",
            "Have the areas that received blended ground and surface water been identified?",
        ],
    },
    {
        "code": "treatment_transmission",
        "title": "Description of treatment plants/transmission system",
        "weight_pct": 10.0,
        "questions": [
            "Have all unit treatment processes and design capacities been documented?",
            "Have chemical dosing points and standby capacities been described?",
            "Have raw and treated transmission mains, diameters, and materials been mapped?",
            "Have critical control points (CCPs) along the treatment train been defined?",
            "Have reservoir storage capacities, detention times, and baffling factors been recorded?",
        ],
    },
    {
        "code": "distribution_network",
        "title": "Description of distribution network",
        "weight_pct": 10.0,
        "questions": [
            "Has the distribution network layout (pipes, valves, DMA boundaries) been mapped?",
            "Have high-risk low-pressure zones and cross-connection points been identified?",
            "Have booster stations and zonal storage tanks been described?",
            "Have informal settlement kiosks and communal standpipes been documented?",
            "Have dead-end mains and flushing regimes been mapped?",
        ],
    },
    {
        "code": "hazard_identification",
        "title": "Hazard identification and risk assessment",
        "weight_pct": 5.0,
        "questions": [
            "Have biological, chemical, physical, and radiological hazards been identified per step?",
            "Have hazardous events across catchment, treatment, and distribution been catalogued?",
            "Have climate change and extreme weather risks (droughts/floods) been assessed?",
            "Has a likelihood and consequence risk matrix been consistently applied?",
            "Have both inherent and residual risk scores been documented?",
        ],
    },
    {
        "code": "risk_validation",
        "title": "Risk assessment & validation",
        "weight_pct": 10.0,
        "questions": [
            "Have existing control measures at each process step been inventoried?",
            "Has scientific or operational validation of control measure effectiveness been performed?",
            "Have semi-quantitative risk re-scoring updates been completed post-validation?",
            "Have unacceptable significant risks been prioritized for improvement planning?",
            "Has validation evidence (jar tests, CT studies, sanitary inspections) been archived?",
        ],
    },
    {
        "code": "improvement_planning",
        "title": "Improvement planning",
        "weight_pct": 10.0,
        "questions": [
            "Does each significant risk have a funded short/medium/long-term improvement plan?",
            "Are clear timelines and accountable owners assigned for each upgrade?",
            "Is capital and OPEX budget alignment verified for prioritized actions?",
            "Are interim operational risk mitigation measures in place pending capital works?",
            "Is improvement completion tracked against milestones at management reviews?",
        ],
    },
    {
        "code": "operational_monitoring",
        "title": "Operational monitoring",
        "weight_pct": 10.0,
        "questions": [
            "Are critical limits and operational limits defined for turbidity, pH, FRC, and flow?",
            "Are monitoring frequencies, locations, and responsibilities documented and followed?",
            "Are corrective actions pre-defined for every critical limit breach?",
            "Are laboratory instruments calibrated and online SCADA sensors verified daily?",
            "Are chemical dosing logs and shift handovers recorded systematically?",
        ],
    },
    {
        "code": "verification",
        "title": "Verification",
        "weight_pct": 5.0,
        "questions": [
            "Is independent compliance monitoring (microbial & physico-chemical) conducted quarterly?",
            "Are annual sanitary surveys executed across dams, reservoirs, and boreholes?",
            "Are internal and external WSP audits conducted and non-conformities closed?",
            "Are customer satisfaction surveys and complaint trends analyzed regularly?",
            "Is water quality compliance benchmarked against WASREB / KS EAS 12 standards?",
        ],
    },
    {
        "code": "management_procedures",
        "title": "Management procedures",
        "weight_pct": 10.0,
        "questions": [
            "Are Standard Operating Procedures (SOPs) current and accessible at all workstations?",
            "Are Emergency Response Plans (ERPs) for contamination/shutdown events tested via drills?",
            "Is non-conformance and incident escalation (TWC/QAM/PM/TD/MD) actively enforced?",
            "Is document control maintained in a centralized WSP Repository?",
            "Are Material Safety Data Sheets (MSDS) and OSH protocols displayed on site?",
        ],
    },
    {
        "code": "supporting_programmes",
        "title": "Supporting programmes",
        "weight_pct": 5.0,
        "questions": [
            "Is a structured WSP operator, chemist, and supervisor training plan active?",
            "Are laboratory Quality Assurance / Quality Control (IQC & EQA) checks maintained?",
            "Are preventive maintenance and tank cleaning programmes implemented on schedule?",
            "Are catchment protection and stakeholder engagement programmes active?",
            "Is research & development (process optimization / innovation) supported?",
        ],
    },
]

RATING_POINTS_RATIO: Dict[str, float] = {
    "great": 1.0,    # To a great extent -> 100% of question weight
    "somewhat": 0.5, # Somewhat -> 50%
    "small": 0.25,   # To a small extent -> 25%
    "none": 0.0,     # Not at all -> 0%
}


def score_wsp_development_matrix(responses_payload: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    """Compute per-section weighted % score and total WSP Development score (max 100%).

    responses_payload format:
      { "<section_code>": { "0": "great", "1": "somewhat", ... } }
    """
    section_results = []
    total_score = 0.0

    for sec in WSP_DEVELOPMENT_SECTIONS:
        code = sec["code"]
        max_wt = float(sec["weight_pct"])
        q_count = len(sec["questions"])
        q_wt = max_wt / q_count if q_count else 0.0
        sec_ans = responses_payload.get(code, {}) or {}
        sec_score = 0.0
        for idx in range(q_count):
            choice = sec_ans.get(str(idx), "none")
            ratio = RATING_POINTS_RATIO.get(choice, 0.0)
            sec_score += q_wt * ratio

        pct_of_section = (sec_score / max_wt * 100.0) if max_wt > 0 else 0.0
        total_score += sec_score
        section_results.append({
            "code": code,
            "title": sec["title"],
            "weight_pct": max_wt,
            "score": round(sec_score, 2),
            "pct_of_section": round(pct_of_section, 1),
        })

    return {
        "total_score": round(total_score, 2),
        "sections": section_results,
    }


def score_implementation_kra(kra_payload: Dict[str, Any]) -> Dict[str, Any]:
    """Compute WSP Implementation KRA bands & spider chart profile.

    Color rules:
      - Stakeholder engagement: Red <40%, Orange 40-74%, Green >=75%
      - Process optimization tests (performed vs target): Blue >80%, Yellow 50-79%, Red <50%
      - Equipment / Short-term improvements / SOP & ERP readiness: weighted %
    """
    stake = float(kra_payload.get("stakeholder_pct", 0) or 0)
    jar_pct = float(kra_payload.get("jar_test_pct", 0) or 0)
    ph_pct = float(kra_payload.get("ph_adj_pct", 0) or 0)
    cl_pct = float(kra_payload.get("cl_demand_pct", 0) or 0)
    prod_pct = float(kra_payload.get("production_efficiency_pct", 0) or 0)
    equip_pct = float(kra_payload.get("equipment_readiness_pct", 0) or 0)
    short_term_pct = float(kra_payload.get("short_term_improvement_pct", 0) or 0)
    sop_erp_pct = float(kra_payload.get("sop_erp_pct", 0) or 0)

    def opt_band(val: float) -> Tuple[str, str]:
        if val > 80:
            return "Blue (>80%)", "#2563eb"
        if val >= 50:
            return "Yellow (50-79%)", "#eab308"
        return "Red (<50%)", "#dc2626"

    def stake_band(val: float) -> Tuple[str, str]:
        if val >= 75:
            return "Green (>=75%)", "#16a34a"
        if val >= 40:
            return "Orange (40-74%)", "#f97316"
        return "Red (<40%)", "#dc2626"

    avg_opt = round((jar_pct + ph_pct + cl_pct) / 3.0, 1)
    overall = round(
        (stake + avg_opt + prod_pct + equip_pct + short_term_pct + sop_erp_pct) / 6.0, 1
    )

    return {
        "overall_pct": overall,
        "stakeholder_band": stake_band(stake),
        "jar_band": opt_band(jar_pct),
        "ph_band": opt_band(ph_pct),
        "cl_band": opt_band(cl_pct),
        "spider_labels": [
            "Stakeholder Engagement",
            "Process Optimization",
            "Production & Capacity",
            "Equipment Status",
            "Short-Term Upgrades",
            "SOPs & ERPs",
        ],
        "spider_values": [
            round(stake, 1),
            avg_opt,
            round(prod_pct, 1),
            round(equip_pct, 1),
            round(short_term_pct, 1),
            round(sop_erp_pct, 1),
        ],
    }


def score_sanitary_survey(score_value: int) -> Dict[str, str]:
    """Return Sanitary Survey classification band: <10 Red, 10-15 Yellow, >15 Green."""
    s = int(score_value)
    if s < 10:
        return {
            "band": "red",
            "label": "High Risk (<10: Without Covers + Fence)",
            "color": "#dc2626",
        }
    if s <= 15:
        return {
            "band": "yellow",
            "label": "Medium Risk (10-15: Broken Cover / Fence)",
            "color": "#eab308",
        }
    return {
        "band": "green",
        "label": "Low Risk (>15: Intact Covers + Fence)",
        "color": "#16a34a",
    }


# ==============================================================================
# 7. COMPLIANCE MONITORING EVALUATOR
# ==============================================================================

COMPLIANCE_LIMITS: Dict[str, Tuple[Optional[float], Optional[float], str]] = {
    "ecoli": (0.0, 0.0, "CFU/100mL"),
    "total_coliforms": (0.0, 0.0, "CFU/100mL"),
    "ph": (6.5, 8.5, "pH"),
    "do": (5.0, None, "mg/L"),
    "alkalinity": (None, 500.0, "mg/L CaCO3"),
    "total_hardness": (None, 300.0, "mg/L CaCO3"),
    "iron": (None, 0.3, "mg/L"),
    "manganese": (None, 0.1, "mg/L"),
    "lead": (None, 0.01, "mg/L"),
    "mercury": (None, 0.001, "mg/L"),
    "aluminium": (None, 0.2, "mg/L"),
}


def compute_compliance_metrics(record_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Compute parameter pass count, % performance, and overall % compliance."""
    checked = 0
    passed = 0
    details = []
    for field, (lo, hi, unit) in COMPLIANCE_LIMITS.items():
        val = record_dict.get(field)
        if val is None or val == "":
            continue
        checked += 1
        fval = float(val)
        ok = True
        if lo is not None and fval < lo:
            ok = False
        if hi is not None and fval > hi:
            ok = False
        if ok:
            passed += 1
        details.append({"parameter": field, "value": fval, "unit": unit, "ok": ok})

    pct = round((passed / checked) * 100.0, 2) if checked > 0 else 100.0
    return {
        "checked_count": checked,
        "passed_count": passed,
        "compliance_pct": pct,
        "performance_pct": pct,
        "details": details,
    }


# ==============================================================================
# 8. SEED DEFAULT DATA HELPER (IDEMPOTENT)
# ==============================================================================

DEFAULT_MSDS_LIBRARY = [
    {
        "chemical_name": "Powder Chlorine (Calcium Hypochlorite HTH 65%)",
        "chemical_code": "MSDS-HTH-01",
        "hazard_class": "Oxidizer / Corrosive (Class 5.1)",
        "un_number": "UN 1748",
        "ppe_required": "SCBA/Chlorine cartridge respirator, chemical splash goggles, PVC/nitrile gauntlets, rubber apron, safety boots.",
        "handling_protocol": "Store in cool, dry, ventilated chemical store away from organic materials, grease, and acids. Scoop only with dry plastic scoops. Always add powder slowly to water — NEVER water to powder.",
        "first_aid_steps": "Inhalation: Move to fresh air immediately, loosen collar, administer O2 if breathing labored. Eyes/Skin: Flush continuously with eyewash/safety shower for 20+ minutes while removing contaminated clothing. Do NOT induce vomiting if swallowed.",
        "emergency_evacuation": "Sound chlorinator room klaxon, evacuate upwind to Assembly Point Alpha, isolate leaky drum using containment overpack, notify Shift Supervisor & OSH Officer immediately.",
    },
    {
        "chemical_name": "Aluminium Sulphate (Alum Al2(SO4)3)",
        "chemical_code": "MSDS-ALU-02",
        "hazard_class": "Irritant / Mildly Acidic Solution",
        "un_number": "UN 3264",
        "ppe_required": "Dust mask (FFP2), safety goggles, nitrile gloves, coveralls.",
        "handling_protocol": "Use local exhaust ventilation when charging alum bags into dissolving tanks. Keep walkways washed down to prevent slip hazards from spilled solution.",
        "first_aid_steps": "Eyes: Flush gently with clean water for 15 minutes. Skin: Wash thoroughly with soap and water. Inhalation: Fresh air rest.",
        "emergency_evacuation": "Contain aqueous spill with soda ash neutralization bunding, avoid discharge to stormwater drains, alert Chemist & TWO.",
    },
    {
        "chemical_name": "Soda Ash (Sodium Carbonate Na2CO3)",
        "chemical_code": "MSDS-SOD-03",
        "hazard_class": "Alkaline Irritant (Warning)",
        "un_number": "Non-regulated / Alkaline dust",
        "ppe_required": "Particulate respirator, chemical safety goggles, alkali-resistant gloves.",
        "handling_protocol": "Keep bags dry on pallets. Avoid generating airborne dust clouds when loading hopper feeders. Keep separate from strong acids (CO2 gas reaction).",
        "first_aid_steps": "Eyes: Irrigate immediately for 15 minutes (high pH hazard). Skin: Rinse off dry powder before washing with mild soap.",
        "emergency_evacuation": "Sweep up dry spills cleanly; wash residue to neutralization pit.",
    },
    {
        "chemical_name": "Polyaluminium Chloride (PAC)",
        "chemical_code": "MSDS-PAC-04",
        "hazard_class": "Corrosive / Acidic Coagulant (Class 8)",
        "un_number": "UN 3264",
        "ppe_required": "Face shield + goggles, acid-resistant apron & gloves, rubber boots.",
        "handling_protocol": "Ensure intact corrosion-resistant HDPE tanks & PTFE seals. Inspect dosing lines every 2 hours during dosing runs.",
        "first_aid_steps": "Immediately flush affected skin/eyes for 20 minutes at nearest deluge station. Seek medical review for eye exposure.",
        "emergency_evacuation": "Isolate pump feed valve, neutralize bunded spill with dilute sodium bicarbonate, log incident in OSH register.",
    },
]


def seed_wsp_reference_data(created_by=None) -> Dict[str, int]:
    """Idempotently seed baseline NCWSC WSP reference data so charts and trackers
    render rich, realistic operational baselines on first load without overwriting edits.
    """
    from wsp.models import OperationalUnit
    from wsp.models_ops import (
        ChemicalMSDS,
        CatchmentWQI,
        WaterSafetyIncident,
        DisinfectionCTRecord,
        SanitarySurveyRecord,
        ComplianceMonitoringRecord,
        CCPTelemetryReading,
    )

    counts = {
        "units": 0,
        "msds": 0,
        "wqi": 0,
        "incidents": 0,
        "ct_weeks": 0,
        "sanitary": 0,
        "compliance": 0,
        "ccp": 0,
    }

    # 1. Seed OperationalUnits if missing
    for dept, names in DEPARTMENT_UNITS.items():
        cat_label = "treatment_plant" if dept == "Production" else "region"
        for name in names:
            code = f"NCWSC-{cat_label[:3].upper()}-{name[:4].upper().replace(' ', '')}"
            _, created = OperationalUnit.objects.get_or_create(
                name=name,
                defaults={
                    "is_active": True,
                    "meta": {
                        "code": code,
                        "unit_type": dept,
                        "category": cat_label,
                        "description": f"{dept} operational unit: {name}",
                    },
                },
            )
            if created:
                counts["units"] += 1

    # 2. Seed MSDS Library
    for row in DEFAULT_MSDS_LIBRARY:
        _, created = ChemicalMSDS.objects.get_or_create(
            chemical_code=row["chemical_code"],
            defaults=row,
        )
        if created:
            counts["msds"] += 1

    # 3. Seed 5 Catchments WQI baseline if table empty
    if not CatchmentWQI.objects.exists():
        catchment_baselines = [
            ("Kikuyu 1", 7.3, 1.8, 0.0, 210.0, 0.05, 0.02, 4.2, 7.8, 5.0, 320.0),
            ("Kikuyu 2", 7.4, 2.2, 0.0, 225.0, 0.08, 0.03, 5.1, 7.6, 5.0, 340.0),
            ("Ndakaini", 7.1, 3.6, 0.0, 95.0, 0.14, 0.04, 2.8, 8.2, 10.0, 145.0),
            ("Ruiru Dam", 7.2, 4.2, 0.0, 120.0, 0.18, 0.05, 3.9, 7.9, 12.0, 185.0),
            ("Sasumua Dam", 6.9, 4.8, 0.0, 110.0, 0.22, 0.06, 3.4, 8.0, 15.0, 165.0),
        ]
        today = date.today().replace(day=1)
        for name, ph, turb, ec, tds, fe, mn, no3, do_val, col, cond in catchment_baselines:
            wqi_res = calculate_weighted_wqi({
                "ph": ph, "turbidity": turb, "ecoli": ec, "tds": tds,
                "iron": fe, "manganese": mn, "nitrate": no3, "do": do_val,
                "color": col, "conductivity": cond,
            })
            CatchmentWQI.objects.create(
                catchment_name=name,
                month=today,
                ph=ph,
                turbidity=turb,
                ecoli=ec,
                tds=tds,
                iron=fe,
                manganese=mn,
                nitrate=no3,
                dissolved_oxygen=do_val,
                color_tcu=col,
                conductivity=cond,
                wqi_score=Decimal(str(wqi_res["wqi_score"])),
                rating_band=wqi_res["rating"],
                k_constant=Decimal(str(wqi_res["k_constant"])),
                calculation_breakdown=wqi_res["breakdown"],
                recorded_by=created_by,
            )
            counts["wqi"] += 1

    # 4. Seed baseline 52-week CT profile sample (first 8 weeks if empty)
    if not DisinfectionCTRecord.objects.exists():
        year_now = date.today().year
        for wk in range(1, 9):
            cl2 = round(0.75 + (wk % 3) * 0.12, 2)
            ph = round(7.2 + (wk % 4) * 0.1, 2)
            temp = round(17.5 + (wk % 5) * 0.6, 1)
            res = calculate_ct_profile(cl2, ph, temp, 6500.0, 145.0, 0.5, "option1")
            DisinfectionCTRecord.objects.create(
                treatment_plant_name="Ngethu",
                year=year_now,
                week_number=wk,
                min_cl2_mg_l=Decimal(str(cl2)),
                max_ph=Decimal(str(ph)),
                min_temp_c=Decimal(str(temp)),
                reservoir_volume_m3=Decimal("6500.00"),
                peak_flow_m3_min=Decimal("145.00"),
                baffling_factor=Decimal("0.50"),
                option_mode="option1",
                tdt_min=Decimal(str(res["tdt_min"])),
                t_contact_min=Decimal(str(res["t_contact_min"])),
                ct_calculated=Decimal(str(res["ct_calculated"])),
                ct_required=Decimal(str(res["ct_required"])),
                compliant=res["compliant"],
                recorded_by=created_by,
            )
            counts["ct_weeks"] += 1

    # 5. Seed baseline Sanitary Survey facilities on the Nairobi Water map if empty
    if not SanitarySurveyRecord.objects.exists():
        yr = date.today().year
        sample_scores = [18, 17, 16, 14, 19, 13, 16, 12, 17, 14, 9, 16]
        for idx, res_info in enumerate(NAIROBI_RESERVOIRS):
            sc = sample_scores[idx % len(sample_scores)]
            band = score_sanitary_survey(sc)
            SanitarySurveyRecord.objects.create(
                facility_name=res_info["name"],
                facility_code=res_info["code"],
                facility_category=res_info["category"],
                survey_year=yr,
                latitude=Decimal(str(res_info["lat"])),
                longitude=Decimal(str(res_info["lon"])),
                score=sc,
                risk_band=band["band"],
                has_intact_covers=(sc >= 12),
                has_intact_fence=(sc >= 10),
                findings="Routine sanitary protection audit completed.",
                assessor=created_by,
            )
            counts["sanitary"] += 1

    # 6. Seed starter Compliance & CCP readings if empty so dashboards showcase live analytics
    if not ComplianceMonitoringRecord.objects.exists():
        yr = date.today().year
        starter_comp = [
            ("Treatment Plants", "Ngethu", "Q1", 0, 0, 7.3, 7.6, 84, 92, 0.04, 0.01, 0.0, 0.0, 0.05),
            ("Treatment Plants", "Kabete", "Q1", 0, 0, 7.4, 7.2, 95, 110, 0.06, 0.02, 0.0, 0.0, 0.06),
            ("Treatment Plants", "Sasumua", "Q1", 0, 0, 7.1, 7.9, 68, 76, 0.08, 0.03, 0.0, 0.0, 0.08),
            ("Distribution Regions", "Northern", "Q1", 0, 1, 7.5, 6.8, 90, 102, 0.12, 0.04, 0.0, 0.0, 0.07),
            ("Catchments", "Ndakaini", "Q1", 0, 0, 7.2, 8.1, 48, 56, 0.16, 0.03, 0.0, 0.0, 0.04),
        ]
        for grp, loc, qtr, ec, tc, ph, do_v, alk, hard, fe, mn, pb, hg, al in starter_comp:
            m = compute_compliance_metrics({
                "ecoli": ec, "total_coliforms": tc, "ph": ph, "do": do_v,
                "alkalinity": alk, "total_hardness": hard, "iron": fe,
                "manganese": mn, "lead": pb, "mercury": hg, "aluminium": al,
            })
            ComplianceMonitoringRecord.objects.create(
                location_group=grp,
                location_name=loc,
                year=yr,
                quarter=qtr,
                ecoli=ec,
                total_coliforms=tc,
                ph=ph,
                do=do_v,
                alkalinity=alk,
                total_hardness=hard,
                iron=fe,
                manganese=mn,
                lead=pb,
                mercury=hg,
                aluminium=al,
                compliance_pct=Decimal(str(m["compliance_pct"])),
                performance_pct=Decimal(str(m["performance_pct"])),
                recorded_by=created_by,
            )
            counts["compliance"] += 1

    if not CCPTelemetryReading.objects.exists():
        ccp_defaults = [
            ("Chlorine Dose", "mg/L", 1.85, 1.2, 2.5, 0.8, 3.2, "SCADA-CHL-01"),
            ("Coagulant Dose", "mg/L", 28.5, 15.0, 45.0, 10.0, 60.0, "SCADA-ALU-01"),
            ("Filter Run Time", "hrs", 32.0, 18.0, 44.0, 12.0, 48.0, "SCADA-FLT-04"),
            ("Post-Filter Turbidity", "NTU", 0.34, 0.0, 0.5, 0.0, 1.0, "SCADA-TUR-02"),
            ("FRC (Treated Reservoir)", "mg/L", 0.68, 0.50, 1.00, 0.20, 1.00, "SCADA-FRC-01"),
            ("Final Water pH", "pH", 7.35, 7.0, 8.0, 6.5, 8.5, "SCADA-PH-01"),
        ]
        for pname, unit, val, op_lo, op_hi, cr_lo, cr_hi, src in ccp_defaults:
            CCPTelemetryReading.objects.create(
                plant_name="Ngethu",
                parameter_name=pname,
                unit=unit,
                measured_value=Decimal(str(val)),
                operational_min=Decimal(str(op_lo)),
                operational_max=Decimal(str(op_hi)),
                critical_min=Decimal(str(cr_lo)),
                critical_max=Decimal(str(cr_hi)),
                status="normal",
                source_tag=src,
            )
            counts["ccp"] += 1

    if not WaterSafetyIncident.objects.exists():
        now = date.today()
        WaterSafetyIncident.objects.create(
            incident_code="WSP-INC-001",
            category="water_quality",
            facility_type="reservoirs",
            location_name="Gigiri Reservoir",
            occurrence_date=now,
            parameter_name="FRC",
            measured_value=Decimal("0.38"),
            alert_zone="amber",
            regulator_report_required=False,
            internal_report_timeline="Within 1 hour",
            description="Slight dip in morning FRC at Gigiri Outlet C following high overnight drawdown.",
            impact_summary="Localized free chlorine residual dipped into Amber band (0.38 mg/L).",
            steps_taken="Boosted secondary chlorination setpoint at Gigiri booster; logged QC check and notified QAM/PM/TWC.",
            resolution_status="in_progress",
            reported_by=created_by,
        )
        WaterSafetyIncident.objects.create(
            incident_code="WSP-INC-002",
            category="water_quantity",
            facility_type="treatment_plant",
            location_name="Ngethu",
            occurrence_date=now - timedelta(days=1),
            description="Scheduled clarifier sludge valve inspection on Stream B (2-hour partial train isolation).",
            impact_summary="Temporary 12% production reduction during off-peak window.",
            steps_taken="Increased balancing drawdown from Gigiri & Kabete reservoirs; restoration completed on schedule.",
            resolution_status="resolved",
            reported_by=created_by,
        )
        counts["incidents"] = 2

    return counts
