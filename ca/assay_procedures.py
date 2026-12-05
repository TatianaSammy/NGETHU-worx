"""Shared identification and procedure details for specialized assays."""

from __future__ import annotations

import re


PH_PROCEDURE_STEPS = (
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


def _tokens(value: object) -> set[str]:
    return set(re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).split())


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
