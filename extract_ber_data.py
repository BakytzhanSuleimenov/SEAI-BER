#!/usr/bin/env python3
"""
SEAI BER Building Energy & Thermal Parameter Extraction Pipeline (Caveat-Aware v2).

Reads the SEAI National BER Public Search dataset (BERPublicsearch.txt) and
extracts clean, aggregated datasets while accounting for official SEAI, CSO,
and peer-reviewed literature caveats:

  1. Zero-drop TSV parsing (csv.QUOTE_NONE) preserving all 1,416,995 rows.
  2. CSO-aligned default exclusion of unbuilt design-stage 'Provisional' BERs
     (opt back in via --include-provisional).
  3. Dual BER Rating Scales:
       - Pre-24 May 2026 15-band scale (A1-G) for historical & B2 retrofit continuity.
       - Post-24 May 2026 EU EPBD recast 8-band scale (A0-G, incl. Zero Emission
         Building A0 <= 42 kWh/m2/yr, CO2 <= 5, zero on-site fossil fuel, and
         revised D<=275 / E<=325 / F<=375 / G>375 cutoffs).
  4. DEAP 4.3.1 (2026) Electricity Grid Factor Normalization:
       - Removes historical electricity PEF drift (2.70 -> 1.50) and CO2 drift
         (0.643 -> 0.1685 kg/kWh) across 2008-2026 certificates, reporting BOTH
         as-published and 2026-normalized primary energy & CO2 alongside
         PEF-invariant Delivered (final) energy.
  5. Reconstructed Delivered Energy (~96% coverage vs 34% reported TotalDeliveredEnergy),
     excluding unreported communal-heating zeros.
  6. Exposed-Element U-Values (Area > 0 & U > 0) PLUS non-default U-values
     separating conservative DEAP Table S3/2.21 age-band defaults (Ahern & Norton).
  7. Certificate expiry (>10 years old), MultiDwellingMPRN, and caveat sensitivity
     benchmarking against CSO Q3 2026 Census-2022 weights & Coyne & Denny (2021).

Usage:
    uv run --with openpyxl python extract_ber_data.py --excel
    uv run python extract_ber_data.py --valid-only --output-dir extracted_data_valid10yr
    uv run python extract_ber_data.py --include-provisional
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Configuration & Official SEAI / CSO Taxonomy Definitions
# ---------------------------------------------------------------------------

PEF_ELEC_2026 = 1.50       # DEAP 4.3.1 (May 2026) Table 12.1 Electricity Total PEF
CO2_ELEC_2026 = 0.1685     # DEAP 4.3.1 (May 2026) Table 12.1 Electricity kgCO2/kWh

# DEAP base age-band default U-values (Ahern & Norton 2016/2020; DEAP Table S3/2.21 & 2.17)
DEAP_WALL_DEFAULTS = {2.20, 2.10, 1.73, 1.10, 0.60, 0.55, 0.37, 0.27, 0.21}
DEAP_ROOF_DEFAULTS = {2.30, 0.40, 0.35, 0.25, 0.22, 0.20, 0.16}
DEAP_DOOR_DEFAULTS = {3.00}

REQUIRED_COLUMNS = [
    # Identifiers & classification
    "CountyName",
    "DwellingTypeDescr",
    "Year_of_Construction",
    "TypeofRating",
    "PurposeOfRating",
    "DateOfAssessment",
    "EnergyRating",
    "BerRating",
    "CO2Rating",
    "MultiDwellingMPRN",
    # Geometry & areas
    "GroundFloorArea(sq m)",  # Total Treated Floor Area (TFA) in SEAI DEAP
    "WallArea",
    "RoofArea",
    "FloorArea",
    "WindowArea",
    "DoorArea",
    "NoStoreys",
    "GroundFloorHeight",
    "FirstFloorHeight",
    "LivingAreaPercent",
    # U-values & envelope thermal parameters
    "UValueWall",
    "UValueRoof",
    "UValueFloor",
    "UValueWindow",
    "UvalueDoor",
    "ThermalBridgingFactor",
    "ThermalMassCategory",
    "StructureType",
    "FirstWallType_Description",
    "PredominantRoofType",
    # Ventilation, airtightness, lighting
    "VentilationMethod",
    "HeatExchangerEff",
    "PermeabilityTest",
    "PermeabilityTestResult",
    "NoOfSidesSheltered",
    "LowEnergyLightingPercent",
    # Heating, water, renewables, cylinder insulation
    "MainSpaceHeatingFuel",
    "MainWaterHeatingFuel",
    "HSMainSystemEfficiency",
    "WHMainSystemEff",
    "SolarHotWaterHeating",
    "InsulationType",
    "InsulationThickness",
    # Delivered energy (kWh/yr)
    "TotalDeliveredEnergy",
    "DeliveredLightingEnergy",
    "DeliveredEnergyPumpsFans",
    "DeliveredEnergyMainWater",
    "DeliveredEnergyMainSpace",
    "DeliveredEnergySecondarySpace",
    "DeliveredEnergySupplementaryWater",
    # Primary energy (kWh/yr)
    "PrimaryEnergyLighting",
    "PrimaryEnergyPumpsFans",
    "PrimaryEnergyMainWater",
    "PrimaryEnergyMainSpace",
    "PrimaryEnergySecondarySpace",
    "PrimaryEnergySupplementaryWater",
    # CO2 end-use components (kgCO2/yr) for exact 2026 grid CO2 normalization
    "CO2Lighting",
    "CO2PumpsFans",
    "CO2MainWater",
    "CO2MainSpace",
    "CO2SecondarySpace",
    "CO2SupplementaryWater",
    # On-site renewable production (kWh/yr) & conversion factors
    "FirstEnerProdDelivered",
    "FirstEnerProdConvFactor",
    "FirstEnerProdCO2EmissionFactor",
    "SecondEnerProdDelivered",
    "SecondEnerProdConvFactor",
    "SecondEnerProdCO2EmissionFactor",
    "ThirdEnerProdDelivered",
    "ThirdEnerProdConvFactor",
    "ThirdEnerProdCO2EmissionFactor",
    # Small area anonymisation diagnostic
    "SA_Code",
    "prob_smarea_error_0corr",
]

DWELLING_CATEGORY_MAP = {
    "Detached house": "Detached",
    "Semi-detached house": "Attached",
    "Mid-terrace house": "Attached",
    "End of terrace house": "Attached",
    "Terraced house": "Attached",
    "Mid-floor apartment": "Apartment",
    "Top-floor apartment": "Apartment",
    "Ground-floor apartment": "Apartment",
    "Maisonette": "Apartment",
    "Apartment": "Apartment",
    "House": "House (Unspecified)",
    "Basement Dwelling": "Basement Dwelling",
}

# Pre-24 May 2026 official 15-band scale (CSO Table A)
BER_BAND_ORDER = [
    "A1", "A2", "A3",
    "B1", "B2", "B3",
    "C1", "C2", "C3",
    "D1", "D2",
    "E1", "E2",
    "F", "G",
]
BER_BAND_BINS = [-np.inf, 25, 50, 75, 100, 125, 150, 175, 200, 225, 260, 300, 340, 380, 450, np.inf]

# Parent 7-letter grade of pre-2026 scale (CSO interim compatibility mapping)
BER_GRADE_ORDER = ["A", "B", "C", "D", "E", "F", "G"]

# Post-24 May 2026 official 8-band EU EPBD recast scale (CSO Table B / DEAP 4.3.1)
BER_2026_ORDER = ["A0", "A", "B", "C", "D", "E", "F", "G"]
BER_2026_BINS = [-np.inf, 75, 150, 225, 275, 325, 375, np.inf]
BER_2026_BASE_LABELS = ["A", "B", "C", "D", "E", "F", "G"]

ERA_ORDER = [
    "Pre-1940",
    "1940-1966",
    "1967-1977",
    "1978-1990",
    "1991-2004",
    "2005-2010",
    "2011-2018",
    "2019+",
]
ERA_BINS = [-np.inf, 1939, 1966, 1977, 1990, 2004, 2010, 2018, np.inf]

BUILDING_CATEGORY_ORDER = [
    "Detached",
    "Attached",
    "Apartment",
    "House (Unspecified)",
    "Basement Dwelling",
]

FOSSIL_FUEL_KEYWORDS = (
    "gas", "oil", "lpg", "coal", "peat", "anthracite", "smokeless", "solid multi",
)


def normalize_county(county_name: str) -> str:
    """Map SEAI's 55 CountyName regions to the 26 standard Irish counties."""
    if not isinstance(county_name, str) or not county_name:
        return "Unknown"
    s = county_name.strip()
    if s.startswith("Dublin") or s == "Co. Dublin":
        return "Dublin"
    if s.endswith(" City"):
        return s[:-5].strip()
    if s.startswith("Co. "):
        return s[4:].strip()
    return s


def classify_heating_system(fuel_series: pd.Series, eff_series: pd.Series) -> pd.Series:
    """Group main space heating fuel + system type (splitting Heat Pumps from Direct Electric)."""
    f = fuel_series.fillna("").str.strip()
    fl = f.str.lower()
    out = pd.Series("Other / Unspecified", index=fuel_series.index, dtype="object")

    out = np.where(fl.str.contains("mains gas"), "Mains Gas", out)
    out = np.where(fl.str.contains("heating oil"), "Heating Oil", out)
    out = np.where(fl.str.contains("lpg"), "LPG", out)
    out = np.where(
        fl.str.contains("solid") | fl.str.contains("coal") | fl.str.contains("peat")
        | fl.str.contains("smokeless") | fl.str.contains("anthracite"),
        "Solid Fuel (Coal/Peat/Multi)",
        out,
    )
    out = np.where(
        fl.str.contains("wood") | fl.str.contains("biomass") | fl.str.contains("pellet") | fl.str.contains("bio"),
        "Biomass / Wood",
        out,
    )

    is_elec = fl == "electricity"
    is_hp = is_elec & (eff_series >= 150.0)
    is_direct_elec = is_elec & (~is_hp)
    out = np.where(is_hp, "Electricity - Heat Pump", out)
    out = np.where(is_direct_elec, "Electricity - Direct/Storage", out)

    is_missing = f == ""
    out = np.where(is_missing, "Communal / Unspecified", out)
    return pd.Series(out, index=fuel_series.index, dtype="category")


def assign_ber_2026_grade(
    ber_series: pd.Series,
    co2_series: pd.Series,
    zero_fossil_mask: pd.Series,
    exact_a0_mask: pd.Series | None = None,
) -> pd.Series:
    """
    Assign official post-24 May 2026 8-band BER grade (A0, A, B, C, D, E, F, G):
      A0 (ZEB): BER <= 42 AND CO2 <= 5 AND zero on-site fossil fuel (or explicitly rated A0)
      A: <= 75, B: <= 150, C: <= 225, D: <= 275, E: <= 325, F: <= 375, G: > 375.
    """
    base = pd.cut(ber_series, bins=BER_2026_BINS, labels=BER_2026_BASE_LABELS, right=True).astype("object")
    is_a0 = (ber_series <= 42.0) & (co2_series <= 5.0) & zero_fossil_mask
    if exact_a0_mask is not None:
        is_a0 = is_a0 | exact_a0_mask
    out = np.where(ber_series.isna(), pd.NA, np.where(is_a0, "A0", base))
    return pd.Series(out, index=ber_series.index, dtype="string")


def load_and_prepare_full(
    input_path: Path,
    ber_max: float = 2500.0,
    ber_min: float = -500.0,
) -> tuple[pd.DataFrame, dict]:
    """
    Load BERPublicsearch.txt cleanly (QUOTE_NONE) and engineer all clean physical,
    2026-normalized, and caveat-flag columns prior to regime filtering.
    """
    t0 = time.time()
    print(f"[1/5] Loading {input_path} ...", flush=True)
    df = pd.read_csv(
        input_path,
        sep="\t",
        encoding="latin-1",
        usecols=REQUIRED_COLUMNS,
        quoting=csv.QUOTE_NONE,
        on_bad_lines="skip",
        low_memory=False,
    )
    raw_rows = len(df)
    print(f"      Loaded {raw_rows:,} rows x {df.shape[1]} columns in {time.time() - t0:.1f}s", flush=True)

    # Strip whitespace on string columns
    str_cols = [
        "CountyName", "DwellingTypeDescr", "TypeofRating", "PurposeOfRating",
        "EnergyRating", "MultiDwellingMPRN", "ThermalMassCategory", "StructureType",
        "FirstWallType_Description", "PredominantRoofType", "VentilationMethod",
        "PermeabilityTest", "MainSpaceHeatingFuel", "MainWaterHeatingFuel",
        "SolarHotWaterHeating", "InsulationType",
    ]
    for c in str_cols:
        df[c] = df[c].astype("string").str.strip()
        df.loc[df[c].isin(["", "Please select", "Select Roof Type", "nan", "None"]), c] = pd.NA

    # Exclude blatantly corrupt BER ratings / invalid floor areas (~55 rows, 0.004%)
    valid_row_mask = (
        df["BerRating"].notna()
        & (df["BerRating"] >= ber_min)
        & (df["BerRating"] <= ber_max)
        & (df["GroundFloorArea(sq m)"].notna())
        & (df["GroundFloorArea(sq m)"] > 0)
    )
    extreme_removed = int((~valid_row_mask).sum())
    df = df.loc[valid_row_mask].copy()

    # Assessment date & 10-year validity cutoff (official SEAI 10-yr BER validity)
    dates = pd.to_datetime(df["DateOfAssessment"].astype(str).str.slice(0, 11), format="%b %d %Y", errors="coerce")
    valid_dates = dates.where((dates >= "2002-01-01") & (dates <= "2026-12-31"))
    latest_date = valid_dates.max()
    expiry_cutoff = latest_date - pd.DateOffset(years=10)
    df["AssessYear"] = valid_dates.dt.year
    df["is_expired_10yr"] = valid_dates < expiry_cutoff
    df["is_post_may2026"] = df["EnergyRating"].isin(["A0", "A", "B", "C", "D", "E"]) | (valid_dates >= "2026-05-24")

    # Geographic & Building Type keys
    df["County"] = df["CountyName"].map(normalize_county)
    df["BuildingCategory"] = df["DwellingTypeDescr"].map(DWELLING_CATEGORY_MAP).fillna("Other")

    # Construction Year & Part L Era
    df["Year_Clean"] = df["Year_of_Construction"].where(
        (df["Year_of_Construction"] >= 1700) & (df["Year_of_Construction"] <= 2026)
    )
    df["ConstructionEra"] = pd.cut(df["Year_Clean"], bins=ERA_BINS, labels=ERA_ORDER, right=True).astype("string")

    # HVAC efficiencies & Heating System Group (Heat Pump vs Direct Electric)
    df["HSMainEff_Clean"] = df["HSMainSystemEfficiency"].where(
        (df["HSMainSystemEfficiency"] >= 10.0) & (df["HSMainSystemEfficiency"] <= 700.0)
    )
    df["WHMainEff_Clean"] = df["WHMainSystemEff"].where(
        (df["WHMainSystemEff"] >= 10.0) & (df["WHMainSystemEff"] <= 700.0)
    )
    df["HeatingSystemGroup"] = classify_heating_system(df["MainSpaceHeatingFuel"], df["HSMainEff_Clean"])

    # Zero on-site fossil fuel check (for A0 ZEB classification)
    hs_l = df["MainSpaceHeatingFuel"].fillna("").str.lower()
    wh_l = df["MainWaterHeatingFuel"].fillna("").str.lower()
    has_fossil = pd.Series(False, index=df.index)
    for kw in FOSSIL_FUEL_KEYWORDS:
        has_fossil = has_fossil | hs_l.str.contains(kw, regex=False) | wh_l.str.contains(kw, regex=False)
    zero_fossil = (~has_fossil) & (df["DeliveredEnergySecondarySpace"].fillna(0) == 0)

    # ------------------------------------------------------------------
    # Building Envelope Parameters (Exposed Elements + DEAP Default Flags)
    # ------------------------------------------------------------------
    tfa = df["GroundFloorArea(sq m)"]

    df["UWall_Clean"] = df["UValueWall"].where((df["WallArea"] > 0) & (df["UValueWall"] > 0) & (df["UValueWall"] <= 6.0))
    df["URoof_Clean"] = df["UValueRoof"].where((df["RoofArea"] > 0) & (df["UValueRoof"] > 0) & (df["UValueRoof"] <= 6.0))
    df["UFloor_Clean"] = df["UValueFloor"].where((df["FloorArea"] > 0) & (df["UValueFloor"] > 0) & (df["UValueFloor"] <= 6.0))
    df["UWindow_Clean"] = df["UValueWindow"].where((df["WindowArea"] > 0) & (df["UValueWindow"] > 0) & (df["UValueWindow"] <= 6.5))
    df["UDoor_Clean"] = df["UvalueDoor"].where((df["DoorArea"] > 0) & (df["UvalueDoor"] > 0) & (df["UvalueDoor"] <= 6.5))

    # DEAP conservative default U-value indicators & non-default means (Ahern & Norton caveat)
    uwall_def = df["UWall_Clean"].round(2).isin(DEAP_WALL_DEFAULTS)
    uroof_def = df["URoof_Clean"].round(2).isin(DEAP_ROOF_DEFAULTS)
    udoor_def = df["UDoor_Clean"].round(2).isin(DEAP_DOOR_DEFAULTS)

    df["UWall_NonDefault"] = df["UWall_Clean"].where(~uwall_def)
    df["URoof_NonDefault"] = df["URoof_Clean"].where(~uroof_def)
    df["UDoor_NonDefault"] = df["UDoor_Clean"].where(~udoor_def)
    df["pct_wall_on_deap_default"] = np.where(df["UWall_Clean"].notna(), uwall_def.astype("float32") * 100.0, np.nan)
    df["pct_roof_on_deap_default"] = np.where(df["URoof_Clean"].notna(), uroof_def.astype("float32") * 100.0, np.nan)
    df["pct_door_default_3_0"] = np.where(df["UDoor_Clean"].notna(), udoor_def.astype("float32") * 100.0, np.nan)
    df["pct_tb_default_0_15"] = (df["ThermalBridgingFactor"].round(2) == 0.15).astype("float32") * 100.0

    # Composite envelope thermal parameters (DEAP physical formulas)
    a_wall = df["WallArea"].clip(lower=0).fillna(0)
    a_roof = df["RoofArea"].clip(lower=0).fillna(0)
    a_floor = df["FloorArea"].clip(lower=0).fillna(0)
    a_win = df["WindowArea"].clip(lower=0).fillna(0)
    a_door = df["DoorArea"].clip(lower=0).fillna(0)
    a_env = a_wall + a_roof + a_floor + a_win + a_door
    df["TotalEnvelopeArea"] = a_env.where(a_env > 0)

    ua_plane = (
        df["UWall_Clean"].fillna(0) * a_wall
        + df["URoof_Clean"].fillna(0) * a_roof
        + df["UFloor_Clean"].fillna(0) * a_floor
        + df["UWindow_Clean"].fillna(0) * a_win
        + df["UDoor_Clean"].fillna(0) * a_door
    )
    df["UEnvelope_AreaWeighted"] = (ua_plane / a_env).where((a_env > 0) & (ua_plane > 0))

    y_tb = df["ThermalBridgingFactor"].where((df["ThermalBridgingFactor"] >= 0) & (df["ThermalBridgingFactor"] <= 0.8)).fillna(0)
    h_fabric = ua_plane + y_tb * a_env
    df["FabricHeatLoss_W_K"] = h_fabric.where((a_env > 0) & (h_fabric > 0))
    df["FabricHLI_W_m2K"] = (h_fabric / tfa).where((a_env > 0) & (h_fabric > 0) & ((h_fabric / tfa) <= 20.0))

    # Geometry ratios & heights
    facade_area = a_wall + a_win + a_door
    df["WindowToWallRatio"] = (a_win / facade_area).where((facade_area > 0) & (a_win >= 0))
    df["EnvelopeToFloorRatio"] = (a_env / tfa).where((a_env > 0) & ((a_env / tfa) <= 15.0))
    df["GroundFloorHeight_Clean"] = df["GroundFloorHeight"].where((df["GroundFloorHeight"] >= 1.5) & (df["GroundFloorHeight"] <= 6.0))
    df["FirstFloorHeight_Clean"] = df["FirstFloorHeight"].where((df["FirstFloorHeight"] >= 1.5) & (df["FirstFloorHeight"] <= 6.0))
    df["NoStoreys_Clean"] = df["NoStoreys"].where((df["NoStoreys"] >= 1) & (df["NoStoreys"] <= 9))

    # Airtightness & MVHR
    is_perm_tested = (df["PermeabilityTest"] == "YES") & (df["PermeabilityTestResult"] > 0) & (df["PermeabilityTestResult"] <= 2.0)
    df["AirPerm_ACH"] = df["PermeabilityTestResult"].where(is_perm_tested)
    df["AirPerm_q50"] = df["AirPerm_ACH"] * 20.0

    is_mvhr = df["VentilationMethod"] == "Bal.whole mech.vent heat recvr"
    df["MVHR_Eff_Clean"] = df["HeatExchangerEff"].where(is_mvhr & (df["HeatExchangerEff"] > 0) & (df["HeatExchangerEff"] <= 100.0))
    df["CylinderInsul_mm"] = df["InsulationThickness"].where((df["InsulationThickness"] > 0) & (df["InsulationThickness"] <= 300.0))

    # ------------------------------------------------------------------
    # Energy Consumption: Delivered, Primary & 2026 DEAP 4.3.1 Normalization
    # ------------------------------------------------------------------
    valid_deliv = (
        df["DeliveredEnergyMainSpace"].notna()
        & df["DeliveredEnergyMainWater"].notna()
        & df["DeliveredLightingEnergy"].notna()
        & df["PrimaryEnergyMainSpace"].notna()
    )
    deliv_space = df["DeliveredEnergyMainSpace"].fillna(0) + df["DeliveredEnergySecondarySpace"].fillna(0)
    deliv_water = df["DeliveredEnergyMainWater"].fillna(0) + df["DeliveredEnergySupplementaryWater"].fillna(0)
    deliv_light = df["DeliveredLightingEnergy"].fillna(0)
    deliv_pf = df["DeliveredEnergyPumpsFans"].fillna(0)
    deliv_total = deliv_space + deliv_water + deliv_light + deliv_pf
    deliv_per_m2 = deliv_total / tfa
    valid_deliv = valid_deliv & (deliv_total >= 0) & (deliv_per_m2 <= ber_max)

    df["DelivTotal_kWh_yr"] = deliv_total.where(valid_deliv)
    df["DelivTotal_kWh_m2_yr"] = deliv_per_m2.where(valid_deliv)
    df["DelivSpace_kWh_yr"] = deliv_space.where(valid_deliv)
    df["DelivSpace_kWh_m2_yr"] = (deliv_space / tfa).where(valid_deliv)
    df["DelivWater_kWh_yr"] = deliv_water.where(valid_deliv)
    df["DelivWater_kWh_m2_yr"] = (deliv_water / tfa).where(valid_deliv)
    df["DelivLighting_kWh_yr"] = deliv_light.where(valid_deliv)
    df["DelivLighting_kWh_m2_yr"] = (deliv_light / tfa).where(valid_deliv)
    df["DelivPumpsFans_kWh_yr"] = deliv_pf.where(valid_deliv)
    df["DelivPumpsFans_kWh_m2_yr"] = (deliv_pf / tfa).where(valid_deliv)

    prod_deliv = (
        df["FirstEnerProdDelivered"].fillna(0)
        + df["SecondEnerProdDelivered"].fillna(0)
        + df["ThirdEnerProdDelivered"].fillna(0)
    )
    has_prod_info = df["FirstEnerProdDelivered"].notna()
    df["OnsiteRenProd_kWh_yr"] = prod_deliv.where(has_prod_info)
    df["NetDeliv_kWh_yr"] = (df["DelivTotal_kWh_yr"] - prod_deliv).where(valid_deliv)
    df["NetDeliv_kWh_m2_yr"] = (df["NetDeliv_kWh_yr"] / tfa).where(valid_deliv)

    # Gross Primary Energy breakdown (as-published)
    valid_prim = df["PrimaryEnergyMainSpace"].notna() & df["PrimaryEnergyMainWater"].notna() & df["PrimaryEnergyLighting"].notna()
    prim_space = df["PrimaryEnergyMainSpace"].fillna(0) + df["PrimaryEnergySecondarySpace"].fillna(0)
    prim_water = df["PrimaryEnergyMainWater"].fillna(0) + df["PrimaryEnergySupplementaryWater"].fillna(0)
    prim_light = df["PrimaryEnergyLighting"].fillna(0)
    prim_pf = df["PrimaryEnergyPumpsFans"].fillna(0)
    prim_gross = prim_space + prim_water + prim_light + prim_pf
    valid_prim = valid_prim & (prim_gross >= 0) & ((prim_gross / tfa) <= ber_max + 500)

    df["PrimGross_kWh_yr"] = prim_gross.where(valid_prim)
    df["PrimGross_kWh_m2_yr"] = (prim_gross / tfa).where(valid_prim)
    df["PrimSpace_kWh_yr"] = prim_space.where(valid_prim)
    df["PrimWater_kWh_yr"] = prim_water.where(valid_prim)
    df["PrimLighting_kWh_yr"] = prim_light.where(valid_prim)
    df["PrimPumpsFans_kWh_yr"] = prim_pf.where(valid_prim)

    # Historical assessment-time electricity PEF (from 100% electric lighting)
    vlt = (df["DeliveredLightingEnergy"] > 5) & (df["PrimaryEnergyLighting"] > 0)
    df["ElecPEF_Hist"] = (df["PrimaryEnergyLighting"] / df["DeliveredLightingEnergy"]).where(vlt)
    df["ElecPEF_Hist"] = df["ElecPEF_Hist"].where((df["ElecPEF_Hist"] >= 1.4) & (df["ElecPEF_Hist"] <= 3.0))

    # DEAP 4.3.1 (May 2026) Electricity PEF (1.50) & CO2 (0.1685 kg/kWh) Normalization
    # All non-electric fuels in DEAP Table 12.1 have PEF <= 1.34; all electric end-uses have PEF >= 1.50.
    d_pe = np.zeros(len(df), dtype=np.float64)
    co2_norm_total = np.zeros(len(df), dtype=np.float64)
    for dcol, pcol, ccol in [
        ("DeliveredLightingEnergy", "PrimaryEnergyLighting", "CO2Lighting"),
        ("DeliveredEnergyPumpsFans", "PrimaryEnergyPumpsFans", "CO2PumpsFans"),
        ("DeliveredEnergyMainSpace", "PrimaryEnergyMainSpace", "CO2MainSpace"),
        ("DeliveredEnergySecondarySpace", "PrimaryEnergySecondarySpace", "CO2SecondarySpace"),
        ("DeliveredEnergyMainWater", "PrimaryEnergyMainWater", "CO2MainWater"),
        ("DeliveredEnergySupplementaryWater", "PrimaryEnergySupplementaryWater", "CO2SupplementaryWater"),
    ]:
        de = df[dcol].fillna(0).to_numpy(dtype=np.float64)
        pe = df[pcol].fillna(0).to_numpy(dtype=np.float64)
        co = df[ccol].fillna(0).to_numpy(dtype=np.float64)
        ratio = np.where(de > 1e-3, pe / np.where(de > 1e-3, de, 1.0), 0.0)
        is_elec = (de > 0) & (ratio >= 1.45)
        d_pe += np.where(is_elec, de * PEF_ELEC_2026 - pe, 0.0)
        co2_norm_total += np.where(is_elec, de * CO2_ELEC_2026, co)

    for dcol, pcol, ccol in [
        ("FirstEnerProdDelivered", "FirstEnerProdConvFactor", "FirstEnerProdCO2EmissionFactor"),
        ("SecondEnerProdDelivered", "SecondEnerProdConvFactor", "SecondEnerProdCO2EmissionFactor"),
        ("ThirdEnerProdDelivered", "ThirdEnerProdConvFactor", "ThirdEnerProdCO2EmissionFactor"),
    ]:
        de = df[dcol].fillna(0).to_numpy(dtype=np.float64)
        pf = df[pcol].fillna(0).to_numpy(dtype=np.float64)
        cf = df[ccol].fillna(0).to_numpy(dtype=np.float64)
        is_elec = (de > 0) & (pf >= 1.45)
        d_pe += np.where(is_elec, de * (pf - PEF_ELEC_2026), 0.0)
        co2_norm_total -= np.where(is_elec, de * CO2_ELEC_2026, de * cf)

    ber_norm = pd.Series(df["BerRating"].to_numpy(dtype=np.float64) + d_pe / tfa.to_numpy(dtype=np.float64), index=df.index)
    co2_norm = pd.Series(co2_norm_total / tfa.to_numpy(dtype=np.float64), index=df.index)
    df["BerRating_Norm2026"] = ber_norm.where(valid_deliv & (ber_norm >= ber_min) & (ber_norm <= ber_max))
    df["CO2_Norm2026"] = co2_norm.where(valid_deliv & df["CO2MainSpace"].notna() & (co2_norm >= -300) & (co2_norm <= 1000))

    # Net Primary & CO2 per dwelling (as-published)
    df["NetPrimary_kWh_yr"] = df["BerRating"] * tfa
    df["CO2_Clean"] = df["CO2Rating"].where((df["CO2Rating"] >= -300) & (df["CO2Rating"] <= 1000))
    df["CO2_Total_kg_yr"] = df["CO2_Clean"] * tfa

    # Standardized BER scales (BOTH pre-24 May 2026 and post-24 May 2026!)
    df["BER_Band"] = pd.cut(df["BerRating"], bins=BER_BAND_BINS, labels=BER_BAND_ORDER, right=True).astype(str)
    df["BER_Grade"] = df["BER_Band"].str[0]
    df["BER_Grade_2026"] = assign_ber_2026_grade(
        df["BerRating"], df["CO2_Clean"].fillna(999), zero_fossil, exact_a0_mask=(df["EnergyRating"] == "A0")
    )
    df["BER_Grade_2026_Norm"] = assign_ber_2026_grade(
        df["BerRating_Norm2026"], df["CO2_Norm2026"].fillna(999), zero_fossil
    )

    # Indicator columns (0..100 for direct percentage means)
    df["pct_heat_pump"] = (df["HeatingSystemGroup"] == "Electricity - Heat Pump").astype("float32") * 100.0
    df["pct_mains_gas"] = (df["HeatingSystemGroup"] == "Mains Gas").astype("float32") * 100.0
    df["pct_heating_oil"] = (df["HeatingSystemGroup"] == "Heating Oil").astype("float32") * 100.0
    df["pct_direct_electric"] = (df["HeatingSystemGroup"] == "Electricity - Direct/Storage").astype("float32") * 100.0
    df["pct_solid_fuel"] = (df["HeatingSystemGroup"] == "Solid Fuel (Coal/Peat/Multi)").astype("float32") * 100.0
    df["pct_solar_hw"] = (df["SolarHotWaterHeating"] == "YES").astype("float32") * 100.0
    df["pct_onsite_pv_or_ren"] = (prod_deliv > 0).astype("float32") * 100.0
    df["pct_mvhr"] = is_mvhr.astype("float32") * 100.0
    df["pct_permeability_tested"] = is_perm_tested.astype("float32") * 100.0
    df["pct_existing_rating"] = (df["TypeofRating"] == "Existing").astype("float32") * 100.0
    df["pct_final_newbuild"] = (df["TypeofRating"] == "Final").astype("float32") * 100.0
    df["pct_provisional"] = (df["TypeofRating"] == "Provisional").astype("float32") * 100.0
    df["pct_expired_over_10yr"] = df["is_expired_10yr"].fillna(False).astype("float32") * 100.0
    df["pct_multi_dwelling_mprn"] = (df["MultiDwellingMPRN"] == "YES").astype("float32") * 100.0
    df["pct_post_may2026_scale"] = df["is_post_may2026"].fillna(False).astype("float32") * 100.0
    df["pct_ber_A"] = (df["BER_Grade"] == "A").astype("float32") * 100.0
    df["pct_ber_B"] = (df["BER_Grade"] == "B").astype("float32") * 100.0
    df["pct_ber_C"] = (df["BER_Grade"] == "C").astype("float32") * 100.0
    df["pct_ber_DEFG"] = df["BER_Grade"].isin(["D", "E", "F", "G"]).astype("float32") * 100.0
    df["pct_ber2026_A0_A"] = df["BER_Grade_2026"].isin(["A0", "A"]).astype("float32") * 100.0

    audit = {
        "raw_rows_loaded": raw_rows,
        "extreme_ber_or_area_removed": extreme_removed,
        "latest_assessment_date": str(latest_date.date()),
        "ten_year_expiry_cutoff": str(expiry_cutoff.date()),
        "provisional_rows_in_raw": int((df["TypeofRating"] == "Provisional").sum()),
        "expired_over_10yr_in_raw": int(df["is_expired_10yr"].sum()),
        "post_may2026_scale_rows_in_raw": int(df["is_post_may2026"].sum()),
        "multi_dwelling_mprn_rows_in_raw": int((df["MultiDwellingMPRN"] == "YES").sum()),
        "sa_code_populated_pct": round(float(df["SA_Code"].notna().mean() * 100), 2),
        "sa_code_error_gt_5pct_rows": int((df["prob_smarea_error_0corr"] > 0.05).sum()),
        "deap_2026_elec_pef": PEF_ELEC_2026,
        "deap_2026_elec_co2_kg_kwh": CO2_ELEC_2026,
    }

    # Precompute exact-duplicate indicator on core physical/date subset (for sensitivity Table 11)
    dup_subset = [
        "CountyName", "DwellingTypeDescr", "Year_of_Construction", "TypeofRating",
        "DateOfAssessment", "BerRating", "GroundFloorArea(sq m)",
        "UValueWall", "UValueRoof", "UValueFloor", "UValueWindow", "UvalueDoor",
        "MainSpaceHeatingFuel", "HSMainSystemEfficiency",
    ]
    fe_mask = df["TypeofRating"] != "Provisional"
    is_dup_fe = pd.Series(False, index=df.index)
    is_dup_fe.loc[fe_mask] = df.loc[fe_mask, dup_subset].duplicated(keep="first")
    df["is_dup_fe_extra"] = is_dup_fe

    # Drop raw intermediate columns no longer needed after engineering derived features
    drop_raw = [
        "Year_of_Construction", "PurposeOfRating", "DateOfAssessment", "CO2Rating",
        "UValueWall", "UValueRoof", "UValueFloor", "UValueWindow", "UvalueDoor",
        "NoStoreys", "GroundFloorHeight", "FirstFloorHeight",
        "HeatExchangerEff", "PermeabilityTest", "PermeabilityTestResult",
        "HSMainSystemEfficiency", "WHMainSystemEff", "SolarHotWaterHeating",
        "InsulationType", "InsulationThickness", "TotalDeliveredEnergy",
        "DeliveredLightingEnergy", "DeliveredEnergyPumpsFans", "DeliveredEnergyMainWater",
        "DeliveredEnergyMainSpace", "DeliveredEnergySecondarySpace", "DeliveredEnergySupplementaryWater",
        "PrimaryEnergyLighting", "PrimaryEnergyPumpsFans", "PrimaryEnergyMainWater",
        "PrimaryEnergyMainSpace", "PrimaryEnergySecondarySpace", "PrimaryEnergySupplementaryWater",
        "CO2Lighting", "CO2PumpsFans", "CO2MainWater", "CO2MainSpace",
        "CO2SecondarySpace", "CO2SupplementaryWater",
        "FirstEnerProdDelivered", "FirstEnerProdConvFactor", "FirstEnerProdCO2EmissionFactor",
        "SecondEnerProdDelivered", "SecondEnerProdConvFactor", "SecondEnerProdCO2EmissionFactor",
        "ThirdEnerProdDelivered", "ThirdEnerProdConvFactor", "ThirdEnerProdCO2EmissionFactor",
        "SA_Code", "prob_smarea_error_0corr", "is_post_may2026",
    ]
    df.drop(columns=[c for c in drop_raw if c in df.columns], inplace=True)

    # Downcast float64 -> float32 and string -> category to slash memory footprint (~4x reduction)
    for c in df.columns:
        if df[c].dtype == np.float64:
            df[c] = df[c].astype(np.float32)
        elif pd.api.types.is_string_dtype(df[c]) or df[c].dtype == "object":
            df[c] = df[c].astype("category")

    gc.collect()
    mem_mb = df.memory_usage(deep=True).sum() / (1024 * 1024)
    print(f"      Compact engineered frame: {df.shape[0]:,} rows x {df.shape[1]} cols ({mem_mb:.0f} MB RAM)", flush=True)
    return df, audit


def fast_group_mode(df: pd.DataFrame, group_cols: list[str], col: str) -> pd.Series:
    """Vectorized most-frequent non-null value per group."""
    sub = df[group_cols + [col]].dropna(subset=[col])
    if sub.empty:
        return pd.Series(dtype="string")
    counts = sub.groupby(group_cols + [col], observed=True, dropna=True).size().reset_index(name="_n")
    counts = counts.sort_values(group_cols + ["_n"], ascending=[True] * len(group_cols) + [False])
    top = counts.drop_duplicates(subset=group_cols, keep="first")
    return top.set_index(group_cols)[col].astype("string")


def aggregate_archetypes(
    df: pd.DataFrame,
    group_cols: list[str],
    add_county_averaged_stats: bool = False,
    min_county_n: int = 5,
    include_ber_shares: bool = False,
) -> pd.DataFrame:
    """Compute comprehensive caveat-aware energy consumption & building parameter aggregations."""
    g = df.groupby(group_cols, observed=True, dropna=True)

    agg_dict = {
        # Counts
        "n_dwellings": ("BerRating", "size"),
        "n_valid_delivered": ("DelivTotal_kWh_yr", "count"),
        # Primary Energy (As-Published BER & 2026-PEF-Normalized BER)
        "ber_rating_mean_kwh_m2_yr": ("BerRating", "mean"),
        "ber_rating_median_kwh_m2_yr": ("BerRating", "median"),
        "ber_rating_std_kwh_m2_yr": ("BerRating", "std"),
        "ber_norm2026_mean_kwh_m2_yr": ("BerRating_Norm2026", "mean"),
        "ber_norm2026_median_kwh_m2_yr": ("BerRating_Norm2026", "median"),
        "elec_pef_assessment_mean": ("ElecPEF_Hist", "mean"),
        "net_primary_mean_kwh_yr": ("NetPrimary_kWh_yr", "mean"),
        "gross_primary_mean_kwh_m2_yr": ("PrimGross_kWh_m2_yr", "mean"),
        "gross_primary_mean_kwh_yr": ("PrimGross_kWh_yr", "mean"),
        "primary_space_mean_kwh_yr": ("PrimSpace_kWh_yr", "mean"),
        "primary_water_mean_kwh_yr": ("PrimWater_kWh_yr", "mean"),
        "primary_lighting_mean_kwh_yr": ("PrimLighting_kWh_yr", "mean"),
        "primary_pumps_fans_mean_kwh_yr": ("PrimPumpsFans_kWh_yr", "mean"),
        # Delivered (Final) Energy Consumption (PEF-invariant; DEAP regulated loads only)
        "delivered_total_mean_kwh_m2_yr": ("DelivTotal_kWh_m2_yr", "mean"),
        "delivered_total_median_kwh_m2_yr": ("DelivTotal_kWh_m2_yr", "median"),
        "delivered_total_mean_kwh_yr": ("DelivTotal_kWh_yr", "mean"),
        "delivered_total_median_kwh_yr": ("DelivTotal_kWh_yr", "median"),
        "delivered_space_mean_kwh_m2_yr": ("DelivSpace_kWh_m2_yr", "mean"),
        "delivered_space_mean_kwh_yr": ("DelivSpace_kWh_yr", "mean"),
        "delivered_water_mean_kwh_m2_yr": ("DelivWater_kWh_m2_yr", "mean"),
        "delivered_water_mean_kwh_yr": ("DelivWater_kWh_yr", "mean"),
        "delivered_lighting_mean_kwh_m2_yr": ("DelivLighting_kWh_m2_yr", "mean"),
        "delivered_lighting_mean_kwh_yr": ("DelivLighting_kWh_yr", "mean"),
        "delivered_pumps_fans_mean_kwh_m2_yr": ("DelivPumpsFans_kWh_m2_yr", "mean"),
        "delivered_pumps_fans_mean_kwh_yr": ("DelivPumpsFans_kWh_yr", "mean"),
        "onsite_renewable_prod_mean_kwh_yr": ("OnsiteRenProd_kWh_yr", "mean"),
        "net_delivered_mean_kwh_m2_yr": ("NetDeliv_kWh_m2_yr", "mean"),
        "net_delivered_mean_kwh_yr": ("NetDeliv_kWh_yr", "mean"),
        # CO2 Emissions (As-Published & 2026-Grid-Normalized)
        "co2_rating_mean_kg_m2_yr": ("CO2_Clean", "mean"),
        "co2_rating_median_kg_m2_yr": ("CO2_Clean", "median"),
        "co2_norm2026_mean_kg_m2_yr": ("CO2_Norm2026", "mean"),
        "co2_total_mean_kg_yr": ("CO2_Total_kg_yr", "mean"),
        # U-Values (W/m2K) — exposed elements only + non-default U-values
        "u_wall_mean_w_m2k": ("UWall_Clean", "mean"),
        "u_wall_median_w_m2k": ("UWall_Clean", "median"),
        "u_wall_nondefault_mean_w_m2k": ("UWall_NonDefault", "mean"),
        "pct_wall_on_deap_default": ("pct_wall_on_deap_default", "mean"),
        "u_roof_mean_w_m2k": ("URoof_Clean", "mean"),
        "u_roof_median_w_m2k": ("URoof_Clean", "median"),
        "u_roof_nondefault_mean_w_m2k": ("URoof_NonDefault", "mean"),
        "pct_roof_on_deap_default": ("pct_roof_on_deap_default", "mean"),
        "n_exposed_roof": ("URoof_Clean", "count"),
        "u_floor_mean_w_m2k": ("UFloor_Clean", "mean"),
        "u_floor_median_w_m2k": ("UFloor_Clean", "median"),
        "n_exposed_floor": ("UFloor_Clean", "count"),
        "u_window_mean_w_m2k": ("UWindow_Clean", "mean"),
        "u_window_median_w_m2k": ("UWindow_Clean", "median"),
        "u_door_mean_w_m2k": ("UDoor_Clean", "mean"),
        "u_door_median_w_m2k": ("UDoor_Clean", "median"),
        "u_door_nondefault_mean_w_m2k": ("UDoor_NonDefault", "mean"),
        "pct_door_default_3_0": ("pct_door_default_3_0", "mean"),
        "n_exposed_door": ("UDoor_Clean", "count"),
        # Composite Thermal Envelope Parameters
        "u_envelope_weighted_mean_w_m2k": ("UEnvelope_AreaWeighted", "mean"),
        "fabric_heat_loss_mean_w_k": ("FabricHeatLoss_W_K", "mean"),
        "hli_fabric_mean_w_m2k": ("FabricHLI_W_m2K", "mean"),
        "hli_fabric_median_w_m2k": ("FabricHLI_W_m2K", "median"),
        "thermal_bridging_mean_w_m2k": ("ThermalBridgingFactor", "mean"),
        "pct_tb_default_0_15": ("pct_tb_default_0_15", "mean"),
        # Geometry & Areas
        "floor_area_total_mean_m2": ("GroundFloorArea(sq m)", "mean"),
        "floor_area_total_median_m2": ("GroundFloorArea(sq m)", "median"),
        "wall_area_mean_m2": ("WallArea", "mean"),
        "roof_area_mean_m2": ("RoofArea", "mean"),
        "exposed_floor_area_mean_m2": ("FloorArea", "mean"),
        "window_area_mean_m2": ("WindowArea", "mean"),
        "door_area_mean_m2": ("DoorArea", "mean"),
        "total_envelope_area_mean_m2": ("TotalEnvelopeArea", "mean"),
        "window_to_wall_ratio_mean": ("WindowToWallRatio", "mean"),
        "envelope_to_floor_ratio_mean": ("EnvelopeToFloorRatio", "mean"),
        "no_storeys_mean": ("NoStoreys_Clean", "mean"),
        "ground_floor_height_mean_m": ("GroundFloorHeight_Clean", "mean"),
        "first_floor_height_mean_m": ("FirstFloorHeight_Clean", "mean"),
        "living_area_pct_mean": ("LivingAreaPercent", "mean"),
        # Age, Airtightness, Ventilation, Lighting
        "year_construction_mean": ("Year_Clean", "mean"),
        "year_construction_median": ("Year_Clean", "median"),
        "assessment_year_median": ("AssessYear", "median"),
        "permeability_tested_pct": ("pct_permeability_tested", "mean"),
        "air_permeability_ach_mean": ("AirPerm_ACH", "mean"),
        "air_permeability_q50_mean": ("AirPerm_q50", "mean"),
        "no_sides_sheltered_mean": ("NoOfSidesSheltered", "mean"),
        "low_energy_lighting_pct_mean": ("LowEnergyLightingPercent", "mean"),
        "mvhr_share_pct": ("pct_mvhr", "mean"),
        "mvhr_efficiency_mean_pct": ("MVHR_Eff_Clean", "mean"),
        # Heating & Water System Parameters
        "hs_main_efficiency_mean_pct": ("HSMainEff_Clean", "mean"),
        "hs_main_efficiency_median_pct": ("HSMainEff_Clean", "median"),
        "wh_main_efficiency_mean_pct": ("WHMainEff_Clean", "mean"),
        "cylinder_insul_thickness_mean_mm": ("CylinderInsul_mm", "mean"),
        "heat_pump_share_pct": ("pct_heat_pump", "mean"),
        "mains_gas_share_pct": ("pct_mains_gas", "mean"),
        "heating_oil_share_pct": ("pct_heating_oil", "mean"),
        "direct_electric_share_pct": ("pct_direct_electric", "mean"),
        "solid_fuel_share_pct": ("pct_solid_fuel", "mean"),
        "solar_hot_water_share_pct": ("pct_solar_hw", "mean"),
        "onsite_ren_gen_share_pct": ("pct_onsite_pv_or_ren", "mean"),
        # Caveat & Certificate Composition Flags
        "existing_rating_pct": ("pct_existing_rating", "mean"),
        "final_newbuild_pct": ("pct_final_newbuild", "mean"),
        "provisional_rating_pct": ("pct_provisional", "mean"),
        "expired_over_10yr_pct": ("pct_expired_over_10yr", "mean"),
        "multi_dwelling_mprn_pct": ("pct_multi_dwelling_mprn", "mean"),
        "post_may2026_scale_pct": ("pct_post_may2026_scale", "mean"),
    }

    if include_ber_shares:
        agg_dict["ber_grade_A_pct"] = ("pct_ber_A", "mean")
        agg_dict["ber_grade_B_pct"] = ("pct_ber_B", "mean")
        agg_dict["ber_grade_C_pct"] = ("pct_ber_C", "mean")
        agg_dict["ber_grade_DEFG_pct"] = ("pct_ber_DEFG", "mean")
        agg_dict["ber2026_A0_A_pct"] = ("pct_ber2026_A0_A", "mean")

    res = g.agg(**agg_dict)

    # Equal-weighted cross-county averages & cross-county dispersion (across 26 Irish counties)
    if add_county_averaged_stats and "County" not in group_cols and "CountyName" not in group_cols:
        cg = df.groupby(group_cols + ["County"], observed=True).agg(
            _cn=("BerRating", "size"),
            _ber=("BerRating", "mean"),
            _ber26=("BerRating_Norm2026", "mean"),
            _deliv=("DelivTotal_kWh_m2_yr", "mean"),
            _deliv_yr=("DelivTotal_kWh_yr", "mean"),
            _uwall=("UWall_Clean", "mean"),
            _uroof=("URoof_Clean", "mean"),
            _ufloor=("UFloor_Clean", "mean"),
            _uwin=("UWindow_Clean", "mean"),
            _hli=("FabricHLI_W_m2K", "mean"),
            _tfa=("GroundFloorArea(sq m)", "mean"),
        )
        cg_filt = cg[cg["_cn"] >= min_county_n]
        cg_counts = cg.groupby(level=list(range(len(group_cols))), observed=True).size()
        cg_filt_counts = cg_filt.groupby(level=list(range(len(group_cols))), observed=True).size()
        missing_groups = cg_counts.index.difference(cg_filt_counts.index)
        if len(missing_groups) > 0:
            cg_use = pd.concat([cg_filt, cg.loc[cg.index.droplevel(-1).isin(missing_groups)]])
        else:
            cg_use = cg_filt

        county_stats = cg_use.groupby(level=list(range(len(group_cols))), observed=True).agg(
            counties_represented=("_cn", "size"),
            ber_county_avg_mean_kwh_m2_yr=("_ber", "mean"),
            ber_county_avg_std_kwh_m2_yr=("_ber", "std"),
            ber_norm2026_county_avg_mean_kwh_m2_yr=("_ber26", "mean"),
            delivered_county_avg_mean_kwh_m2_yr=("_deliv", "mean"),
            delivered_county_avg_std_kwh_m2_yr=("_deliv", "std"),
            delivered_county_avg_mean_kwh_yr=("_deliv_yr", "mean"),
            u_wall_county_avg_mean_w_m2k=("_uwall", "mean"),
            u_roof_county_avg_mean_w_m2k=("_uroof", "mean"),
            u_floor_county_avg_mean_w_m2k=("_ufloor", "mean"),
            u_window_county_avg_mean_w_m2k=("_uwin", "mean"),
            hli_county_avg_mean_w_m2k=("_hli", "mean"),
            floor_area_county_avg_mean_m2=("_tfa", "mean"),
        )
        res = res.join(county_stats, how="left")

    # Dominant categorical attributes (fast vectorized mode)
    mode_map = [
        ("MainSpaceHeatingFuel", "dominant_space_heating_fuel"),
        ("MainWaterHeatingFuel", "dominant_water_heating_fuel"),
        ("FirstWallType_Description", "dominant_wall_type"),
        ("PredominantRoofType", "dominant_roof_type"),
        ("StructureType", "dominant_structure_type"),
        ("VentilationMethod", "dominant_ventilation_method"),
        ("ThermalMassCategory", "dominant_thermal_mass"),
    ]
    for src_col, dst_col in mode_map:
        res[dst_col] = fast_group_mode(df, group_cols, src_col)

    res = res.reset_index()

    # Deterministic, human-friendly sorting
    sort_keys = []
    temp_cols = []
    for c in group_cols:
        if c == "BuildingCategory":
            k = f"__sort_{c}"
            res[k] = pd.Categorical(res[c], categories=BUILDING_CATEGORY_ORDER, ordered=True)
            sort_keys.append(k)
            temp_cols.append(k)
        elif c == "BER_Band":
            k = f"__sort_{c}"
            res[k] = pd.Categorical(res[c], categories=BER_BAND_ORDER, ordered=True)
            sort_keys.append(k)
            temp_cols.append(k)
        elif c == "BER_Grade":
            k = f"__sort_{c}"
            res[k] = pd.Categorical(res[c], categories=BER_GRADE_ORDER, ordered=True)
            sort_keys.append(k)
            temp_cols.append(k)
        elif c in ("BER_Grade_2026", "BER_Grade_2026_Norm"):
            k = f"__sort_{c}"
            res[k] = pd.Categorical(res[c], categories=BER_2026_ORDER, ordered=True)
            sort_keys.append(k)
            temp_cols.append(k)
        elif c == "ConstructionEra":
            k = f"__sort_{c}"
            res[k] = pd.Categorical(res[c], categories=ERA_ORDER, ordered=True)
            sort_keys.append(k)
            temp_cols.append(k)
        else:
            sort_keys.append(c)
    res = res.sort_values(sort_keys).drop(columns=temp_cols).reset_index(drop=True)

    # Clean float rounding
    for c in res.columns:
        if pd.api.types.is_float_dtype(res[c]):
            if any(k in c for k in ("u_", "hli_", "thermal_bridging", "ratio", "air_permeability_ach", "pef")):
                res[c] = res[c].round(4)
            else:
                res[c] = res[c].round(2)

    return res


def build_sensitivity_table(df_all: pd.DataFrame) -> pd.DataFrame:
    """Quantify the exact effect of each major SEAI BER database caveat using zero-copy boolean masks."""
    m_fe = (df_all["TypeofRating"] != "Provisional").to_numpy()
    m_exp = df_all["is_expired_10yr"].fillna(False).to_numpy()
    m_md = (df_all["MultiDwellingMPRN"] == "YES").to_numpy()
    m_dup = df_all["is_dup_fe_extra"].fillna(False).to_numpy()
    cats = df_all["BuildingCategory"].to_numpy()

    regimes = [
        ("1_CSO_Default_Final_Existing", "CSO-aligned default: Final + Existing only (excludes unbuilt Provisional)", m_fe),
        ("2_Valid_10yr_Only_2016_2026", "Currently valid certificates only (Final + Existing, <=10 yrs old)", m_fe & (~m_exp)),
        ("3_Expired_Over_10yr_Pre2016", "Expired certificates only (Final + Existing, >10 yrs old)", m_fe & m_exp),
        ("4_All_Incl_Provisional", "All records including unbuilt design-stage Provisional BERs", np.ones(len(df_all), dtype=bool)),
        ("5_Excl_MultiDwellingMPRN", "Final + Existing excluding MultiDwellingMPRN == YES (shared meter)", m_fe & (~m_md)),
        ("6_Excl_Exact_Duplicates", "Final + Existing after dropping identical multi-unit rows (NOT recommended)", m_fe & (~m_dup)),
    ]

    # Pull numpy arrays once (float64 accumulators for exact means without copying df_all)
    arrs = {
        "ber": df_all["BerRating"].to_numpy(dtype=np.float64),
        "ber26": df_all["BerRating_Norm2026"].to_numpy(dtype=np.float64),
        "deliv_m2": df_all["DelivTotal_kWh_m2_yr"].to_numpy(dtype=np.float64),
        "deliv_yr": df_all["DelivTotal_kWh_yr"].to_numpy(dtype=np.float64),
        "co2": df_all["CO2_Clean"].to_numpy(dtype=np.float64),
        "co2_26": df_all["CO2_Norm2026"].to_numpy(dtype=np.float64),
        "uw": df_all["UWall_Clean"].to_numpy(dtype=np.float64),
        "uw_nd": df_all["UWall_NonDefault"].to_numpy(dtype=np.float64),
        "ur": df_all["URoof_Clean"].to_numpy(dtype=np.float64),
        "ur_nd": df_all["URoof_NonDefault"].to_numpy(dtype=np.float64),
        "ud": df_all["UDoor_Clean"].to_numpy(dtype=np.float64),
        "ud_nd": df_all["UDoor_NonDefault"].to_numpy(dtype=np.float64),
        "hli": df_all["FabricHLI_W_m2K"].to_numpy(dtype=np.float64),
        "tfa": df_all["GroundFloorArea(sq m)"].to_numpy(dtype=np.float64),
        "a0a": df_all["pct_ber2026_A0_A"].to_numpy(dtype=np.float64),
        "hp": df_all["pct_heat_pump"].to_numpy(dtype=np.float64),
    }

    rows = []
    for rname, rdesc, rmask in regimes:
        for scope in ["All Dwellings", "Detached", "Attached", "Apartment"]:
            m = rmask if scope == "All Dwellings" else (rmask & (cats == scope))
            rows.append({
                "Regime": rname,
                "BuildingCategory": scope,
                "n_dwellings": int(m.sum()),
                "ber_as_published_mean": round(float(np.nanmean(arrs["ber"][m])), 2),
                "ber_norm2026_mean": round(float(np.nanmean(arrs["ber26"][m])), 2),
                "delivered_mean_kwh_m2_yr": round(float(np.nanmean(arrs["deliv_m2"][m])), 2),
                "delivered_mean_kwh_yr": round(float(np.nanmean(arrs["deliv_yr"][m])), 1),
                "co2_as_published_mean": round(float(np.nanmean(arrs["co2"][m])), 2),
                "co2_norm2026_mean": round(float(np.nanmean(arrs["co2_26"][m])), 2),
                "u_wall_all_mean": round(float(np.nanmean(arrs["uw"][m])), 4),
                "u_wall_nondefault_mean": round(float(np.nanmean(arrs["uw_nd"][m])), 4),
                "u_roof_all_mean": round(float(np.nanmean(arrs["ur"][m])), 4),
                "u_roof_nondefault_mean": round(float(np.nanmean(arrs["ur_nd"][m])), 4),
                "u_door_all_mean": round(float(np.nanmean(arrs["ud"][m])), 4),
                "u_door_nondefault_mean": round(float(np.nanmean(arrs["ud_nd"][m])), 4),
                "hli_fabric_mean": round(float(np.nanmean(arrs["hli"][m])), 4),
                "floor_area_mean_m2": round(float(np.nanmean(arrs["tfa"][m])), 2),
                "ber2026_A0_A_pct": round(float(np.nanmean(arrs["a0a"][m])), 2),
                "heat_pump_share_pct": round(float(np.nanmean(arrs["hp"][m])), 2),
                "notes": rdesc,
            })
    return pd.DataFrame(rows)


def build_cso_census_and_epg_table(df_fe: pd.DataFrame) -> pd.DataFrame:
    """
    Compare unweighted BER database shares directly against CSO Q3 2026 Table 9
    (2022 Census-weighted Irish housing stock) to quantify BER selection bias,
    plus Coyne & Denny (2021) empirical Energy Performance Gap calibration notes.
    """
    # Map dwelling types to CSO Table 9 categories
    cso_type = pd.Series("Other", index=df_fe.index, dtype="object")
    cso_type = np.where(df_fe["DwellingTypeDescr"] == "Detached house", "Detached house", cso_type)
    cso_type = np.where(df_fe["DwellingTypeDescr"] == "Semi-detached house", "Semi-detached house", cso_type)
    cso_type = np.where(df_fe["DwellingTypeDescr"].isin(["Mid-terrace house", "End of terrace house"]), "Terraced house", cso_type)
    cso_type = np.where(df_fe["BuildingCategory"] == "Apartment", "Apartment", cso_type)

    # CSO Q3 2026 Background Notes Table 9 (2022 Census-weighted % of non-vacant households)
    cso_table9 = {
        "Detached house":      {"census_n": 704778, "A0": 0, "A": 12, "B": 21, "C": 28, "D": 17, "E": 8,  "F": 4, "G": 9},
        "Semi-detached house": {"census_n": 433175, "A0": 1, "A": 15, "B": 16, "C": 34, "D": 18, "E": 8,  "F": 4, "G": 3},
        "Terraced house":      {"census_n": 335160, "A0": 1, "A": 15, "B": 14, "C": 30, "D": 19, "E": 11, "F": 5, "G": 6},
        "Apartment":           {"census_n": 182464, "A0": 1, "A": 21, "B": 16, "C": 28, "D": 17, "E": 8,  "F": 3, "G": 6},
        "Total":               {"census_n": 1655578, "A0": 1, "A": 15, "B": 18, "C": 30, "D": 18, "E": 9,  "F": 4, "G": 6},
    }

    rows = []
    # CSO assigns old sub-grades directly to parent letter (A1-A3->A, B1-B3->B, etc.) plus A0
    raw_cso_grade = np.where(df_fe["EnergyRating"] == "A0", "A0", df_fe["BER_Grade"])
    tmp = pd.DataFrame({"cso_type": cso_type, "grade": raw_cso_grade})

    for dtype, cvals in cso_table9.items():
        sub = tmp if dtype == "Total" else tmp[tmp["cso_type"] == dtype]
        vc = sub["grade"].value_counts(normalize=True) * 100.0
        raw_a0a = round(float(vc.get("A0", 0) + vc.get("A", 0)), 1)
        cso_a0a = float(cvals["A0"] + cvals["A"])
        rows.append({
            "CSO_DwellingType": dtype,
            "ber_db_unique_n": int(len(sub)),
            "cso_census2022_weighted_n": cvals["census_n"],
            "raw_ber_A0_A_pct": raw_a0a,
            "census_weighted_A0_A_pct": cso_a0a,
            "selection_bias_A0_A_pp": round(raw_a0a - cso_a0a, 1),
            "raw_ber_B_pct": round(float(vc.get("B", 0)), 1),
            "census_weighted_B_pct": float(cvals["B"]),
            "raw_ber_C_pct": round(float(vc.get("C", 0)), 1),
            "census_weighted_C_pct": float(cvals["C"]),
            "raw_ber_D_pct": round(float(vc.get("D", 0)), 1),
            "census_weighted_D_pct": float(cvals["D"]),
            "raw_ber_E_pct": round(float(vc.get("E", 0)), 1),
            "census_weighted_E_pct": float(cvals["E"]),
            "raw_ber_F_pct": round(float(vc.get("F", 0)), 1),
            "census_weighted_F_pct": float(cvals["F"]),
            "raw_ber_G_pct": round(float(vc.get("G", 0)), 1),
            "census_weighted_G_pct": float(cvals["G"]),
            "source_note": "Raw Final+Existing BER vs CSO Q3 2026 Table 9 (2022 Census-weighted occupied stock); Coyne & Denny (2021) metered gap: -17% avg (-15% to -56% in E-G, +39% to +54% in A-B)",
        })
    return pd.DataFrame(rows)


def build_data_dictionary() -> pd.DataFrame:
    """Create a complete column data dictionary with units, formulas, and caveat notes."""
    rows = [
        ("BuildingCategory", "category", "-", "Grouped building type: Detached, Attached, Apartment (incl. Maisonette), House (Unspecified), Basement Dwelling"),
        ("DwellingTypeDescr", "category", "-", "Exact SEAI dwelling type description (11 types)"),
        ("BER_Band", "category", "-", "Pre-24 May 2026 15-band SEAI BER scale (A1-G) from as-published BerRating (CSO Table A)"),
        ("BER_Grade", "category", "-", "Parent 7-letter BER grade (A-G) from pre-2026 15-band thresholds (CSO interim compatibility scale)"),
        ("BER_Grade_2026", "category", "-", "Post-24 May 2026 official 8-band EU EPBD recast scale (A0=ZEB<=42 & CO2<=5 & zero fossil, A<=75, B<=150, C<=225, D<=275, E<=325, F<=375, G>375)"),
        ("BER_Grade_2026_Norm", "category", "-", "Post-24 May 2026 8-band scale assigned using DEAP 4.3.1 (2026) electricity PEF/CO2-normalized primary energy & CO2"),
        ("County", "category", "-", "Standardized 26 Irish counties (Dublin 1-24/6W/Co. Dublin merged; Cork/Galway/Limerick/Waterford City+County merged). Note: DEAP uses ONE national climate (Dublin Airport), so county differences reflect building stock, not local weather"),
        ("CountyName", "category", "-", "Original SEAI geographic region (55 regions incl. Dublin postal districts and cities)"),
        ("ConstructionEra", "category", "-", "Construction age band aligned with Irish Building Regulations / Part L milestones"),
        ("HeatingSystemGroup", "category", "-", "Main space heating system separating Electricity - Heat Pump (eff >= 150%) from Electricity - Direct/Storage"),
        ("n_dwellings", "integer", "count", "Dwellings in group (default excludes unbuilt Provisional BERs & extreme corrupt BER outliers >2500 or <-500)"),
        ("n_valid_delivered", "integer", "count", "Dwellings with complete delivered energy accounting (excludes ~2.8% unreported communal-heating / missing component rows)"),
        ("counties_represented", "integer", "count", "Number of Irish counties (out of 26) contributing to cross-county equal-weighted stats"),
        ("ber_rating_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean as-published SEAI BER Rating (DEAP theoretical regulated primary energy; excludes cooking/appliances; reflects assessment-year electricity PEF)"),
        ("ber_rating_median_kwh_m2_yr", "float", "kWh/m2/yr", "Median as-published BER Rating"),
        ("ber_rating_std_kwh_m2_yr", "float", "kWh/m2/yr", "Standard deviation of as-published BER Rating"),
        ("ber_norm2026_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean 2026-grid-normalized BER Rating: all electrical end-uses & PV re-evaluated at DEAP 4.3.1 electricity PEF = 1.50 (removes 2008-2025 PEF drift 2.70->1.50)"),
        ("ber_norm2026_median_kwh_m2_yr", "float", "kWh/m2/yr", "Median 2026-grid-normalized BER Rating"),
        ("elec_pef_assessment_mean", "float", "kWh_p/kWh_d", "Mean historical DEAP electricity primary energy factor active at time of assessment (PrimaryEnergyLighting / DeliveredLightingEnergy)"),
        ("net_primary_mean_kwh_yr", "float", "kWh/yr", "Mean as-published annual net primary energy per dwelling (BerRating * Total Floor Area)"),
        ("gross_primary_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean gross primary energy intensity (sum of 6 primary end-uses / TFA, before on-site PV export credit)"),
        ("gross_primary_mean_kwh_yr", "float", "kWh/yr", "Mean gross annual primary energy per dwelling"),
        ("primary_space_mean_kwh_yr", "float", "kWh/yr", "Mean annual primary energy for space heating (Main + Secondary)"),
        ("primary_water_mean_kwh_yr", "float", "kWh/yr", "Mean annual primary energy for water heating (Main + Supplementary)"),
        ("primary_lighting_mean_kwh_yr", "float", "kWh/yr", "Mean annual primary energy for lighting"),
        ("primary_pumps_fans_mean_kwh_yr", "float", "kWh/yr", "Mean annual primary energy for pumps & fans"),
        ("delivered_total_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean total delivered (final) regulated energy per m2 reconstructed from 6 delivered components (PEF-invariant; excludes cooking/appliances; note Coyne & Denny 2021 prebound/rebound gap)"),
        ("delivered_total_median_kwh_m2_yr", "float", "kWh/m2/yr", "Median total delivered regulated energy intensity"),
        ("delivered_total_mean_kwh_yr", "float", "kWh/yr", "Mean annual delivered regulated energy per dwelling (Space + Water + Lighting + Pumps/Fans)"),
        ("delivered_total_median_kwh_yr", "float", "kWh/yr", "Median annual delivered regulated energy per dwelling"),
        ("delivered_space_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean delivered space heating energy per m2 (Main + Secondary)"),
        ("delivered_space_mean_kwh_yr", "float", "kWh/yr", "Mean annual delivered space heating energy per dwelling"),
        ("delivered_water_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean delivered domestic hot water energy per m2 (Main + Supplementary)"),
        ("delivered_water_mean_kwh_yr", "float", "kWh/yr", "Mean annual delivered water heating energy per dwelling"),
        ("delivered_lighting_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean delivered lighting energy per m2"),
        ("delivered_lighting_mean_kwh_yr", "float", "kWh/yr", "Mean annual delivered lighting energy per dwelling"),
        ("delivered_pumps_fans_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean delivered pumps & fans energy per m2"),
        ("delivered_pumps_fans_mean_kwh_yr", "float", "kWh/yr", "Mean annual delivered pumps & fans energy per dwelling"),
        ("onsite_renewable_prod_mean_kwh_yr", "float", "kWh/yr", "Mean annual on-site delivered renewable generation (e.g., Solar PV)"),
        ("net_delivered_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Mean net delivered energy per m2 after subtracting on-site renewable production"),
        ("net_delivered_mean_kwh_yr", "float", "kWh/yr", "Mean net annual delivered energy per dwelling after subtracting on-site renewable production"),
        ("co2_rating_mean_kg_m2_yr", "float", "kgCO2/m2/yr", "Mean as-published CO2 intensity (reflects historical electricity emission factors 0.643->0.1685 kg/kWh)"),
        ("co2_rating_median_kg_m2_yr", "float", "kgCO2/m2/yr", "Median as-published CO2 intensity"),
        ("co2_norm2026_mean_kg_m2_yr", "float", "kgCO2/m2/yr", "Mean 2026-grid-normalized CO2 intensity (electrical end-uses re-evaluated at DEAP 4.3.1 factor 0.1685 kgCO2/kWh)"),
        ("co2_total_mean_kg_yr", "float", "kgCO2/yr", "Mean as-published annual CO2 emissions per dwelling"),
        ("u_wall_mean_w_m2k", "float", "W/m2K", "Mean external wall U-value across exposed walls (WallArea > 0 & 0 < U <= 6.0)"),
        ("u_wall_median_w_m2k", "float", "W/m2K", "Median exposed external wall U-value"),
        ("u_wall_nondefault_mean_w_m2k", "float", "W/m2K", "Mean wall U-value excluding exact DEAP Table S3/2.21 base age-band defaults {2.20,2.10,1.73,1.10,0.60,0.55,0.37,0.27,0.21} (addresses Ahern & Norton pessimistic default caveat)"),
        ("pct_wall_on_deap_default", "float", "%", "Share of exposed wall records matching exact DEAP base age-band default U-values"),
        ("u_roof_mean_w_m2k", "float", "W/m2K", "Mean roof U-value across exposed roofs (RoofArea > 0 & 0 < U <= 6.0; excludes non-top-floor apartments)"),
        ("u_roof_median_w_m2k", "float", "W/m2K", "Median exposed roof U-value"),
        ("u_roof_nondefault_mean_w_m2k", "float", "W/m2K", "Mean exposed roof U-value excluding exact DEAP base age-band defaults {2.30,0.40,0.35,0.25,0.22,0.20,0.16}"),
        ("pct_roof_on_deap_default", "float", "%", "Share of exposed roof records matching exact DEAP base age-band default U-values"),
        ("n_exposed_roof", "integer", "count", "Dwellings in group with an exposed roof (RoofArea > 0)"),
        ("u_floor_mean_w_m2k", "float", "W/m2K", "Mean exposed floor U-value (FloorArea > 0 & 0 < U <= 6.0; excludes mid/top-floor apartments)"),
        ("u_floor_median_w_m2k", "float", "W/m2K", "Median exposed floor U-value"),
        ("n_exposed_floor", "integer", "count", "Dwellings in group with an exposed ground/lower floor"),
        ("u_window_mean_w_m2k", "float", "W/m2K", "Mean window U-value (WindowArea > 0 & 0 < U <= 6.5)"),
        ("u_window_median_w_m2k", "float", "W/m2K", "Median window U-value"),
        ("u_door_mean_w_m2k", "float", "W/m2K", "Mean exposed door U-value (DoorArea > 0 & 0 < U <= 6.5)"),
        ("u_door_median_w_m2k", "float", "W/m2K", "Median exposed door U-value"),
        ("u_door_nondefault_mean_w_m2k", "float", "W/m2K", "Mean exposed door U-value excluding the DEAP default 3.00 W/m2K (48% of all doors)"),
        ("pct_door_default_3_0", "float", "%", "Share of exposed doors assigned exact DEAP default UvalueDoor == 3.00 W/m2K"),
        ("n_exposed_door", "integer", "count", "Dwellings in group with an exposed external door"),
        ("u_envelope_weighted_mean_w_m2k", "float", "W/m2K", "Area-weighted mean plane U-value of entire external heat-loss envelope"),
        ("fabric_heat_loss_mean_w_k", "float", "W/K", "Mean total fabric heat-loss coefficient H_fabric = sum(U_i*A_i) + y*sum(A_i)"),
        ("hli_fabric_mean_w_m2k", "float", "W/m2K", "Mean Fabric Heat Loss Indicator (H_fabric / TFA; SEAI heat-pump readiness benchmark <= 2.0 W/m2K)"),
        ("hli_fabric_median_w_m2k", "float", "W/m2K", "Median Fabric Heat Loss Indicator"),
        ("thermal_bridging_mean_w_m2k", "float", "W/m2K", "Mean linear thermal bridging y-value (ThermalBridgingFactor)"),
        ("pct_tb_default_0_15", "float", "%", "Share of dwellings using conservative DEAP default ThermalBridgingFactor == 0.15 (~90% overall)"),
        ("floor_area_total_mean_m2", "float", "m2", "Mean Total Treated Floor Area (SEAI column 'GroundFloorArea(sq m)' = sum of all storeys)"),
        ("floor_area_total_median_m2", "float", "m2", "Median Total Treated Floor Area"),
        ("wall_area_mean_m2", "float", "m2", "Mean external wall area"),
        ("roof_area_mean_m2", "float", "m2", "Mean exposed roof area (incl. 0 m2 for non-top-floor apartments)"),
        ("exposed_floor_area_mean_m2", "float", "m2", "Mean exposed ground/lower floor heat-loss area (SEAI 'FloorArea')"),
        ("window_area_mean_m2", "float", "m2", "Mean glazed window area"),
        ("door_area_mean_m2", "float", "m2", "Mean external door area"),
        ("total_envelope_area_mean_m2", "float", "m2", "Mean total external heat-loss envelope area"),
        ("window_to_wall_ratio_mean", "float", "ratio (0-1)", "Mean Window-to-Facade Ratio = WindowArea / (WallArea + WindowArea + DoorArea)"),
        ("envelope_to_floor_ratio_mean", "float", "ratio", "Mean Envelope-to-TFA compactness ratio"),
        ("no_storeys_mean", "float", "count", "Mean number of storeys"),
        ("ground_floor_height_mean_m", "float", "m", "Mean ground floor ceiling height (valid 1.5-6.0 m)"),
        ("first_floor_height_mean_m", "float", "m", "Mean first floor ceiling height where present (valid 1.5-6.0 m)"),
        ("living_area_pct_mean", "float", "%", "Mean living area as % of Total Floor Area"),
        ("year_construction_mean", "float", "year", "Mean year of construction (valid 1700-2026)"),
        ("year_construction_median", "float", "year", "Median year of construction"),
        ("assessment_year_median", "float", "year", "Median year the BER assessment was performed"),
        ("permeability_tested_pct", "float", "%", "Share of dwellings with a blower-door permeability test"),
        ("air_permeability_ach_mean", "float", "ACH (q50/20)", "Mean DEAP PermeabilityTestResult among tested dwellings"),
        ("air_permeability_q50_mean", "float", "m3/(h.m2)@50Pa", "Mean airtightness q50 = 20 * PermeabilityTestResult among tested dwellings"),
        ("no_sides_sheltered_mean", "float", "count (0-4)", "Mean number of sheltered sides"),
        ("low_energy_lighting_pct_mean", "float", "%", "Mean share of low-energy lighting"),
        ("mvhr_share_pct", "float", "%", "Share of dwellings with balanced mechanical ventilation with heat recovery (MVHR)"),
        ("mvhr_efficiency_mean_pct", "float", "%", "Mean MVHR heat exchanger efficiency among dwellings with MVHR"),
        ("hs_main_efficiency_mean_pct", "float", "%", "Mean main space heating efficiency (10-700%)"),
        ("hs_main_efficiency_median_pct", "float", "%", "Median main space heating efficiency"),
        ("wh_main_efficiency_mean_pct", "float", "%", "Mean main water heating efficiency"),
        ("cylinder_insul_thickness_mean_mm", "float", "mm", "Mean DHW hot water cylinder insulation thickness (NOT wall/roof insulation)"),
        ("heat_pump_share_pct", "float", "%", "Share of dwellings with electric heat pump main space heating (eff >= 150%)"),
        ("mains_gas_share_pct", "float", "%", "Share of dwellings with Mains Gas main space heating"),
        ("heating_oil_share_pct", "float", "%", "Share of dwellings with Heating Oil main space heating"),
        ("direct_electric_share_pct", "float", "%", "Share of dwellings with Direct/Storage Electric space heating"),
        ("solid_fuel_share_pct", "float", "%", "Share of dwellings with Solid Fuel space heating"),
        ("solar_hot_water_share_pct", "float", "%", "Share of dwellings with Solar Hot Water Heating"),
        ("onsite_ren_gen_share_pct", "float", "%", "Share of dwellings with on-site renewable electricity/energy production (e.g., Solar PV)"),
        ("existing_rating_pct", "float", "%", "Share of Existing dwelling BERs"),
        ("final_newbuild_pct", "float", "%", "Share of Final (completed new-build) BERs"),
        ("provisional_rating_pct", "float", "%", "Share of design-stage Provisional BERs (0% under CSO default)"),
        ("expired_over_10yr_pct", "float", "%", "Share of certificates >10 years old (assessed before 2016-06-25; officially expired under SEAI 10-yr rule)"),
        ("multi_dwelling_mprn_pct", "float", "%", "Share of records sharing an electricity MPRN with another dwelling (MultiDwellingMPRN == YES)"),
        ("post_may2026_scale_pct", "float", "%", "Share of certificates issued under the post-24 May 2026 8-band EPBD scale"),
        ("ber_county_avg_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Equal-weighted mean of the 26 county-level mean as-published BER ratings"),
        ("ber_county_avg_std_kwh_m2_yr", "float", "kWh/m2/yr", "Cross-county standard deviation of county-level mean BER ratings"),
        ("ber_norm2026_county_avg_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Equal-weighted mean of the 26 county-level mean 2026-normalized BER ratings"),
        ("delivered_county_avg_mean_kwh_m2_yr", "float", "kWh/m2/yr", "Equal-weighted mean of the 26 county-level mean delivered energy intensities"),
        ("delivered_county_avg_std_kwh_m2_yr", "float", "kWh/m2/yr", "Cross-county standard deviation of county-level mean delivered energy intensities"),
        ("delivered_county_avg_mean_kwh_yr", "float", "kWh/yr", "Equal-weighted mean of the 26 county-level mean annual delivered energy per dwelling"),
        ("u_wall_county_avg_mean_w_m2k", "float", "W/m2K", "Equal-weighted mean of the 26 county-level mean wall U-values"),
        ("u_roof_county_avg_mean_w_m2k", "float", "W/m2K", "Equal-weighted mean of the 26 county-level mean roof U-values"),
        ("u_floor_county_avg_mean_w_m2k", "float", "W/m2K", "Equal-weighted mean of the 26 county-level mean floor U-values"),
        ("u_window_county_avg_mean_w_m2k", "float", "W/m2K", "Equal-weighted mean of the 26 county-level mean window U-values"),
        ("hli_county_avg_mean_w_m2k", "float", "W/m2K", "Equal-weighted mean of the 26 county-level mean Fabric HLI values"),
        ("floor_area_county_avg_mean_m2", "float", "m2", "Equal-weighted mean of the 26 county-level mean Total Floor Areas"),
        ("dominant_space_heating_fuel", "string", "-", "Most common main space heating fuel"),
        ("dominant_water_heating_fuel", "string", "-", "Most common main water heating fuel"),
        ("dominant_wall_type", "string", "-", "Most common primary external wall construction"),
        ("dominant_roof_type", "string", "-", "Most common predominant roof type"),
        ("dominant_structure_type", "string", "-", "Most common structure type"),
        ("dominant_ventilation_method", "string", "-", "Most common ventilation method"),
        ("dominant_thermal_mass", "string", "-", "Most common thermal mass category"),
    ]
    return pd.DataFrame(rows, columns=["column_name", "data_type", "unit", "description"])


def write_excel_workbook(tables: list[tuple[str, pd.DataFrame]], xlsx_path: Path) -> None:
    """Export all extracted tables into a single formatted multi-sheet Excel workbook."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    sheet_names = {
        "01_by_building_category_and_ber_band.csv": "01_Cat_x_BER_15Band",
        "02_by_dwelling_type_and_ber_band.csv": "02_Dwelling_x_BER_15",
        "03_by_building_category_and_ber_grade.csv": "03_Cat_x_BER_Grade",
        "03b_by_building_category_and_ber_2026_scale.csv": "03b_Cat_x_BER_2026",
        "03c_by_building_category_and_ber_2026_pef_norm.csv": "03c_Cat_x_2026_Norm",
        "04_by_county_building_category_and_ber_band.csv": "04_County_Cat_BER",
        "05_by_county_dwelling_type_and_ber_band.csv": "05_County_Type_BER",
        "06_by_seai_region_building_category_and_ber_grade.csv": "06_SEAIRegion_Cat_BER",
        "07_by_building_category_construction_era_and_ber_grade.csv": "07_Cat_Era_BER",
        "08_by_building_category_heating_system_and_ber_grade.csv": "08_Cat_Heating_BER",
        "09a_by_county_summary.csv": "09a_County_Summary",
        "09b_by_seai_region_summary.csv": "09b_SEAIRegion_Summary",
        "10a_building_parameters_by_category.csv": "10a_Params_By_Category",
        "10b_building_parameters_by_dwelling_type.csv": "10b_Params_By_Type",
        "11_caveat_sensitivity_comparison.csv": "11_Caveat_Sensitivity",
        "12_cso_census_weighting_comparison.csv": "12_CSO_Census_Bias",
        "data_dictionary.csv": "Data_Dictionary",
    }
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        for fname, table in tables:
            sname = sheet_names.get(fname, Path(fname).stem[:31])
            table.to_excel(writer, sheet_name=sname, index=False)
            ws = writer.sheets[sname]
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
            for col_idx, col_name in enumerate(table.columns, 1):
                cell = ws.cell(row=1, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                sample_max = max([len(str(col_name))] + [len(str(v)) for v in table[col_name].head(50).tolist()])
                ws.column_dimensions[get_column_letter(col_idx)].width = min(max(sample_max + 3, 12), 42)
            ws.row_dimensions[1].height = 28


def main() -> None:
    parser = argparse.ArgumentParser(description="Caveat-aware SEAI BER energy & building parameter extractor.")
    parser.add_argument("--input", type=Path, default=Path("BERPublicsearch.txt"), help="Path to BERPublicsearch.txt")
    parser.add_argument("--output-dir", type=Path, default=Path("extracted_data"), help="Directory for CSV/Excel outputs")
    parser.add_argument("--include-provisional", action="store_true", help="Include design-stage unbuilt Provisional BERs (excluded by default to match CSO methodology)")
    parser.add_argument("--valid-only", action="store_true", help="Restrict to currently valid BER certificates (<= 10 years old)")
    parser.add_argument("--min-group-size", type=int, default=1, help="Minimum dwellings per row in county-stratified tables")
    parser.add_argument("--excel", action="store_true", help="Also write combined formatted multi-sheet Excel workbook (requires openpyxl)")
    args = parser.parse_args()

    t_start = time.time()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    df_all, audit = load_and_prepare_full(args.input)

    # Build Caveat Sensitivity Table & CSO Census Comparison before applying optional filters
    print("[2/5] Computing caveat sensitivity & CSO Census selection-bias benchmarks ...", flush=True)
    t11 = build_sensitivity_table(df_all)
    m_fe_ref = df_all["TypeofRating"] != "Provisional"
    t12 = build_cso_census_and_epg_table(df_all.loc[m_fe_ref, ["DwellingTypeDescr", "BuildingCategory", "EnergyRating", "BER_Grade"]])

    # Apply primary filter regime (CSO default: Final + Existing only) and free df_all immediately
    provisional_removed = 0 if args.include_provisional else int((~m_fe_ref).sum())
    df = df_all if args.include_provisional else df_all.loc[m_fe_ref].copy()
    if not args.include_provisional:
        del df_all
        gc.collect()

    expired_removed = 0
    if args.valid_only:
        m_valid = ~df["is_expired_10yr"].fillna(True)
        expired_removed = int((~m_valid).sum())
        df = df.loc[m_valid].copy()
        gc.collect()

    df.drop(columns=[c for c in ["TypeofRating", "MultiDwellingMPRN", "EnergyRating", "is_expired_10yr", "is_dup_fe_extra"] if c in df.columns], inplace=True)
    gc.collect()

    print(
        f"      Active sample: {len(df):,} dwellings "
        f"(provisional excluded={provisional_removed:,}, expired excluded={expired_removed:,}, "
        f"valid delivered={df['DelivTotal_kWh_yr'].notna().mean()*100:.2f}%)",
        flush=True,
    )

    print("[3/5] Computing aggregated archetype & geographic tables ...", flush=True)
    tables: list[tuple[str, pd.DataFrame]] = []

    # 1-3: National + Cross-County averaged by Building Type x BER (Legacy 15-band, 7-grade, AND New 2026 8-band!)
    tables.append(("01_by_building_category_and_ber_band.csv", aggregate_archetypes(df, ["BuildingCategory", "BER_Band"], add_county_averaged_stats=True)))
    tables.append(("02_by_dwelling_type_and_ber_band.csv", aggregate_archetypes(df, ["DwellingTypeDescr", "BER_Band"], add_county_averaged_stats=True)))
    tables.append(("03_by_building_category_and_ber_grade.csv", aggregate_archetypes(df, ["BuildingCategory", "BER_Grade"], add_county_averaged_stats=True)))
    tables.append(("03b_by_building_category_and_ber_2026_scale.csv", aggregate_archetypes(df, ["BuildingCategory", "BER_Grade_2026"], add_county_averaged_stats=True)))
    tables.append(("03c_by_building_category_and_ber_2026_pef_norm.csv", aggregate_archetypes(df, ["BuildingCategory", "BER_Grade_2026_Norm"], add_county_averaged_stats=True)))

    # 4-6: County (26) & SEAI Region (55) tables
    t4 = aggregate_archetypes(df, ["County", "BuildingCategory", "BER_Band"])
    t5 = aggregate_archetypes(df, ["County", "DwellingTypeDescr", "BER_Band"])
    t6 = aggregate_archetypes(df, ["CountyName", "BuildingCategory", "BER_Grade"])
    if args.min_group_size > 1:
        t4 = t4[t4["n_dwellings"] >= args.min_group_size]
        t5 = t5[t5["n_dwellings"] >= args.min_group_size]
        t6 = t6[t6["n_dwellings"] >= args.min_group_size]
    tables.append(("04_by_county_building_category_and_ber_band.csv", t4))
    tables.append(("05_by_county_dwelling_type_and_ber_band.csv", t5))
    tables.append(("06_by_seai_region_building_category_and_ber_grade.csv", t6))

    # 7-8: Construction Era & Heating System stratifications
    tables.append(("07_by_building_category_construction_era_and_ber_grade.csv", aggregate_archetypes(df, ["BuildingCategory", "ConstructionEra", "BER_Grade"], add_county_averaged_stats=True)))
    tables.append(("08_by_building_category_heating_system_and_ber_grade.csv", aggregate_archetypes(df, ["BuildingCategory", "HeatingSystemGroup", "BER_Grade"], add_county_averaged_stats=True)))

    # 9-10: Geographic & Building Type overall summaries
    tables.append(("09a_by_county_summary.csv", aggregate_archetypes(df, ["County"], include_ber_shares=True)))
    tables.append(("09b_by_seai_region_summary.csv", aggregate_archetypes(df, ["CountyName"], include_ber_shares=True)))
    tables.append(("10a_building_parameters_by_category.csv", aggregate_archetypes(df, ["BuildingCategory"], add_county_averaged_stats=True, include_ber_shares=True)))
    tables.append(("10b_building_parameters_by_dwelling_type.csv", aggregate_archetypes(df, ["DwellingTypeDescr"], add_county_averaged_stats=True, include_ber_shares=True)))

    # 11-12: Caveat Sensitivity & CSO Census Selection-Bias Reference Tables + Dictionary
    tables.append(("11_caveat_sensitivity_comparison.csv", t11))
    tables.append(("12_cso_census_weighting_comparison.csv", t12))
    tables.append(("data_dictionary.csv", build_data_dictionary()))

    print("[4/5] Writing CSV outputs ...", flush=True)
    manifest_files = []
    for fname, table in tables:
        out_path = args.output_dir / fname
        table.to_csv(out_path, index=False)
        size_kb = out_path.stat().st_size / 1024.0
        manifest_files.append({"file": fname, "rows": len(table), "cols": table.shape[1], "size_kb": round(size_kb, 1)})
        print(f"      {fname:60s} -> {len(table):6,d} rows x {table.shape[1]:3d} cols ({size_kb:7.1f} KB)", flush=True)

    if args.excel:
        xlsx_path = args.output_dir / "SEAI_BER_Extracted_Summary.xlsx"
        print(f"      Writing {xlsx_path.name} ...", flush=True)
        write_excel_workbook(tables, xlsx_path)

    meta = {
        **audit,
        "include_provisional": args.include_provisional,
        "valid_only_10yr": args.valid_only,
        "provisional_removed": provisional_removed,
        "expired_removed": expired_removed,
        "clean_rows": int(len(df)),
        "valid_delivered_energy_rows": int(df["DelivTotal_kWh_yr"].notna().sum()),
        "valid_delivered_energy_pct": round(float(df["DelivTotal_kWh_yr"].notna().mean() * 100), 2),
        "unique_counties_26": int(df["County"].nunique()),
        "unique_seai_regions": int(df["CountyName"].nunique()),
        "unique_dwelling_types": int(df["DwellingTypeDescr"].nunique()),
        "elapsed_seconds": round(time.time() - t_start, 1),
        "outputs": manifest_files,
    }
    with open(args.output_dir / "extraction_metadata.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    print(f"[5/5] Caveat-aware extraction complete in {meta['elapsed_seconds']}s -> {args.output_dir.resolve()}", flush=True)


if __name__ == "__main__":
    main()
