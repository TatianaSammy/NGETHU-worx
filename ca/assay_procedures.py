"""Shared identification and procedure details for specialized assays."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re


PAC_PH_PROCEDURE_STEPS = (
    "Using a 4 mL pipette, accurately measure 1 mL of the liquid PAC sample.",
    "Transfer the measured PAC sample into a clean 100 mL volumetric flask.",
    "Add approximately 50 mL of deionized water to the volumetric flask.",
    "Mix thoroughly by gently swirling the flask until the PAC is uniformly dispersed.",
    "Add more deionized water carefully until the solution reaches the 100 mL calibration mark.",
    "Stopper the flask and invert several times to ensure thorough mixing.",
    "Transfer the prepared solution into a clean 100 mL beaker.",
    "Rinse the pH meter electrode with deionized water and gently blot dry.",
    "Immerse the electrode into the prepared PAC solution.",
    "Allow the reading to stabilize, then record the pH value.",
    "Rinse the electrode with deionized water after measurement.",
)

ALUMINIUM_SULPHATE_PH_PROCEDURE_STEPS = (
    "Using an analytical balance, accurately weigh 1.00 g of the representative Aluminium Sulphate sample into a clean, dry weighing boat.",
    "Transfer the weighed Aluminium Sulphate quantitatively into a clean 100 mL volumetric flask, rinsing with deionized water.",
    "Add approximately 50 mL of carbon-dioxide-free deionized water to the volumetric flask.",
    "Swirl gently until the Aluminium Sulphate dissolves completely into a clear aqueous solution.",
    "Adjust to 25 °C ± 2 °C and carefully dilute to the 100 mL calibration mark with deionized water (1% w/v solution).",
    "Stopper the flask and invert several times to ensure a homogeneous 1% w/v Aluminium Sulphate solution.",
    "Transfer an aliquot of the prepared 1% w/v Aluminium Sulphate solution into a clean 100 mL beaker.",
    "Rinse the calibrated pH meter electrode with deionized water and gently blot dry.",
    "Immerse the electrode into the prepared 1% w/v Aluminium Sulphate solution.",
    "Allow the reading to stabilize, then record the pH value.",
    "Rinse the electrode with deionized water after measurement and return it to storage solution.",
)

# Backwards-compatible alias for legacy imports.
PH_PROCEDURE_STEPS = PAC_PH_PROCEDURE_STEPS

PAC_PH_METHOD_NAME = "Potentiometric Determination of pH - PAC (1% v/v)"
ALUMINIUM_SULPHATE_PH_METHOD_NAME = "Potentiometric Determination of pH - Aluminium Sulphate (1% w/v)"

ALUMINIUM_SULPHATE_ALUMINA_METHOD_NAME = "Complexometric Titration (EDTA Method)"
ALUMINA_ZINC_CHLORIDE_TITRE_NAMES = ("V1", "V2", "V3")

ALUMINA_EDTA_STANDARD_INPUTS = (
    {
        "name": "V1",
        "label": "Zinc chloride titre 1 (v₁)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": "First replicate: zinc chloride volume used to reach the reddish-purple endpoint.",
    },
    {
        "name": "V2",
        "label": "Zinc chloride titre 2 (v₂)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": "Second replicate zinc chloride titre; mean V = (v₁ + v₂ + v₃) / 3 is computed automatically.",
    },
    {
        "name": "V3",
        "label": "Zinc chloride titre 3 (v₃)",
        "type": "decimal",
        "unit": "mL",
        "required": True,
        "min_value": "0",
        "max_value": "20",
        "help_text": "Third replicate zinc chloride titre; completes the triplicate set to auto-populate V.",
    },
    {
        "name": "V",
        "label": "Volume of Zinc Chloride Solution (V)",
        "type": "decimal",
        "unit": "mL",
        "required": False,
        "min_value": "0",
        "max_value": "20",
        "help_text": "Automatically populated from the triplicate mean V = (v₁ + v₂ + v₃) / 3.",
    },
    {
        "name": "E",
        "label": "Mass of Sample Used (E)",
        "type": "decimal",
        "unit": "g",
        "required": True,
        "min_value": "0.0001",
        "max_value": "100",
        "help_text": "Mass in grams of representative sample weighed (10 g or 20 g per Clause B.2.5).",
    },
    {
        "name": "N1",
        "label": "Known normality of EDTA reference standard (N1)",
        "type": "decimal",
        "unit": "N",
        "required": True,
        "uses_standardization": True,
        "standardization_value": "standard_normality",
        "min_value": "0.0001",
        "max_value": "5",
        "help_text": (
            "Known normality of the EDTA reference standard used to standardize Zinc Chloride. "
            "The compatible Standardization record supplies this reference value."
        ),
    },
)

ALUMINA_EDTA_PROCEDURE_STEPS = (
    "Select or freshly standardize the Zinc Chloride / EDTA reagent pair to auto-populate reference normality N₁.",
    "Using an analytical balance, accurately weigh 9.50–20.50 g (nominal 10.0 g or 20.0 g) of representative sample (E) into a clean beaker.",
    "Dissolve completely in distilled water, transfer quantitatively to a 1000 mL volumetric flask, make up to the mark, and mix thoroughly.",
    "Pipette 50.0 mL aliquots into 250 mL conical flasks; add 20.0 mL standard EDTA, 15 mL ammonium acetate, and 2.5 mL NH₄Cl/NH₃ buffer, heat to 60 °C, and cool to room temperature.",
    "Replicate 1: Add 1–2 drops Eriochrome Black T indicator (blue) and titrate excess EDTA with ZnCl₂ solution to a persistent reddish-purple endpoint. Record zinc chloride titre 1 (v₁).",
    "Replicate 2: Add 1–2 drops Eriochrome Black T indicator to the second flask and titrate with ZnCl₂ solution to the persistent reddish-purple endpoint. Record zinc chloride titre 2 (v₂).",
    "Replicate 3: Add 1–2 drops Eriochrome Black T indicator to the third flask and titrate with ZnCl₂ solution to the persistent reddish-purple endpoint. Record zinc chloride titre 3 (v₃) to auto-populate average V.",
    "Verify concordance across v₁, v₂, v₃, review the auto-populated average V = (v₁ + v₂ + v₃) / 3, and confirm analytical calculation.",
)

ALUMINA_EDTA_STEP_FIELD_MAP = {
    1: "standardization",
    2: "E",
    5: "V1",
    6: "V2",
    7: "V3",
}

ALUMINA_PAC_EDTA_METHOD_NAME = "Complexometric Backtitration (EDTA Method) - PAC"

ALUMINA_PAC_EDTA_PROCEDURE_STEPS = (
    "Select or freshly standardize the Zinc Sulphate / EDTA titration pair to confirm EDTA molarity (C₁) and ZnSO₄ molarity (C₂).",
    "Using an analytical balance, accurately weigh 0.50–5.00 g (nominal 2.00 g) of representative liquid PAC sample (m) into a clean beaker and dilute quantitatively to 250 mL.",
    "Pipette 15.00–25.00 mL (nominal 20.00 mL) of the diluted PAC solution (V₀) into a 250 mL conical flask.",
    "Accurately measure and add 15.00–35.00 mL (nominal 25.00 mL) standard EDTA solution (V₁), add acetate buffer (pH 5.5), boil gently for 2 minutes, cool, and add PAN indicator.",
    "Titrate the excess EDTA with standardized ZnSO₄ solution (C₂) to a persistent reddish-violet endpoint; record the actual ZnSO₄ titre volume (V₂).",
)

PAC_BASICITY_METHOD_NAME = "Acid-Digestion KF Back-Titration - PAC Basicity (Kemira)"
ALUMINIUM_SULPHATE_BASICITY_METHOD_NAME = "Acid-Digestion KF Back-Titration - Aluminium Sulphate Basicity"
LEGACY_ALUMINIUM_SULPHATE_BASICITY_METHOD_NAME = "Laboratory-Calculated Basicity (Free Al₂O₃) - Aluminium Sulphate"

KEMIRA_BASICITY_FORMULA = (
    "((((2 * V2 * C2) - (V1 * C1)) / (m * ((al2o3_percent * 20) / 101.96))) "
    "- ((6 * ((silicon_percent * 10) / 28.0855)) / ((al2o3_percent * 20) / 101.96))) * (100 / 3)"
)

PAC_BASICITY_PROCEDURE_STEPS = (
    "Select or freshly standardize the NaOH titrant (C₁) and confirm the linked batch % Al₂O₃ and % Si correction values.",
    "Accurately weigh 1.80–2.20 g (nominal 2.00 g) of representative liquid PAC sample (m) into a clean digestion vessel and add 20 mL of deionized water.",
    "Accurately measure and add 15.00–25.00 mL (nominal 20.00 mL) of standard 0.25 M H₂SO₄ solution (V₂, C₂) and heat gently for 3 minutes without rinsing the flask walls.",
    "Cool to room temperature (20–25 °C), transfer quantitatively into a clean plastic beaker, add 40 mL neutral potassium fluoride (KF) masking reagent and 5 drops phenolphthalein indicator.",
    "Titrate against standardized NaOH (C₁) under constant stirring to a persistent faint pink end-point; record actual NaOH volume used (V₁).",
)

ALUMINIUM_SULPHATE_BASICITY_PROCEDURE_STEPS = (
    "Select or freshly standardize the NaOH titrant (C₁) and confirm the linked batch % Al₂O₃ and % Si correction values.",
    "Crush and homogenize a representative portion of Aluminium Sulphate stones, crystals, or pellets, then accurately weigh 1.80–2.20 g (nominal 2.00 g) sample (m) into a digestion vessel and add 20 mL DI water.",
    "Accurately measure and add 15.00–25.00 mL (nominal 20.00 mL) of standard 0.25 M H₂SO₄ solution (V₂, C₂) and heat gently for 3 minutes until fully dissolved (do not rinse walls).",
    "Cool to room temperature (20–25 °C), transfer quantitatively into a clean plastic beaker, add 40 mL neutral potassium fluoride (KF) masking reagent and 5 drops phenolphthalein indicator.",
    "Titrate against standardized NaOH (C₁) under constant stirring to a persistent faint pink end-point; record actual NaOH volume used (V₁).",
)

QUICKLIME_IODINE_PROCEDURE_STEPS = (
    "Select the current sodium-thiosulphate / iodine standardization record. The iodine solution must be freshly standardized against sodium thiosulphate before use.",
    "For the ignited-basis correction, weigh about 1.000 g of rough-ground quicklime to the nearest milligram into a tared, lidded 20–30 mL platinum crucible.",
    "Heat at 900–1000 °C for the initial 20-minute period.",
    "After the initial period, cool on a copper block in an efficient desiccator and weigh rapidly. Start a subsequent 5-minute heating period; repeat 5-minute heating, cooling, and weighing cycles as needed until constant mass is reached.",
    "After the final constant-mass check, record the loss in mass m_loss.",
    "Accurately weigh about 1.000 g of a separate representative quicklime portion into a glass-stoppered conical flask. Add about 30 mL boiling, carbon-dioxide-free water; shake for 4–10 minutes and cool.",
    "Add excess freshly standardized 1 M iodine (about 5 mL). Stir occasionally until the lime dissolves, allowing about 10 minutes; dilute to 500 mL and mix. Record the iodine volume used so the blank matches it.",
    "Prepare a blank with exactly the same iodine volume and water treatment as the sample. Titrate excess iodine with standardized sodium thiosulphate; add starch near the endpoint and record the blank titre V₁.",
    "Pipette 25 mL of the prepared sample solution and titrate excess iodine with standardized sodium thiosulphate, adding starch near the endpoint. Record the sample titre V₂.",
    "Verify V₁ exceeds V₂, then calculate available lime as CaO on the ignited basis using the measured loss-on-ignition correction factor.",
)

QUICKLIME_SUGAR_PROCEDURE_STEPS = (
    "Select the current sodium-hydroxide standardization record. Prepare the prescribed rectified spirit, 0.1 M hydrochloric acid, approximately 15% m/v sugar solution in carbon-dioxide-free water, and phenolphthalein reagent.",
    "For the ignited-basis correction, weigh about 1.000 g of rough-ground quicklime to the nearest milligram into a tared, lidded platinum crucible.",
    "Heat at 900–1000 °C for the initial 20-minute period.",
    "After the initial period, cool on a copper block in an efficient desiccator and weigh rapidly. Start a subsequent 5-minute heating period; repeat 5-minute heating, cooling, and weighing cycles as needed until constant mass is reached.",
    "After the final constant-mass check, record the loss in mass m_loss.",
    "Accurately weigh about 1.000 g of finely powdered quicklime into a 500 mL volumetric flask and wet it with the minimum amount of rectified spirit.",
    "Add about 400 mL of approximately 15% m/v sugar solution and shake for 3 hours. Dilute to 500 mL, filter through a coarse dry filter, and discard the first 25 mL of filtrate.",
    "Pipette 50 mL of filtrate into a flask and add 50 mL standard 0.1 M hydrochloric acid.",
    "Titrate the sample with standardized sodium hydroxide using phenolphthalein. Record the sample titre B.",
    "Run a blank using 50 mL sugar solution and 50 mL standard 0.1 M hydrochloric acid; titrate with sodium hydroxide and record blank titre A. Calculate available lime as CaO on the ignited basis.",
)

HYDRATED_LIME_IODINE_PROCEDURE_STEPS = (
    "Select the current sodium-thiosulphate / iodine standardization record. Use the linked iodine and thiosulphate normalities for the calculation.",
    "Accurately weigh 0.10–0.20 g hydrated lime to the nearest 0.01 g into a glass-stoppered conical flask and add about 80 mL boiling water.",
    "Shake for 30 minutes until hydration is complete.",
    "Cool the suspension. Add a known excess of standardized iodine solution (75 mL). Stir occasionally until the lime dissolves; the solution after excess iodine should be deep red, about the colour of 10 mL iodine in 100 mL water. Allow about 10 minutes for complete reaction.",
    "Titrate the excess iodine with standardized 0.1 N sodium thiosulphate. Record the thiosulphate titre V and calculate available lime as Ca(OH)₂.",
)

HYDRATED_LIME_SUGAR_PROCEDURE_STEPS = (
    "Select the current sodium-hydroxide standardization record. Prepare the prescribed rectified spirit, 0.1 M hydrochloric acid, approximately 15% m/v sugar solution in carbon-dioxide-free water, and phenolphthalein reagent.",
    "Accurately weigh about 1.000 g finely powdered hydrated lime into a 500 mL volumetric flask and wet with the minimum amount of rectified spirit.",
    "Add about 400 mL sugar solution and shake for 3 hours. Dilute to 500 mL, filter through a coarse dry filter, and discard the first 25 mL of filtrate.",
    "Pipette 50 mL filtrate into a flask and add 50 mL standard 0.1 M hydrochloric acid.",
    "Titrate the sample using standardized sodium hydroxide and phenolphthalein. Record the sample titre B.",
    "Run a blank with 50 mL sugar solution plus 50 mL standard hydrochloric acid, titrate with sodium hydroxide, and record blank titre A. Calculate available lime as Ca(OH)₂.",
)

HYDRATED_LIME_VOLATILE_PROCEDURE_STEPS = (
    "Finely powder a representative hydrated lime sample and prepare a clean, dry 30 mL platinum or silica dish.",
    "Weigh about 1.00 g of sample to the nearest 0.01 g into the dish and record the initial sample mass m₁.",
    "Dry at 105 ± 2 °C to constant mass. Cool the dish in a desiccator, weigh, and record the dried sample mass m₂.",
    "Confirm m₂ does not exceed m₁, then calculate volatile matter at 105 °C as (m₁ − m₂) × 100 / m₁.",
)

LIME_SILICA_PROCEDURE_STEPS = (
    "Accurately weigh 1.000 g of lime into a beaker and add 50 mL water; mix thoroughly.",
    "Add 10–15 mL concentrated hydrochloric acid and boil for 15 minutes.",
    "Filter the mixture and wash the residue thoroughly with hot water until the washings are free of chloride.",
    "Transfer the residue to a previously weighed platinum crucible and place it in an electric furnace.",
    "Raise the temperature slowly to 1000 ± 50 °C and hold for about 15 minutes.",
    "Cool in a desiccator and weigh the crucible with residue. Repeat heating to constant mass and record residue mass m₁; record original sample mass m₂.",
    "Calculate silica and acid-insoluble matter as m₁ × 100 / m₂.",
)

QUICKLIME_SILICA_PROCEDURE_STEPS = (
    "For the ignited-basis correction, weigh about 1.000 g of rough-ground quicklime to the nearest milligram into a tared, lidded 20–30 mL platinum crucible.",
    "Heat at 900–1000 °C for the initial 20-minute period.",
    "After the initial period, cool on a copper block in an efficient desiccator and weigh rapidly. Start a subsequent 5-minute heating period; repeat 5-minute heating, cooling, and weighing cycles as needed until constant mass is reached.",
    "After the final constant-mass check, record the loss in mass m_loss.",
    "Accurately weigh 1.000 g of a separate lime portion as m₂ into a beaker and add 50 mL water; mix thoroughly.",
    "Add 10–15 mL concentrated hydrochloric acid.",
    "Boil for 15 minutes.",
    "Filter and wash the residue thoroughly with hot water until the washings are free of chlorides.",
    "Transfer the residue carefully to a previously weighed platinum crucible.",
    "Raise the temperature slowly to 1000 ± 50 °C and hold for about 15 minutes.",
    "Cool in a desiccator and weigh. Repeat heating to constant mass, then record residue mass m₁.",
    "Calculate silica and acid-insoluble matter on the ignited basis as m₁ × 100 / (m₂ × ((m_loi − m_loss) / m_loi)).",
)

CALCIUM_HYPOCHLORITE_AVAILABLE_CHLORINE_STEPS = (
    "Confirm PPE and a functioning fume hood are available. Select the current standardized sodium-thiosulphate record; do not bring acid into contact with dry calcium hypochlorite or the full stock preparation.",
    "Accurately weigh about 5.0 g calcium hypochlorite powder and record the actual sample mass m.",
    "Dissolve the sample carefully in distilled water, transfer quantitatively to a 250 mL volumetric flask, make to the mark, and mix thoroughly. Record dilution volume D.",
    "Keep the preparation uniformly mixed while pipetting a 25 mL aliquot into a clean conical flask. Record aliquot volume a; the aliquot represents W = m × a / D grams of sample.",
    "Add potassium iodide crystals to the diluted sample aliquot and swirl until dissolved.",
    "In the fume hood, add the approved measured amount of approximately 10% v/v acetic acid to the KI-containing aliquot only. The supplied SOP does not state an acid volume: use the amount in the locally validated procedure, never guess it. Swirl and begin titration immediately.",
    "Titrate liberated iodine with standardized sodium thiosulphate. Near the pale-yellow endpoint add 1–2 mL of 1% starch indicator, then continue until the blue-black colour just disappears. Record the cumulative titre V, including any burette refills.",
    "Calculate available chlorine as Cl₂: V × N × 3.545 / W, equivalently V × N × 3.545 × D / (m × a). Compare with the 65.00% minimum specification.",
)


def is_calcium_hypochlorite_available_chlorine_parameter(parameter) -> bool:
    method = getattr(parameter, "method", None)
    tags = getattr(method, "tags", None) or []
    if isinstance(tags, str):
        tags = [tags]
    if "calcium_hypochlorite_available_chlorine" in {
        str(tag).strip().casefold() for tag in tags
    }:
        return True
    name = str(getattr(parameter, "parameter_name", "") or "").casefold()
    chemical = getattr(parameter, "chemical", None)
    chemical_name = str(getattr(chemical, "name", "") or "").casefold()
    return "available chlorine" in name and "calcium hypochlorite" in chemical_name


def calcium_hypochlorite_procedure_for_parameter(*, chemical=None, parameter=None, method=None):
    """Build the controlled available-chlorine procedure for calcium hypochlorite powder."""
    method = method or getattr(parameter, "method", None)
    if method is None:
        return None
    tags = getattr(method, "tags", None) or []
    if isinstance(tags, str):
        tags = [tags]
    tags = {str(tag).strip().casefold() for tag in tags}
    if "calcium_hypochlorite_available_chlorine" not in tags:
        return None

    resolved_chemical = chemical or getattr(parameter, "chemical", None)
    chemical_name = str(getattr(resolved_chemical, "name", "Calcium Hypochlorite") or "Calcium Hypochlorite").strip()
    definitions = method.get_input_definitions() if hasattr(method, "get_input_definitions") else []
    def_map = {
        str(item.get("name") or "").strip(): item
        for item in (definitions or [])
        if isinstance(item, dict) and item.get("name")
    }
    step_field_groups = {
        1: ("standardization",),
        2: ("sample_mass_g",),
        3: ("dilution_volume_ml",),
        4: ("aliquot_volume_ml",),
        6: ("acid_volume_ml",),
        7: ("V",),
    }
    step_ranges = {
        name: _merge_step_range(
            {"unit": def_map.get(name, {}).get("unit", ""), "prompt_kind": "inputs"},
            def_map.get(name),
        )
        for fields in step_field_groups.values()
        for name in fields
        if name != "standardization"
    }
    return {
        "key": "calcium_hypochlorite_available_chlorine_iodometric_v1",
        "kind": "calcium_hypochlorite_available_chlorine",
        "chemical_label": chemical_name,
        "method_name": str(getattr(method, "method", "Available chlorine iodometric assay")),
        "eyebrow": f"Calcium Hypochlorite · {len(CALCIUM_HYPOCHLORITE_AVAILABLE_CHLORINE_STEPS)} sequential steps · Iodometric assay",
        "title": f"{chemical_name} — Available Chlorine as Cl₂",
        "description": (
            "Use the approved dilute-acetic-acid dose from the locally validated bench SOP. "
            "The supplied procedure omits that volume, so the application does not invent one. "
            "At 5.0 g / 250 mL / 25 mL and 0.1000 N titrant, 65.00% available chlorine "
            "corresponds to a cumulative titre of about 91.68 mL; record all 50 mL burette fills."
        ),
        "safeguards": (
            "Calcium hypochlorite is a strong oxidizer. Use required PPE and a functioning fume hood.",
            "Never add acid to dry calcium hypochlorite or to the full sample stock; acidify only the KI-containing diluted aliquot.",
            "Use only the acid volume established by the approved local method. Stop and follow the laboratory emergency procedure if chlorine is suspected.",
        ),
        "step_count": len(CALCIUM_HYPOCHLORITE_AVAILABLE_CHLORINE_STEPS),
        "final_step": len(CALCIUM_HYPOCHLORITE_AVAILABLE_CHLORINE_STEPS),
        "steps": CALCIUM_HYPOCHLORITE_AVAILABLE_CHLORINE_STEPS,
        "step_fields": {
            1: "standardization",
            2: "sample_mass_g",
            3: "dilution_volume_ml",
            4: "aliquot_volume_ml",
            6: "acid_volume_ml",
            7: "V",
        },
        "step_field_groups": step_field_groups,
        "step_ranges": step_ranges,
        "step_wait_seconds": {},
        "titre_steps": {"V": 7},
        "standardization_normality_fields": ("N",),
    }


def is_lime_available_parameter(parameter) -> bool:
    name = str(getattr(parameter, "parameter_name", "") or "").casefold()
    return "available lime" in name


def is_lime_volatile_parameter(parameter) -> bool:
    name = str(getattr(parameter, "parameter_name", "") or "").casefold()
    return "volatile matter" in name and ("lime" in name or "105" in name)


def is_lime_silica_parameter(parameter) -> bool:
    name = str(getattr(parameter, "parameter_name", "") or "").casefold()
    return "silica" in name and ("insoluble" in name or "lime" in name)


def lime_procedure_for_parameter(*, chemical=None, parameter=None, method=None):
    """Return the KS 03-221:1983 lime procedure selected by its method tags."""
    method = method or getattr(parameter, "method", None)
    if method is None:
        return None
    resolved_chemical = chemical or getattr(parameter, "chemical", None)
    chemical_name = str(getattr(resolved_chemical, "name", "Lime") or "Lime").strip()
    method_name = str(getattr(method, "method", "Lime analysis") or "Lime analysis")
    tags = getattr(method, "tags", None) or []
    if isinstance(tags, str):
        tags = [tags]
    tags = {str(item).strip().casefold() for item in tags}
    configs = {
        "quicklime_iodine": (QUICKLIME_IODINE_PROCEDURE_STEPS, "quicklime_iodine", {1: ("standardization",), 2: ("m_loi",), 5: ("m_loss",), 6: ("m",), 7: ("iodine_volume_ml",), 8: ("V1",), 9: ("V2",), 10: ()}, "Quicklime available-lime iodometric assay with ignited-basis correction", {4: 20 * 60, 5: 5 * 60, 8: 10 * 60}),
        "quicklime_sugar": (QUICKLIME_SUGAR_PROCEDURE_STEPS, "quicklime_sugar", {1: ("standardization",), 2: ("m_loi",), 5: ("m_loss",), 6: ("m",), 7: (), 8: (), 9: ("B",), 10: ("A",), 11: ()}, "Quicklime available-lime sugar assay for dispute resolution", {4: 20 * 60, 5: 5 * 60, 8: 3 * 60 * 60}),
        "hydrated_lime_iodine": (HYDRATED_LIME_IODINE_PROCEDURE_STEPS, "hydrated_lime_iodine", {1: ("standardization",), 2: ("m",), 5: ("V",)}, "Hydrated lime available-lime iodometric assay", {4: 30 * 60, 5: 10 * 60}),
        "hydrated_lime_sugar": (HYDRATED_LIME_SUGAR_PROCEDURE_STEPS, "hydrated_lime_sugar", {1: ("standardization",), 2: ("m",), 3: (), 4: (), 5: ("B",), 6: ("A",)}, "Hydrated lime available-lime sugar assay for dispute resolution", {4: 3 * 60 * 60}),
        "hydrated_lime_volatile": (HYDRATED_LIME_VOLATILE_PROCEDURE_STEPS, "hydrated_lime_volatile", {1: (), 2: ("m1",), 3: ("m2",), 4: ()}, "Hydrated lime volatile matter at 105 °C", {}),
        "lime_silica_insoluble": (LIME_SILICA_PROCEDURE_STEPS, "lime_silica_insoluble", {1: ("m2",), 2: (), 3: (), 4: (), 5: (), 6: ("m1",), 7: ()}, "Lime silica and acid-insoluble residue", {3: 15 * 60, 6: 15 * 60}),
        "quicklime_silica_insoluble": (QUICKLIME_SILICA_PROCEDURE_STEPS, "quicklime_silica_insoluble", {1: ("m_loi",), 4: ("m_loss",), 5: ("m2",), 11: ("m1",), 12: ()}, "Quicklime silica and acid-insoluble residue on the ignited basis", {3: 20 * 60, 4: 5 * 60, 7: 15 * 60, 11: 15 * 60}),
    }
    selected = next((key for key in configs if key in tags), None)
    if selected is None:
        return None
    steps, kind, groups, title, step_wait_seconds = configs[selected]
    step_field_groups = {number: tuple(fields) for number, fields in groups.items()}
    step_fields = {
        number: fields[0]
        for number, fields in step_field_groups.items()
        if fields
    }
    definitions = method.get_input_definitions() if hasattr(method, "get_input_definitions") else []
    def_map = {
        str(item.get("name") or "").strip(): item
        for item in (definitions or [])
        if isinstance(item, dict) and item.get("name")
    }
    field_names = {name for group in step_field_groups.values() for name in group if name != "standardization"}
    step_ranges = {
        name: _merge_step_range(
            {"unit": def_map.get(name, {}).get("unit", ""), "prompt_kind": "inputs"},
            def_map.get(name),
        )
        for name in field_names
    }
    return {
        "key": f"{selected}_ks03221_v1",
        "kind": kind,
        "chemical_label": chemical_name,
        "method_name": method_name,
        "eyebrow": f"KS 03-221:1983 · {len(steps)} sequential procedure checks · {chemical_name}",
        "title": f"{chemical_name} — {title}",
        "description": (
            "Follow the referenced bench procedure in order. The displayed step durations and temperatures are from KS 03-221:1983; "
            "enter the actual measured values at the matching checkpoints."
        ),
        "step_count": len(steps),
        "final_step": len(steps),
        "steps": steps,
        "step_fields": step_fields,
        "step_field_groups": step_field_groups,
        "step_ranges": step_ranges,
        "step_wait_seconds": step_wait_seconds,
        "titre_steps": {},
        "standardization_normality_fields": tuple(
            definition.get("name")
            for definition in (definitions or [])
            if isinstance(definition, dict) and definition.get("uses_standardization")
        ),
    }


def _tokens(value: object) -> set[str]:
    return set(re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).split())


def _chemical_searchable_text(chemical) -> str:
    if chemical is None:
        return ""
    return " ".join(
        str(value or "").casefold()
        for value in (
            getattr(chemical, "name", ""),
            getattr(chemical, "code", ""),
        )
    )


def is_pac_chemical(chemical) -> bool:
    """Return True if the chemical is Polyaluminium Chloride (PAC)."""
    text = _chemical_searchable_text(chemical)
    if not text.strip():
        return False
    tokens = _tokens(text)
    return (
        "polyaluminium chloride" in text
        or "polyaluminum chloride" in text
        or "pac" in tokens
        or "alₙ(oh)" in text
        or "al2(oh)" in text
    )


def is_aluminium_sulphate_chemical(chemical) -> bool:
    """Return True if the chemical is Aluminium Sulphate (Alum)."""
    text = _chemical_searchable_text(chemical)
    if not text.strip() or is_pac_chemical(chemical):
        return False
    tokens = _tokens(text)
    return (
        "aluminium sulphate" in text
        or "aluminium sulfate" in text
        or "aluminum sulphate" in text
        or "aluminum sulfate" in text
        or "al2(so4)3" in text
        or "al₂(so₄)₃" in text
        or "alum" in tokens
    )


def is_ph_parameter(parameter) -> bool:
    """Identify a pH specification without matching names such as phosphate."""
    if parameter is None:
        return False
    method = getattr(parameter, "method", None)
    text = " ".join(
        str(value or "")
        for value in (
            getattr(parameter, "parameter_name", ""),
            getattr(method, "method", ""),
        )
    )
    return "ph" in _tokens(text)


def is_alumina_parameter(parameter) -> bool:
    """Identify Aluminium Oxide (Al2O3) parameters for Aluminium Sulphate and PAC."""
    if parameter is None:
        return False
    name = str(getattr(parameter, "parameter_name", "") or "").casefold()
    return (
        "al2o3" in name
        or "al₂o₃" in name
        or "aluminium oxide" in name
        or "aluminum oxide" in name
    )


def is_basicity_parameter(parameter) -> bool:
    """Identify Basicity parameters for PAC and Aluminium Sulphate."""
    if parameter is None:
        return False
    method = getattr(parameter, "method", None)
    text = " ".join(
        str(value or "")
        for value in (
            getattr(parameter, "parameter_name", ""),
            getattr(method, "method", ""),
        )
    ).casefold()
    return "basicity" in _tokens(text) or "basicity" in text


def _general_ph_steps(chemical_name: str) -> tuple[str, ...]:
    label = chemical_name or "chemical"
    return (
        f"Accurately weigh or pipette a 1.00 g / 1.0 mL portion of the representative {label} sample.",
        f"Transfer the measured {label} sample quantitatively into a clean 100 mL volumetric flask.",
        "Add approximately 50 mL of carbon-dioxide-free deionized water to the volumetric flask.",
        f"Mix or swirl gently until the {label} is completely dissolved or uniformly dispersed.",
        "Adjust to 25 °C ± 2 °C and dilute carefully to the 100 mL calibration mark with deionized water.",
        "Stopper the flask and invert several times to ensure thorough mixing.",
        "Transfer the prepared solution into a clean 100 mL beaker.",
        "Rinse the calibrated pH meter electrode with deionized water and gently blot dry.",
        f"Immerse the electrode into the prepared {label} solution.",
        "Allow the reading to stabilize, then record the pH value.",
        "Rinse the electrode with deionized water after measurement.",
    )


def ph_procedure_for_chemical(chemical=None, parameter=None) -> dict:
    """Return the chemical-specific potentiometric pH procedure configuration."""
    resolved_chemical = chemical or getattr(parameter, "chemical", None)
    chemical_name = str(getattr(resolved_chemical, "name", "") or "").strip()

    if is_pac_chemical(resolved_chemical):
        steps = PAC_PH_PROCEDURE_STEPS
        return {
            "key": "pac_ph_dilution_v1",
            "chemical_family": "pac",
            "chemical_label": chemical_name or "Polyaluminium Chloride (PAC)",
            "method_name": PAC_PH_METHOD_NAME,
            "eyebrow": f"Controlled pH assay · {len(steps)} sequential checks · PAC (1% v/v)",
            "title": "PAC sample preparation and pH measurement",
            "description": (
                "Complete each 1% v/v liquid PAC preparation and measurement check in order. "
                "The next check unlocks 5 seconds after the previous check is recorded. "
                "At step 10, record the stabilized meter reading in the popup."
            ),
            "reading_step": 10,
            "final_step": len(steps),
            "step_count": len(steps),
            "steps": steps,
        }

    if is_aluminium_sulphate_chemical(resolved_chemical):
        steps = ALUMINIUM_SULPHATE_PH_PROCEDURE_STEPS
        return {
            "key": "alum_ph_1pct_wv_v1",
            "chemical_family": "aluminium_sulphate",
            "chemical_label": chemical_name or "Aluminium Sulphate",
            "method_name": ALUMINIUM_SULPHATE_PH_METHOD_NAME,
            "eyebrow": f"Controlled pH assay · {len(steps)} sequential checks · Aluminium Sulphate (1% w/v)",
            "title": "Aluminium Sulphate sample preparation and pH measurement",
            "description": (
                "Complete each 1% w/v Aluminium Sulphate aqueous solution preparation check in order. "
                "The next check unlocks 5 seconds after the previous check is recorded. "
                "At step 10, record the stabilized meter reading in the popup."
            ),
            "reading_step": 10,
            "final_step": len(steps),
            "step_count": len(steps),
            "steps": steps,
        }

    steps = _general_ph_steps(chemical_name)
    slug = re.sub(r"[^a-z0-9]+", "_", (chemical_name or "chemical").casefold()).strip("_") or "chemical"
    display_name = chemical_name or "Chemical"
    return {
        "key": f"{slug}_ph_potentiometric_v1",
        "chemical_family": "general",
        "chemical_label": display_name,
        "method_name": f"Potentiometric Determination of pH - {display_name}",
        "eyebrow": f"Controlled pH assay · {len(steps)} sequential checks · {display_name}",
        "title": f"{display_name} sample preparation and pH measurement",
        "description": (
            f"Complete each {display_name} pH preparation and measurement check in order. "
            "The next check unlocks 5 seconds after the previous check is recorded. "
            "At step 10, record the stabilized meter reading in the popup."
        ),
        "reading_step": 10,
        "final_step": len(steps),
        "step_count": len(steps),
        "steps": steps,
    }


def ph_method_matches_chemical(method, chemical) -> tuple[bool, str]:
    """Validate that a pH ChemicalAnalysisMethod does not belong to another chemical."""
    if method is None or chemical is None:
        return True, ""

    method_name = str(getattr(method, "method", "") or "").casefold()
    tags = [str(tag or "").casefold() for tag in (getattr(method, "tags", None) or [])]
    method_tokens = _tokens(f"{method_name} {' '.join(tags)}")

    spec_is_pac = (
        "polyaluminium chloride" in method_name
        or "polyaluminum chloride" in method_name
        or "pac" in method_tokens
        or "polyaluminium_chloride" in tags
        or "1pct_vv" in tags
        or "1% v/v" in method_name
    )
    spec_is_alum = (
        "aluminium sulphate" in method_name
        or "aluminium sulfate" in method_name
        or "aluminum sulphate" in method_name
        or "aluminum sulfate" in method_name
        or "aluminium_sulphate" in tags
        or "alum" in method_tokens
        or "1pct_wv" in tags
        or "1% w/v" in method_name
    )

    if is_aluminium_sulphate_chemical(chemical) and spec_is_pac and not spec_is_alum:
        return (
            False,
            f"'{method.method}' is configured for Polyaluminium Chloride (PAC). "
            f"Select the Aluminium Sulphate pH method ('{ALUMINIUM_SULPHATE_PH_METHOD_NAME}').",
        )
    if is_pac_chemical(chemical) and spec_is_alum and not spec_is_pac:
        return (
            False,
            f"'{method.method}' is configured for Aluminium Sulphate. "
            f"Select the PAC pH method ('{PAC_PH_METHOD_NAME}').",
        )
    return True, ""


def ph_reading_definition(definitions):
    """Return the configured method input that represents the pH reading."""
    candidates = [
        item for item in definitions
        if isinstance(item, dict) and not item.get("uses_standardization")
    ]
    explicit = []
    for item in candidates:
        searchable = " ".join(
            str(item.get(key) or "")
            for key in ("name", "label", "unit")
        )
        if "ph" in _tokens(searchable):
            explicit.append(item)
    if len(explicit) == 1:
        return explicit[0]
    if len(explicit) > 1:
        return next(
            (item for item in explicit if "ph" in _tokens(item.get("unit"))),
            explicit[0],
        )
    return candidates[0] if len(candidates) == 1 else None


def is_pac_alumina_edta_method(method) -> bool:
    """Return True when the configured method is PAC Complexometric Backtitration (EDTA Method)."""
    if method is None:
        return False
    method_name = str(getattr(method, "method", method) or "").strip()
    if method_name == ALUMINA_PAC_EDTA_METHOD_NAME:
        return True
    normalized = method_name.casefold()
    return (
        ("pac" in normalized or "backtitration" in normalized or "back-titration" in normalized)
        and "edta" in normalized
        and "basicity" not in normalized
    )


def is_kemira_basicity_method(method) -> bool:
    """Return True when the configured Basicity method uses Acid-Digestion KF Back-Titration."""
    if method is None:
        return False
    method_name = str(getattr(method, "method", method) or "").casefold()
    return "basicity" in method_name or "kf back-titration" in method_name


def basicity_procedure_for_chemical(chemical=None, parameter=None) -> dict | None:
    """Return applicable basicity SOP metadata for PAC and Kemira Aluminium Sulphate assays."""
    resolved_chemical = chemical or getattr(parameter, "chemical", None)
    chemical_name = str(getattr(resolved_chemical, "name", "") or "").strip()
    method = getattr(parameter, "method", None) if parameter is not None else None
    method_name = str(getattr(method, "method", "") or "").strip()

    if is_pac_chemical(resolved_chemical):
        steps = PAC_BASICITY_PROCEDURE_STEPS
        return {
            "key": "pac_kemira_basicity_v1",
            "chemical_family": "pac",
            "chemical_label": chemical_name or "Polyaluminium Chloride (PAC)",
            "method_name": method_name or PAC_BASICITY_METHOD_NAME,
            "eyebrow": f"Timed Kemira KF Assay · {len(steps)} sequential steps · Liquid PAC",
            "title": f"{chemical_name or 'PAC'} — Basicity (Acid-Digestion KF Back-Titration)",
            "description": (
                "Follow each digestion and titration step in order. Each step unlocks 5 seconds after the "
                "previous check. Popups capture NaOH standardization (C₁), sample mass (m), H₂SO₄ addition (V₂, C₂), "
                "and final NaOH back-titre (V₁)."
            ),
            "safeguards": (
                "Transfer to a plastic beaker before adding 40 mL KF (prevents glass silica interference).",
                "Do not rinse flask walls after the 3-minute acid heating step.",
                "Leave % Si at 0.00 unless measurable silicone content is assayed.",
            ),
            "step_count": len(steps),
            "final_step": len(steps),
            "steps": steps,
        }

    if is_aluminium_sulphate_chemical(resolved_chemical):
        if method is not None and not is_kemira_basicity_method(method):
            return None
        steps = ALUMINIUM_SULPHATE_BASICITY_PROCEDURE_STEPS
        return {
            "key": "alum_kemira_basicity_v1",
            "chemical_family": "aluminium_sulphate",
            "chemical_label": chemical_name or "Aluminium Sulphate",
            "method_name": method_name or ALUMINIUM_SULPHATE_BASICITY_METHOD_NAME,
            "eyebrow": f"Timed Kemira KF Assay · {len(steps)} sequential steps · Aluminium Sulphate",
            "title": f"{chemical_name or 'Aluminium Sulphate'} — Basicity (Acid-Digestion KF Back-Titration)",
            "description": (
                "Follow each digestion and titration step in order. Each step unlocks 5 seconds after the "
                "previous check. Popups capture NaOH standardization (C₁), sample mass (m), H₂SO₄ addition (V₂, C₂), "
                "and final NaOH back-titre (V₁)."
            ),
            "safeguards": (
                "Transfer to a plastic beaker before adding 40 mL KF (prevents glass silica interference).",
                "Do not rinse flask walls after the 3-minute acid heating step.",
                "Confirm linked % Al₂O₃ and leave % Si at 0.00 unless assayed.",
            ),
            "step_count": len(steps),
            "final_step": len(steps),
            "steps": steps,
        }

    display_name = chemical_name or "Coagulant"
    steps = PAC_BASICITY_PROCEDURE_STEPS
    return {
        "key": "general_kemira_basicity_v1",
        "chemical_family": "general",
        "chemical_label": display_name,
        "method_name": method_name or PAC_BASICITY_METHOD_NAME,
        "eyebrow": f"Timed KF Back-Titration · {len(steps)} sequential steps · {display_name}",
        "title": f"{display_name} — Basicity Protocol",
        "description": (
            "Acid-digestion back-titration with potassium fluoride masking and standardized NaOH, "
            "normalized by the batch % Al₂O₃ content."
        ),
        "safeguards": (
            "Transfer to a plastic beaker before adding 40 mL KF.",
            "Assume % Si = 0.00 unless quantified.",
        ),
        "step_count": len(steps),
        "final_step": len(steps),
        "steps": steps,
    }


def is_alumina_edta_method(method) -> bool:
    """Return True when the configured method is Aluminium Sulphate's Complexometric Titration (EDTA Method)."""
    if method is None:
        return False
    method_name = str(getattr(method, "method", method) or "").strip()
    if method_name == ALUMINIUM_SULPHATE_ALUMINA_METHOD_NAME:
        return True
    normalized = method_name.casefold()
    if (
        "pac" in normalized
        or "backtitration" in normalized
        or "polyaluminium" in normalized
        or "polyaluminum" in normalized
    ):
        return False
    return "complexometric" in normalized and "edta" in normalized


def alumina_edta_input_definitions(existing_definitions=None):
    """Ensure Complexometric Titration (EDTA Method) always includes V1, V2, V3 before auto-populated V."""
    existing_by_name = {
        str(item.get("name") or "").strip(): dict(item)
        for item in (existing_definitions or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    }
    ordered_names = ["V1", "V2", "V3", "V", "E", "N1"]
    merged = []
    for base in ALUMINA_EDTA_STANDARD_INPUTS:
        name = base["name"]
        item = dict(base)
        existing = existing_by_name.get(name)
        if existing:
            if name in {"E", "N1"}:
                # Preserve bespoke labels/limits/standardization bindings when present.
                for key in ("label", "unit", "min_value", "max_value", "help_text", "uses_standardization", "standardization_value"):
                    if existing.get(key) not in (None, ""):
                        item[key] = existing[key]
                item["required"] = bool(existing.get("required", True))
            elif name == "V":
                # V is always auto-derived from V1..V3 and never manually required.
                item["required"] = False
                if existing.get("min_value") not in (None, ""):
                    item["min_value"] = existing["min_value"]
                if existing.get("max_value") not in (None, ""):
                    item["max_value"] = existing["max_value"]
        merged.append(item)

    for extra_name, extra_item in existing_by_name.items():
        if extra_name not in ordered_names:
            merged.append(extra_item)
    return merged


def alumina_procedure_for_chemical(*, chemical=None, parameter=None, method=None) -> dict | None:
    """Return chronological bench steps for Aluminium Oxide (Al2O3) EDTA titration."""
    if not is_alumina_parameter(parameter) or not is_alumina_edta_method(method):
        return None
    chemical_name = str(getattr(chemical, "name", "") or "Aluminium Sulphate").strip() or "Aluminium Sulphate"
    steps = ALUMINA_EDTA_PROCEDURE_STEPS
    return {
        "key": "alumina_edta_triplicate_v1",
        "kind": "alumina_edta",
        "chemical_label": chemical_name,
        "method_name": getattr(method, "method", ALUMINIUM_SULPHATE_ALUMINA_METHOD_NAME),
        "eyebrow": f"Timed Complexometric Assay · {len(steps)} sequential steps · KS 85:2007",
        "title": f"{chemical_name} — Aluminium Oxide (Al₂O₃) Complexometric Titration",
        "description": (
            "Follow each bench step in chronological order. The next step unlocks 5 seconds after the "
            "previous step is confirmed. Steps 1, 2, 5, 6, and 7 capture standardization (N₁), sample mass (E), "
            "and triplicate zinc chloride titres (v₁, v₂, v₃) to auto-populate V = (v₁ + v₂ + v₃) / 3."
        ),
        "step_count": len(steps),
        "final_step": len(steps),
        "steps": steps,
        "step_fields": dict(ALUMINA_EDTA_STEP_FIELD_MAP),
        "step_field_groups": {
            1: ("standardization",),
            2: ("E",),
            5: ("V1",),
            6: ("V2",),
            7: ("V3",),
        },
        "step_ranges": {
            "E": {"min": "9.50", "max": "20.50", "unit": "g", "presets": ("10.00", "20.00"), "prompt_kind": "weight"},
            "V1": {"min": "0.01", "max": "20.00", "unit": "mL", "prompt_kind": "volume"},
            "V2": {"min": "0.01", "max": "20.00", "unit": "mL", "prompt_kind": "volume"},
            "V3": {"min": "0.01", "max": "20.00", "unit": "mL", "prompt_kind": "volume"},
        },
        "titre_steps": {"V1": 5, "V2": 6, "V3": 7},
        "derived_average": {"target": "V", "sources": ("V1", "V2", "V3"), "label": "V = (v₁ + v₂ + v₃) / 3"},
        "standardization_normality_fields": ("N1",),
    }


def _merge_step_range(proc_range: dict, definition: dict | None) -> dict:
    """Intersect procedural range hints with explicit method min/max bounds when present."""
    merged = dict(proc_range)
    if not isinstance(definition, dict):
        return merged
    raw_min = definition.get("min_value")
    raw_max = definition.get("max_value")
    try:
        m_min = Decimal(str(raw_min)) if raw_min not in (None, "") else None
    except (InvalidOperation, ValueError):
        m_min = None
    try:
        m_max = Decimal(str(raw_max)) if raw_max not in (None, "") else None
    except (InvalidOperation, ValueError):
        m_max = None
    try:
        p_min = Decimal(str(merged.get("min"))) if merged.get("min") not in (None, "") else None
    except (InvalidOperation, ValueError):
        p_min = None
    try:
        p_max = Decimal(str(merged.get("max"))) if merged.get("max") not in (None, "") else None
    except (InvalidOperation, ValueError):
        p_max = None

    if m_min is not None and p_min is not None:
        eff_min = max(m_min, p_min) if (m_max is None or max(m_min, p_min) <= (p_max or m_max)) else m_min
    else:
        eff_min = m_min if m_min is not None else p_min

    if m_max is not None and p_max is not None:
        eff_max = min(m_max, p_max) if (eff_min is None or min(m_max, p_max) >= eff_min) else m_max
    else:
        eff_max = m_max if m_max is not None else p_max

    if eff_min is not None:
        merged["min"] = format(eff_min.normalize(), "f") if eff_min != 0 else "0"
    if eff_max is not None:
        merged["max"] = format(eff_max.normalize(), "f")
    return merged


def build_assay_procedure_for_parameter(
    *,
    chemical=None,
    parameter=None,
    method=None,
    definitions=None,
    has_standardization: bool = False,
) -> dict | None:
    """Build the unified chronological checklist & step-popup specification for any non-pH formula assay."""
    if parameter is None or is_ph_parameter(parameter):
        return None
    resolved_method = method or getattr(parameter, "method", None)
    if resolved_method is None:
        return None

    def_map = {
        str(d.get("name") or "").strip(): d
        for d in (definitions or [])
        if isinstance(d, dict) and str(d.get("name") or "").strip()
    }

    hypochlorite_proc = calcium_hypochlorite_procedure_for_parameter(
        chemical=chemical,
        parameter=parameter,
        method=resolved_method,
    )
    if hypochlorite_proc is not None:
        hypochlorite_proc["step_ranges"] = {
            name: _merge_step_range(config, def_map.get(name))
            for name, config in hypochlorite_proc.get("step_ranges", {}).items()
        }
        return hypochlorite_proc

    lime_proc = lime_procedure_for_parameter(
        chemical=chemical,
        parameter=parameter,
        method=resolved_method,
    )
    if lime_proc is not None:
        lime_proc["step_ranges"] = {
            name: _merge_step_range(config, def_map.get(name))
            for name, config in lime_proc.get("step_ranges", {}).items()
        }
        return lime_proc

    alum_proc = alumina_procedure_for_chemical(
        chemical=chemical,
        parameter=parameter,
        method=resolved_method,
    )
    if alum_proc is not None:
        step_ranges = {
            fname: _merge_step_range(cfg, def_map.get(fname))
            for fname, cfg in alum_proc.get("step_ranges", {}).items()
        }
        alum_proc["step_ranges"] = step_ranges
        return alum_proc

    resolved_chemical = chemical or getattr(parameter, "chemical", None)
    chemical_name = str(getattr(resolved_chemical, "name", "") or "Chemical").strip() or "Chemical"
    param_name = str(getattr(parameter, "parameter_name", "") or "Assay").strip() or "Assay"
    method_name = str(getattr(resolved_method, "method", "") or "").strip()

    if is_alumina_parameter(parameter) and is_pac_alumina_edta_method(resolved_method):
        steps = ALUMINA_PAC_EDTA_PROCEDURE_STEPS
        raw_ranges = {
            "m": {"min": "0.50", "max": "5.00", "default": "2.00", "unit": "g", "presets": ("1.00", "2.00", "5.00"), "prompt_kind": "weight"},
            "V0": {"min": "15.00", "max": "25.00", "default": "20.00", "unit": "mL", "presets": ("20.00",), "prompt_kind": "volume"},
            "V1": {"min": "15.00", "max": "35.00", "default": "25.00", "unit": "mL", "presets": ("20.00", "25.00"), "prompt_kind": "volume"},
            "V2": {"min": "0.01", "max": "50.00", "unit": "mL", "prompt_kind": "volume"},
        }
        return {
            "key": "pac_alumina_backtitration_v1",
            "kind": "pac_alumina_edta",
            "chemical_label": chemical_name,
            "method_name": method_name or ALUMINA_PAC_EDTA_METHOD_NAME,
            "eyebrow": f"Timed Back-Titration Assay · {len(steps)} sequential steps · PAC Al₂O₃",
            "title": f"{chemical_name} — Aluminium Oxide (Al₂O₃) Complexometric Back-Titration",
            "description": (
                "Follow each PAC Al₂O₃ preparation and titration step in order. Each step unlocks 5 seconds after "
                "the previous check, capturing reagent standardization (C₁, C₂), PAC sample mass (m), aliquot (V₀), "
                "EDTA addition (V₁), and final ZnSO₄ back-titre (V₂)."
            ),
            "step_count": len(steps),
            "final_step": len(steps),
            "steps": steps,
            "step_fields": {1: "standardization", 2: "m", 3: "V0", 4: "V1", 5: "V2"},
            "step_field_groups": {
                1: ("standardization",),
                2: ("m",),
                3: ("V0",),
                4: ("V1",),
                5: ("V2",),
            },
            "step_ranges": {k: _merge_step_range(v, def_map.get(k)) for k, v in raw_ranges.items()},
            "titre_steps": {},
            "standardization_normality_fields": ("C1", "C2"),
        }

    basicity_proc = basicity_procedure_for_chemical(chemical=resolved_chemical, parameter=parameter)
    if basicity_proc is not None and is_basicity_parameter(parameter):
        steps = basicity_proc["steps"]
        raw_ranges = {
            "m": {"min": "1.80", "max": "2.20", "default": "2.00", "unit": "g", "presets": ("2.00",), "prompt_kind": "weight"},
            "V2": {"min": "15.00", "max": "25.00", "default": "20.00", "unit": "mL", "presets": ("20.00",), "prompt_kind": "volume"},
            "C2": {"min": "0.05", "max": "1.00", "default": "0.25", "unit": "mol/L", "presets": ("0.25",), "prompt_kind": "reagent"},
            "V1": {"min": "0.01", "max": "100.00", "unit": "mL", "prompt_kind": "volume"},
            "al2o3_percent": {"min": "0.01", "max": "100.00", "unit": "% m/m", "prompt_kind": "inputs"},
            "silicon_percent": {"min": "0", "max": "100.00", "default": "0.00", "unit": "% m/m", "prompt_kind": "inputs"},
        }
        return {
            **basicity_proc,
            "kind": "basicity_kemira",
            "step_fields": {1: "standardization", 2: "m", 3: "V2", 5: "V1"},
            "step_field_groups": {
                1: ("standardization", "al2o3_percent", "silicon_percent"),
                2: ("m",),
                3: ("V2", "C2"),
                5: ("V1",),
            },
            "step_ranges": {k: _merge_step_range(v, def_map.get(k)) for k, v in raw_ranges.items()},
            "titre_steps": {},
            "standardization_normality_fields": ("C1",),
        }

    # Generic chronological procedure for any other formula-driven assay.
    std_fields = [d["name"] for d in (definitions or []) if d.get("uses_standardization")]
    value_defs = [d for d in (definitions or []) if not d.get("uses_standardization")]
    if not value_defs and not std_fields:
        return None

    steps_list = []
    step_fields = {}
    step_field_groups = {}
    step_ranges = {}
    if std_fields or has_standardization:
        step_num = len(steps_list) + 1
        steps_list.append(
            f"Select or freshly standardize the reagent pair to confirm {', '.join(std_fields) or 'standard normality'}."
        )
        step_fields[step_num] = "standardization"
        step_field_groups[step_num] = ("standardization",)

    for d in value_defs:
        fname = str(d.get("name") or "").strip()
        flabel = str(d.get("label") or fname).strip()
        funit = str(d.get("unit") or "").strip()
        unit_suffix = f" ({funit})" if funit else ""
        min_v = d.get("min_value")
        max_v = d.get("max_value")
        range_hint = ""
        if min_v not in (None, "") and max_v not in (None, ""):
            range_hint = f" (range {min_v}–{max_v}{unit_suffix})"
        step_num = len(steps_list) + 1
        steps_list.append(f"Measure and record {flabel}{unit_suffix}{range_hint}.")
        step_fields[step_num] = fname
        step_field_groups[step_num] = (fname,)
        step_ranges[fname] = _merge_step_range({"unit": funit, "prompt_kind": "inputs"}, d)

    slug = re.sub(r"[^a-z0-9]+", "_", f"{chemical_name}_{param_name}".casefold()).strip("_") or "assay"
    return {
        "key": f"{slug}_chronological_v1",
        "kind": "general_formula",
        "chemical_label": chemical_name,
        "method_name": method_name or param_name,
        "eyebrow": f"Timed Laboratory Assay · {len(steps_list)} sequential steps · {chemical_name}",
        "title": f"{chemical_name} — {param_name}",
        "description": (
            f"Complete each chronological step for {param_name}. Each step unlocks 5 seconds after the "
            "previous check and captures the required formula value via popup."
        ),
        "step_count": len(steps_list),
        "final_step": len(steps_list),
        "steps": tuple(steps_list),
        "step_fields": step_fields,
        "step_field_groups": step_field_groups,
        "step_ranges": step_ranges,
        "titre_steps": {},
        "standardization_normality_fields": tuple(std_fields),
    }


def basicity_method_matches_chemical(method, chemical) -> tuple[bool, str]:
    """Validate that a Basicity ChemicalAnalysisMethod matches the target coagulant."""
    if method is None or chemical is None:
        return True, ""

    method_name = str(getattr(method, "method", "") or "").casefold()
    tags = [str(tag or "").casefold() for tag in (getattr(method, "tags", None) or [])]
    method_tokens = _tokens(f"{method_name} {' '.join(tags)}")

    spec_is_pac = (
        "polyaluminium chloride" in method_name
        or "polyaluminum chloride" in method_name
        or "pac" in method_tokens
        or "kemira_pac" in tags
        or "polyaluminium_chloride" in tags
    )
    spec_is_alum = (
        "aluminium sulphate" in method_name
        or "aluminium sulfate" in method_name
        or "aluminum sulphate" in method_name
        or "aluminum sulfate" in method_name
        or "aluminium_sulphate" in tags
        or "alum" in method_tokens
        or "solid_alum" in tags
    )

    if is_aluminium_sulphate_chemical(chemical) and spec_is_pac and not spec_is_alum:
        return (
            False,
            f"'{method.method}' is configured for Polyaluminium Chloride (PAC). "
            f"Select '{ALUMINIUM_SULPHATE_BASICITY_METHOD_NAME}'.",
        )
    if is_pac_chemical(chemical) and spec_is_alum and not spec_is_pac:
        return (
            False,
            f"'{method.method}' is configured for Aluminium Sulphate. "
            f"Select '{PAC_BASICITY_METHOD_NAME}'.",
        )
    return True, ""


def compute_kemira_basicity_metrics(*, m, v2, c2, v1, c1, al2o3_percent, silicon_percent=0) -> dict:
    """Compute intermediate and final stoichiometric metrics for Kemira basicity."""
    try:
        dec_m = Decimal(str(m))
        dec_v2 = Decimal(str(v2))
        dec_c2 = Decimal(str(c2))
        dec_v1 = Decimal(str(v1))
        dec_c1 = Decimal(str(c1))
        dec_al2o3 = Decimal(str(al2o3_percent))
        dec_si = Decimal(str(silicon_percent if silicon_percent not in (None, "") else 0))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("All basicity measurements must be valid decimal values.") from exc

    if dec_m <= 0 or dec_al2o3 <= 0:
        raise ValueError("Sample weight (m) and % Al₂O₃ must be positive.")

    h_added_mmol = Decimal("2") * dec_v2 * dec_c2
    naoh_titrated_mmol = dec_v1 * dec_c1
    net_oh_mmol = h_added_mmol - naoh_titrated_mmol
    bound_oh_mol_per_kg = net_oh_mmol / dec_m
    al_mol_per_kg = (dec_al2o3 * Decimal("20")) / Decimal("101.96")
    si_mol_per_kg = (dec_si * Decimal("10")) / Decimal("28.0855")
    al_percent = dec_al2o3 / (Decimal("101.96") / (Decimal("2") * Decimal("26.98")))
    oh_al_ratio = (bound_oh_mol_per_kg - (Decimal("6") * si_mol_per_kg)) / al_mol_per_kg
    basicity_percent = (oh_al_ratio * Decimal("100")) / Decimal("3")

    return {
        "h_added_mmol": h_added_mmol.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "naoh_titrated_mmol": naoh_titrated_mmol.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "bound_oh_mol_per_kg": bound_oh_mol_per_kg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "al_percent": al_percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "al_mol_per_kg": al_mol_per_kg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "si_mol_per_kg": si_mol_per_kg.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
        "oh_al_ratio": oh_al_ratio.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "basicity_percent": basicity_percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
    }
