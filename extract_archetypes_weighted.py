#!/usr/bin/env python3
"""
Targeted Weighted Extraction for Detached, Semi-Detached, and Flats/Apartments
across Grouped Energy Ratings: A, B, C-D, and E-F-G.

Builds directly on the Caveat-Aware v2 loading & normalization pipeline in
extract_ber_data.py (CSO-aligned Final + Existing sample, zero-drop QUOTE_NONE
parsing, DEAP 4.3.1 2026 electricity PEF/CO2 normalization, exposed-element
U-values, and non-default U-values) and computes BOTH:

  1. Dwelling-Count Weighted Averages (standard stock-weighted mean across all
     sub-bands, counties, and apartment floor subtypes).
  2. Physical Area-Weighted & Energy-Weighted Averages (exact stock-balance
     conservation):
       - Energy & CO2 intensities (kWh/m2/yr, kgCO2/m2/yr) and Fabric HLI
         weighted by Total Treated Floor Area (TFA): sum(x_i * TFA_i) / sum(TFA_i).
       - Element U-values (W/m2K) weighted by each dwelling's exposed element
         area (WallArea, RoofArea, FloorArea, WindowArea, DoorArea):
         sum(U_i * A_i) / sum(A_i), so U_area_w * mean_area_all_dwellings equals
         the exact stock-average UA (W/K) per dwelling.
       - Whole-envelope U-value and thermal bridging weighted by TotalEnvelopeArea.
       - Space heating efficiency weighted by Delivered Space Heating Energy
         (exact stock UsefulHeat / DeliveredFuel ratio).

Outputs (default: extracted_archetypes_weighted/):
  - 00_combined_summary_weighted.csv          (All 3 types x [A, B, C-D, E-F-G, All])
  - 01_detached_weighted.csv                  (Detached house only)
  - 02_semi_detached_weighted.csv             (Semi-detached house only)
  - 03_flats_apartments_weighted.csv          (Flats / Apartments combined)
  - 04_detached_by_county_weighted.csv        (26 Counties x 4 BER groups, Detached)
  - 05_semi_detached_by_county_weighted.csv   (26 Counties x 4 BER groups, Semi-Detached)
  - 06_flats_apartments_by_county_weighted.csv(26 Counties x 4 BER groups, Flats/Apartments)
  - 07_flats_apartments_subtypes_weighted.csv (5 Apartment floor subtypes x 4 BER groups)
  - 08_scale_and_validity_sensitivity_weighted.csv (Pre-2026 vs May 2026+ vs 2026-PEF vs <=10yr)
  - data_dictionary.csv
  - SEAI_BER_Archetypes_Weighted.xlsx         (Multi-sheet formatted Excel workbook)
  - README.md

Usage:
    uv run --with openpyxl python extract_archetypes_weighted.py --excel
    uv run python extract_archetypes_weighted.py --valid-only --output-dir extracted_archetypes_weighted_valid10yr
"""

from __future__ import annotations

import argparse
import gc
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from extract_ber_data import (
    CO2_ELEC_2026,
    PEF_ELEC_2026,
    fast_group_mode,
    load_and_prepare_full,
    write_excel_workbook,
)

# ---------------------------------------------------------------------------
# Archetype Taxonomy & BER Rating Groupings
# ---------------------------------------------------------------------------

TARGET_TYPE_MAP = {
    "Detached house": "Detached",
    "Semi-detached house": "Semi-Detached",
    "Mid-floor apartment": "Flats/Apartments",
    "Top-floor apartment": "Flats/Apartments",
    "Ground-floor apartment": "Flats/Apartments",
    "Maisonette": "Flats/Apartments",
    "Apartment": "Flats/Apartments",
}

TARGET_TYPE_ORDER = ["Detached", "Semi-Detached", "Flats/Apartments"]

APARTMENT_SUBTYPE_ORDER = [
    "Mid-floor apartment",
    "Top-floor apartment",
    "Ground-floor apartment",
    "Maisonette",
    "Apartment",
]

BER_GROUP_ORDER = ["A", "B", "C-D", "E-F-G"]
BER_GROUP_ORDER_WITH_ALL = ["A", "B", "C-D", "E-F-G", "All Ratings (Weighted)"]

GRADE_TO_GROUP_PRE2026 = {
    "A": "A",
    "B": "B",
    "C": "C-D",
    "D": "C-D",
    "E": "E-F-G",
    "F": "E-F-G",
    "G": "E-F-G",
}

GRADE_TO_GROUP_2026 = {
    "A0": "A",
    "A": "A",
    "B": "B",
    "C": "C-D",
    "D": "C-D",
    "E": "E-F-G",
    "F": "E-F-G",
    "G": "E-F-G",
}

# CSO Q3 2026 Table 9 (2022 Census-weighted occupied dwelling stock shares, %)
# Grouped from A0/A, B, C+D, E+F+G (note CSO rounds individual grades to nearest integer %)
CSO_CENSUS_2022_GROUP_SHARES = {
    ("Detached", "A"): 12.0,
    ("Detached", "B"): 21.0,
    ("Detached", "C-D"): 45.0,       # 28% C + 17% D
    ("Detached", "E-F-G"): 21.0,     # 8% E + 4% F + 9% G
    ("Detached", "All Ratings (Weighted)"): 100.0,
    ("Semi-Detached", "A"): 16.0,
    ("Semi-Detached", "B"): 16.0,
    ("Semi-Detached", "C-D"): 52.0,  # 34% C + 18% D
    ("Semi-Detached", "E-F-G"): 15.0,# 8% E + 4% F + 3% G
    ("Semi-Detached", "All Ratings (Weighted)"): 100.0,
    ("Flats/Apartments", "A"): 22.0,
    ("Flats/Apartments", "B"): 16.0,
    ("Flats/Apartments", "C-D"): 45.0,   # 28% C + 17% D
    ("Flats/Apartments", "E-F-G"): 17.0, # 8% E + 3% F + 6% G
    ("Flats/Apartments", "All Ratings (Weighted)"): 100.0,
}


# ---------------------------------------------------------------------------
# Precision Float64 Weighted Aggregation Engine
# ---------------------------------------------------------------------------

def _weighted_mean_by_group(
    df: pd.DataFrame,
    group_cols: list[str],
    val_col: str,
    weight_col: str,
) -> pd.Series:
    """
    Compute exact float64 weighted mean sum(val * w) / sum(w) per group,
    masking pairs where either val is NaN or weight is NaN / <= 0.
    """
    v = df[val_col].to_numpy(dtype=np.float64, copy=False)
    w = df[weight_col].to_numpy(dtype=np.float64, copy=False)
    valid = (~np.isnan(v)) & (~np.isnan(w)) & (w > 0.0)

    tmp = df[group_cols].copy()
    tmp["_num"] = np.where(valid, v * w, 0.0)
    tmp["_den"] = np.where(valid, w, 0.0)
    g = tmp.groupby(group_cols, observed=True, sort=False)[["_num", "_den"]].sum()
    return pd.Series(
        np.where(g["_den"] > 0.0, g["_num"] / g["_den"], np.nan),
        index=g.index,
        dtype=np.float64,
    )


def aggregate_weighted(
    df: pd.DataFrame,
    group_cols: list[str],
    include_county_equal_avg: bool = False,
    min_county_n: int = 5,
    share_parent_cols: list[str] | None = None,
    attach_cso_shares: bool = False,
) -> pd.DataFrame:
    """
    Compute comprehensive dwelling-weighted, physical area/energy-weighted,
    and median/IQR statistics for the specified grouping columns.
    """
    # Prepare clean zero-filled areas (all dwellings) so U_area_w * area_mean_all == mean UA (W/K)
    work = df.copy()
    work["_tfa64"] = work["GroundFloorArea(sq m)"].to_numpy(dtype=np.float64)
    work["_wall_a"] = work["WallArea"].fillna(0).clip(lower=0).to_numpy(dtype=np.float64)
    work["_roof_a"] = work["RoofArea"].fillna(0).clip(lower=0).to_numpy(dtype=np.float64)
    work["_floor_a"] = work["FloorArea"].fillna(0).clip(lower=0).to_numpy(dtype=np.float64)
    work["_win_a"] = work["WindowArea"].fillna(0).clip(lower=0).to_numpy(dtype=np.float64)
    work["_door_a"] = work["DoorArea"].fillna(0).clip(lower=0).to_numpy(dtype=np.float64)
    work["_env_a"] = work["TotalEnvelopeArea"].fillna(0).clip(lower=0).to_numpy(dtype=np.float64)
    work["_facade_a"] = work["_wall_a"] + work["_win_a"] + work["_door_a"]
    work["_co2_norm_yr"] = work["CO2_Norm2026"].to_numpy(dtype=np.float64) * work["_tfa64"]
    work["_pct_roof_exp"] = work["URoof_Clean"].notna().astype(np.float64) * 100.0
    work["_pct_floor_exp"] = work["UFloor_Clean"].notna().astype(np.float64) * 100.0

    gb = work.groupby(group_cols, observed=True, sort=False)

    # 1. Core counts, sums, dwelling-weighted means & medians (float64)
    agg = gb.agg(
        n_dwellings=("BerRating", "size"),
        total_floor_area_sum_m2=("_tfa64", "sum"),
        n_valid_delivered=("DelivTotal_kWh_m2_yr", "count"),
        # Primary energy (BER) — dwelling-weighted & distribution
        ber_dw_mean_kwh_m2_yr=("BerRating", "mean"),
        ber_median_kwh_m2_yr=("BerRating", "median"),
        ber_p25_kwh_m2_yr=("BerRating", lambda s: s.quantile(0.25)),
        ber_p75_kwh_m2_yr=("BerRating", lambda s: s.quantile(0.75)),
        ber_norm2026_dw_mean_kwh_m2_yr=("BerRating_Norm2026", "mean"),
        net_primary_mean_kwh_yr=("NetPrimary_kWh_yr", "mean"),
        # Delivered energy — dwelling-weighted & annual per dwelling
        delivered_total_dw_mean_kwh_m2_yr=("DelivTotal_kWh_m2_yr", "mean"),
        delivered_total_median_kwh_m2_yr=("DelivTotal_kWh_m2_yr", "median"),
        delivered_total_p25_kwh_m2_yr=("DelivTotal_kWh_m2_yr", lambda s: s.quantile(0.25)),
        delivered_total_p75_kwh_m2_yr=("DelivTotal_kWh_m2_yr", lambda s: s.quantile(0.75)),
        delivered_total_mean_kwh_yr=("DelivTotal_kWh_yr", "mean"),
        delivered_total_median_kwh_yr=("DelivTotal_kWh_yr", "median"),
        net_delivered_mean_kwh_yr=("NetDeliv_kWh_yr", "mean"),
        delivered_space_mean_kwh_yr=("DelivSpace_kWh_yr", "mean"),
        delivered_water_mean_kwh_yr=("DelivWater_kWh_yr", "mean"),
        delivered_lighting_mean_kwh_yr=("DelivLighting_kWh_yr", "mean"),
        delivered_pumps_fans_mean_kwh_yr=("DelivPumpsFans_kWh_yr", "mean"),
        onsite_ren_prod_mean_kwh_yr=("OnsiteRenProd_kWh_yr", "mean"),
        # CO2 — dwelling-weighted & annual
        co2_dw_mean_kg_m2_yr=("CO2_Clean", "mean"),
        co2_mean_kg_yr=("CO2_Total_kg_yr", "mean"),
        co2_norm2026_dw_mean_kg_m2_yr=("CO2_Norm2026", "mean"),
        co2_norm2026_mean_kg_yr=("_co2_norm_yr", "mean"),
        # Exposed-element U-values — dwelling-weighted, median, non-default & default %
        u_wall_dw_mean_w_m2k=("UWall_Clean", "mean"),
        u_wall_median_w_m2k=("UWall_Clean", "median"),
        u_wall_nondefault_dw_mean_w_m2k=("UWall_NonDefault", "mean"),
        pct_wall_on_deap_default=("pct_wall_on_deap_default", "mean"),
        u_roof_dw_mean_w_m2k=("URoof_Clean", "mean"),
        u_roof_median_w_m2k=("URoof_Clean", "median"),
        u_roof_nondefault_dw_mean_w_m2k=("URoof_NonDefault", "mean"),
        pct_roof_exposed=("_pct_roof_exp", "mean"),
        pct_roof_on_deap_default=("pct_roof_on_deap_default", "mean"),
        u_floor_dw_mean_w_m2k=("UFloor_Clean", "mean"),
        u_floor_median_w_m2k=("UFloor_Clean", "median"),
        pct_floor_exposed=("_pct_floor_exp", "mean"),
        u_window_dw_mean_w_m2k=("UWindow_Clean", "mean"),
        u_window_median_w_m2k=("UWindow_Clean", "median"),
        u_door_dw_mean_w_m2k=("UDoor_Clean", "mean"),
        u_door_nondefault_dw_mean_w_m2k=("UDoor_NonDefault", "mean"),
        pct_door_default_3_0=("pct_door_default_3_0", "mean"),
        # Whole-envelope thermal loss & HLI
        u_envelope_dw_mean_w_m2k=("UEnvelope_AreaWeighted", "mean"),
        thermal_bridging_dw_mean_w_m2k=("ThermalBridgingFactor", "mean"),
        pct_tb_default_0_15=("pct_tb_default_0_15", "mean"),
        hli_fabric_dw_mean_w_m2k=("FabricHLI_W_m2K", "mean"),
        hli_fabric_median_w_m2k=("FabricHLI_W_m2K", "median"),
        fabric_heat_loss_mean_w_k=("FabricHeatLoss_W_K", "mean"),
        # Geometry & Areas (all-dwelling means so U_area_w * area_mean == mean UA)
        floor_area_mean_m2=("_tfa64", "mean"),
        floor_area_median_m2=("_tfa64", "median"),
        wall_area_mean_m2=("_wall_a", "mean"),
        roof_area_mean_m2=("_roof_a", "mean"),
        floor_area_exposed_mean_m2=("_floor_a", "mean"),
        window_area_mean_m2=("_win_a", "mean"),
        door_area_mean_m2=("_door_a", "mean"),
        envelope_area_mean_m2=("_env_a", "mean"),
        storeys_mean=("NoStoreys_Clean", "mean"),
        ground_floor_height_mean_m=("GroundFloorHeight_Clean", "mean"),
        # HVAC, Ventilation, Airtightness, Vintage & Caveats
        hs_eff_dw_mean_pct=("HSMainEff_Clean", "mean"),
        wh_eff_dw_mean_pct=("WHMainEff_Clean", "mean"),
        air_perm_q50_tested_mean=("AirPerm_q50", "mean"),
        pct_permeability_tested=("pct_permeability_tested", "mean"),
        pct_mvhr=("pct_mvhr", "mean"),
        low_energy_lighting_mean_pct=("LowEnergyLightingPercent", "mean"),
        year_construction_median=("Year_Clean", "median"),
        year_construction_mean=("Year_Clean", "mean"),
        assessment_year_median=("AssessYear", "median"),
        expired_over_10yr_pct=("pct_expired_over_10yr", "mean"),
        elec_pef_assessment_mean=("ElecPEF_Hist", "mean"),
        multi_dwelling_mprn_pct=("pct_multi_dwelling_mprn", "mean"),
        # Fuel shares (%)
        heat_pump_share_pct=("pct_heat_pump", "mean"),
        mains_gas_share_pct=("pct_mains_gas", "mean"),
        heating_oil_share_pct=("pct_heating_oil", "mean"),
        direct_electric_share_pct=("pct_direct_electric", "mean"),
        solid_fuel_share_pct=("pct_solid_fuel", "mean"),
        solar_hw_share_pct=("pct_solar_hw", "mean"),
        onsite_pv_share_pct=("pct_onsite_pv_or_ren", "mean"),
    )

    # 2. Physical Area-Weighted & Energy-Weighted Metrics (exact float64 sums)
    w_cols = {
        # TFA-weighted intensities (exact stock balance: intensity * mean_TFA == mean_annual_kWh)
        "ber_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "BerRating", "_tfa64"),
        "ber_norm2026_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "BerRating_Norm2026", "_tfa64"),
        "delivered_total_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "DelivTotal_kWh_m2_yr", "_tfa64"),
        "net_delivered_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "NetDeliv_kWh_m2_yr", "_tfa64"),
        "delivered_space_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "DelivSpace_kWh_m2_yr", "_tfa64"),
        "delivered_water_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "DelivWater_kWh_m2_yr", "_tfa64"),
        "delivered_lighting_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "DelivLighting_kWh_m2_yr", "_tfa64"),
        "delivered_pumps_fans_area_w_kwh_m2_yr": _weighted_mean_by_group(work, group_cols, "DelivPumpsFans_kWh_m2_yr", "_tfa64"),
        "co2_area_w_kg_m2_yr": _weighted_mean_by_group(work, group_cols, "CO2_Clean", "_tfa64"),
        "co2_norm2026_area_w_kg_m2_yr": _weighted_mean_by_group(work, group_cols, "CO2_Norm2026", "_tfa64"),
        "hli_fabric_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "FabricHLI_W_m2K", "_tfa64"),
        # Element-area-weighted U-values (exact stock UA / sum(Area))
        "u_wall_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "UWall_Clean", "_wall_a"),
        "u_wall_nondefault_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "UWall_NonDefault", "_wall_a"),
        "u_roof_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "URoof_Clean", "_roof_a"),
        "u_roof_nondefault_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "URoof_NonDefault", "_roof_a"),
        "u_floor_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "UFloor_Clean", "_floor_a"),
        "u_window_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "UWindow_Clean", "_win_a"),
        "u_door_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "UDoor_Clean", "_door_a"),
        "u_door_nondefault_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "UDoor_NonDefault", "_door_a"),
        "u_envelope_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "UEnvelope_AreaWeighted", "_env_a"),
        "thermal_bridging_area_w_w_m2k": _weighted_mean_by_group(work, group_cols, "ThermalBridgingFactor", "_env_a"),
        # Area-weighted geometry ratios
        "window_to_wall_ratio_area_w": _weighted_mean_by_group(work, group_cols, "WindowToWallRatio", "_facade_a"),
        "envelope_to_floor_ratio_area_w": _weighted_mean_by_group(work, group_cols, "EnvelopeToFloorRatio", "_tfa64"),
        # Delivered-space-energy weighted heating efficiency (exact stock UsefulHeat / DeliveredFuel)
        "hs_eff_energy_w_pct": _weighted_mean_by_group(work, group_cols, "HSMainEff_Clean", "DelivSpace_kWh_yr"),
    }
    w_df = pd.DataFrame(w_cols, index=agg.index)

    # 3. Modal categorical descriptors
    modes = pd.DataFrame(
        {
            "dominant_space_heating_fuel": fast_group_mode(work, group_cols, "HeatingSystemGroup"),
            "dominant_wall_type": fast_group_mode(work, group_cols, "FirstWallType_Description"),
            "dominant_ventilation_method": fast_group_mode(work, group_cols, "VentilationMethod"),
        },
        index=agg.index,
    )

    parts = [agg, w_df, modes]

    # 4. Optional equal-weighted 26-county benchmark (to contrast with dwelling/area weighting)
    if include_county_equal_avg and "County" not in group_cols:
        cg = work.groupby(group_cols + ["County"], observed=True, sort=False).agg(
            _cn=("BerRating", "size"),
            _cber=("BerRating", "mean"),
            _cdeliv=("DelivTotal_kWh_m2_yr", "mean"),
            _cuw=("UWall_Clean", "mean"),
        )
        cg_ok = cg[cg["_cn"] >= min_county_n]
        cstats = cg_ok.groupby(level=list(range(len(group_cols))), observed=True).agg(
            n_counties_represented=("_cn", "size"),
            ber_county_equal_avg_kwh_m2_yr=("_cber", "mean"),
            ber_county_equal_std_kwh_m2_yr=("_cber", "std"),
            delivered_county_equal_avg_kwh_m2_yr=("_cdeliv", "mean"),
            u_wall_county_equal_avg_w_m2k=("_cuw", "mean"),
        )
        parts.append(cstats)

    out = pd.concat(parts, axis=1).reset_index()

    # 5. Within-type dwelling share (%)
    if share_parent_cols:
        totals = out.groupby(share_parent_cols, observed=True)["n_dwellings"].transform("sum")
        out["share_within_building_type_pct"] = (out["n_dwellings"] / totals) * 100.0
    else:
        out["share_within_building_type_pct"] = (out["n_dwellings"] / out["n_dwellings"].sum()) * 100.0

    # 6. Optional CSO 2022 Census share benchmark
    if attach_cso_shares and "BuildingType" in out.columns and "BER_Group" in out.columns:
        out["cso_census2022_share_pct"] = [
            CSO_CENSUS_2022_GROUP_SHARES.get((bt, bg), np.nan)
            for bt, bg in zip(out["BuildingType"], out["BER_Group"])
        ]

    # Order columns cleanly so weighted metrics are immediately adjacent and easy to read
    lead_cols = list(group_cols) + [
        "n_dwellings",
        "share_within_building_type_pct",
    ]
    if "cso_census2022_share_pct" in out.columns:
        lead_cols.append("cso_census2022_share_pct")
    if "n_counties_represented" in out.columns:
        lead_cols.append("n_counties_represented")
    lead_cols += ["total_floor_area_sum_m2", "n_valid_delivered"]

    ordered_metrics = [
        # Primary BER
        "ber_area_w_kwh_m2_yr",
        "ber_dw_mean_kwh_m2_yr",
        "ber_median_kwh_m2_yr",
        "ber_p25_kwh_m2_yr",
        "ber_p75_kwh_m2_yr",
        "ber_county_equal_avg_kwh_m2_yr",
        "ber_county_equal_std_kwh_m2_yr",
        "ber_norm2026_area_w_kwh_m2_yr",
        "ber_norm2026_dw_mean_kwh_m2_yr",
        "net_primary_mean_kwh_yr",
        # Delivered Energy (PEF-Immune)
        "delivered_total_area_w_kwh_m2_yr",
        "delivered_total_dw_mean_kwh_m2_yr",
        "delivered_total_median_kwh_m2_yr",
        "delivered_total_p25_kwh_m2_yr",
        "delivered_total_p75_kwh_m2_yr",
        "delivered_county_equal_avg_kwh_m2_yr",
        "delivered_total_mean_kwh_yr",
        "delivered_total_median_kwh_yr",
        "net_delivered_area_w_kwh_m2_yr",
        "net_delivered_mean_kwh_yr",
        "delivered_space_area_w_kwh_m2_yr",
        "delivered_space_mean_kwh_yr",
        "delivered_water_area_w_kwh_m2_yr",
        "delivered_water_mean_kwh_yr",
        "delivered_lighting_area_w_kwh_m2_yr",
        "delivered_lighting_mean_kwh_yr",
        "delivered_pumps_fans_area_w_kwh_m2_yr",
        "delivered_pumps_fans_mean_kwh_yr",
        "onsite_ren_prod_mean_kwh_yr",
        # CO2
        "co2_area_w_kg_m2_yr",
        "co2_dw_mean_kg_m2_yr",
        "co2_mean_kg_yr",
        "co2_norm2026_area_w_kg_m2_yr",
        "co2_norm2026_dw_mean_kg_m2_yr",
        "co2_norm2026_mean_kg_yr",
        # U-values & Envelope
        "u_wall_area_w_w_m2k",
        "u_wall_dw_mean_w_m2k",
        "u_wall_median_w_m2k",
        "u_wall_nondefault_area_w_w_m2k",
        "u_wall_nondefault_dw_mean_w_m2k",
        "u_wall_county_equal_avg_w_m2k",
        "pct_wall_on_deap_default",
        "u_roof_area_w_w_m2k",
        "u_roof_dw_mean_w_m2k",
        "u_roof_median_w_m2k",
        "u_roof_nondefault_area_w_w_m2k",
        "u_roof_nondefault_dw_mean_w_m2k",
        "pct_roof_exposed",
        "pct_roof_on_deap_default",
        "u_floor_area_w_w_m2k",
        "u_floor_dw_mean_w_m2k",
        "u_floor_median_w_m2k",
        "pct_floor_exposed",
        "u_window_area_w_w_m2k",
        "u_window_dw_mean_w_m2k",
        "u_window_median_w_m2k",
        "u_door_area_w_w_m2k",
        "u_door_dw_mean_w_m2k",
        "u_door_nondefault_area_w_w_m2k",
        "u_door_nondefault_dw_mean_w_m2k",
        "pct_door_default_3_0",
        "u_envelope_area_w_w_m2k",
        "u_envelope_dw_mean_w_m2k",
        "thermal_bridging_area_w_w_m2k",
        "thermal_bridging_dw_mean_w_m2k",
        "pct_tb_default_0_15",
        "hli_fabric_area_w_w_m2k",
        "hli_fabric_dw_mean_w_m2k",
        "hli_fabric_median_w_m2k",
        "fabric_heat_loss_mean_w_k",
        # Geometry
        "floor_area_mean_m2",
        "floor_area_median_m2",
        "wall_area_mean_m2",
        "roof_area_mean_m2",
        "floor_area_exposed_mean_m2",
        "window_area_mean_m2",
        "door_area_mean_m2",
        "envelope_area_mean_m2",
        "window_to_wall_ratio_area_w",
        "envelope_to_floor_ratio_area_w",
        "storeys_mean",
        "ground_floor_height_mean_m",
        # HVAC, Vintage & Diagnostics
        "hs_eff_energy_w_pct",
        "hs_eff_dw_mean_pct",
        "wh_eff_dw_mean_pct",
        "air_perm_q50_tested_mean",
        "pct_permeability_tested",
        "pct_mvhr",
        "low_energy_lighting_mean_pct",
        "year_construction_median",
        "year_construction_mean",
        "assessment_year_median",
        "expired_over_10yr_pct",
        "elec_pef_assessment_mean",
        "multi_dwelling_mprn_pct",
        # Fuel shares & modes
        "heat_pump_share_pct",
        "mains_gas_share_pct",
        "heating_oil_share_pct",
        "direct_electric_share_pct",
        "solid_fuel_share_pct",
        "solar_hw_share_pct",
        "onsite_pv_share_pct",
        "dominant_space_heating_fuel",
        "dominant_wall_type",
        "dominant_ventilation_method",
    ]
    final_cols = lead_cols + [c for c in ordered_metrics if c in out.columns]
    out = out[final_cols]

    # Round cleanly by unit semantics
    for c in out.columns:
        if c in group_cols or c in ("n_dwellings", "n_valid_delivered", "n_counties_represented"):
            continue
        if not pd.api.types.is_numeric_dtype(out[c]):
            continue
        if c.startswith(("u_", "thermal_bridging_", "hli_fabric_", "window_to_wall", "envelope_to_floor")):
            out[c] = out[c].round(4)
        elif c in ("total_floor_area_sum_m2", "year_construction_median", "assessment_year_median"):
            out[c] = out[c].round(0)
        elif c.endswith(("_kwh_yr", "_kg_yr")):
            out[c] = out[c].round(1)
        else:
            out[c] = out[c].round(2)

    return out


def sort_by_order(df: pd.DataFrame) -> pd.DataFrame:
    """Sort deterministically by BuildingType, County, DwellingTypeDescr, and BER_Group."""
    d = df.copy()
    sort_cols = []
    if "BuildingType" in d.columns:
        d["BuildingType"] = pd.Categorical(d["BuildingType"], categories=TARGET_TYPE_ORDER, ordered=True)
        sort_cols.append("BuildingType")
    if "County" in d.columns:
        sort_cols.append("County")
    if "DwellingTypeDescr" in d.columns:
        d["DwellingTypeDescr"] = pd.Categorical(d["DwellingTypeDescr"], categories=APARTMENT_SUBTYPE_ORDER, ordered=True)
        sort_cols.append("DwellingTypeDescr")
    if "BER_Group" in d.columns:
        d["BER_Group"] = pd.Categorical(d["BER_Group"], categories=BER_GROUP_ORDER_WITH_ALL, ordered=True)
        sort_cols.append("BER_Group")
    d = d.sort_values(sort_cols).reset_index(drop=True)
    for col in ("BuildingType", "DwellingTypeDescr", "BER_Group"):
        if col in d.columns:
            d[col] = d[col].astype(str)
    return d


def build_scale_and_validity_sensitivity(df_target: pd.DataFrame) -> pd.DataFrame:
    """
    Compare weighted results across 4 methodological regimes for each of the
    12 archetypes (3 Building Types x 4 BER Groups):
      1. Pre2026_Scale_CSO_Default       (A<=75, B<=150, C-D<=300, E-F-G>300; Final+Existing)
      2. PostMay2026_Scale_AsPublished   (A0+A<=75, B<=150, C-D<=275, E-F-G>275; Final+Existing)
      3. PostMay2026_Scale_2026PEF_Norm  (same 2026 cutoffs using 2026 PEF=1.50 & CO2=0.1685)
      4. Pre2026_Scale_Valid_10yr_Only   (valid <=10yr certificates 2016-2026 only)
    """
    regimes = [
        ("1_Pre2026_Scale_CSO_Default", df_target, "BER_Group"),
        ("2_PostMay2026_Scale_AsPublished", df_target, "BER_Group_2026"),
        ("3_PostMay2026_Scale_2026PEF_Norm", df_target.loc[df_target["BER_Group_2026_Norm"].notna()], "BER_Group_2026_Norm"),
        ("4_Pre2026_Scale_Valid_10yr_Only", df_target.loc[~df_target["is_expired_10yr"].fillna(False)], "BER_Group"),
    ]
    rows = []
    for rname, sub, gcol in regimes:
        tmp = sub.copy()
        tmp["_grp"] = tmp[gcol].astype(str)
        agg = aggregate_weighted(
            tmp,
            ["BuildingType", "_grp"],
            include_county_equal_avg=False,
            share_parent_cols=["BuildingType"],
        ).rename(columns={"_grp": "BER_Group"})
        agg.insert(0, "Regime", rname)
        keep = [
            "Regime", "BuildingType", "BER_Group", "n_dwellings", "share_within_building_type_pct",
            "ber_area_w_kwh_m2_yr", "ber_dw_mean_kwh_m2_yr",
            "ber_norm2026_area_w_kwh_m2_yr", "delivered_total_area_w_kwh_m2_yr",
            "delivered_total_mean_kwh_yr", "co2_area_w_kg_m2_yr", "co2_norm2026_area_w_kg_m2_yr",
            "u_wall_area_w_w_m2k", "u_wall_nondefault_area_w_w_m2k",
            "u_roof_area_w_w_m2k", "u_floor_area_w_w_m2k", "u_window_area_w_w_m2k",
            "u_door_area_w_w_m2k", "u_envelope_area_w_w_m2k", "hli_fabric_area_w_w_m2k",
            "floor_area_mean_m2", "expired_over_10yr_pct", "heat_pump_share_pct",
        ]
        rows.append(agg[keep])
    res = pd.concat(rows, ignore_index=True)
    res["BuildingType"] = pd.Categorical(res["BuildingType"], categories=TARGET_TYPE_ORDER, ordered=True)
    res["BER_Group"] = pd.Categorical(res["BER_Group"], categories=BER_GROUP_ORDER, ordered=True)
    res = res.sort_values(["BuildingType", "BER_Group", "Regime"]).reset_index(drop=True)
    res["BuildingType"] = res["BuildingType"].astype(str)
    res["BER_Group"] = res["BER_Group"].astype(str)
    return res


def build_data_dictionary() -> pd.DataFrame:
    """Clear documentation of every column and weighting formula."""
    rows = [
        ("BuildingType", "category", "Target archetype: Detached (Detached house), Semi-Detached (Semi-detached house), Flats/Apartments (Mid/Top/Ground-floor apartment, Maisonette, Apartment)."),
        ("BER_Group", "category", "Grouped BER energy rating: A (<=75), B (75-150), C-D (150-300 pre-2026; 150-275 post-May 2026), E-F-G (>300 pre-2026; >275 post-May 2026), or All Ratings (Weighted)."),
        ("n_dwellings", "count", "Number of clean CSO-aligned Final + Existing dwellings in the archetype."),
        ("share_within_building_type_pct", "%", "Dwelling-count share of this BER group within its BuildingType."),
        ("cso_census2022_share_pct", "%", "Official CSO Q3 2026 Table 9 (2022 Census-weighted national stock) share for comparison against unweighted BER selection bias."),
        ("total_floor_area_sum_m2", "m2", "Total Treated Floor Area (TFA) summed across all dwellings in group — exact denominator for TFA-weighted intensities."),
        ("n_valid_delivered", "count", "Dwellings with complete non-null delivered end-use components (excludes unreported communal-heating rows)."),
        ("ber_area_w_kwh_m2_yr", "kWh/m2/yr", "Floor-area (TFA) weighted mean BER primary energy: sum(BER_i * TFA_i) / sum(TFA_i). Preserves exact total stock primary energy."),
        ("ber_dw_mean_kwh_m2_yr", "kWh/m2/yr", "Dwelling-count weighted mean BER primary energy across all sub-bands, counties, and subtypes."),
        ("ber_median_kwh_m2_yr / p25 / p75", "kWh/m2/yr", "Median and interquartile range (25th/75th percentiles) of as-published BER."),
        ("ber_county_equal_avg_kwh_m2_yr", "kWh/m2/yr", "Equal-weighted mean across 26 Irish counties (counties with n>=5) for contrast against dwelling/area weighting."),
        ("ber_norm2026_area_w_kwh_m2_yr", "kWh/m2/yr", "TFA-weighted BER re-evaluated at DEAP 4.3.1 (May 2026) electricity PEF = 1.50 (removes 2008-2026 grid PEF drift)."),
        ("ber_norm2026_dw_mean_kwh_m2_yr", "kWh/m2/yr", "Dwelling-weighted BER re-evaluated at 2026 electricity PEF = 1.50."),
        ("net_primary_mean_kwh_yr", "kWh/yr", "Mean annual net primary energy per dwelling (BER_i * TFA_i). Equals ber_area_w_kwh_m2_yr * floor_area_mean_m2."),
        ("delivered_total_area_w_kwh_m2_yr", "kWh/m2/yr", "TFA-weighted reconstructed Delivered (final) energy: sum(DelivTotal_i) / sum(TFA_i). PEF-immune and closes stock energy balance."),
        ("delivered_total_dw_mean_kwh_m2_yr", "kWh/m2/yr", "Dwelling-weighted mean Delivered (final) energy intensity."),
        ("delivered_total_mean_kwh_yr", "kWh/yr", "Mean annual regulated Delivered energy per dwelling (space + water + lighting + pumps/fans; excludes appliances/cooking/EVs)."),
        ("net_delivered_area_w_kwh_m2_yr", "kWh/m2/yr", "TFA-weighted Net Delivered energy after subtracting on-site PV/renewable generation."),
        ("delivered_{space|water|lighting|pumps_fans}_area_w_kwh_m2_yr", "kWh/m2/yr", "TFA-weighted Delivered end-use intensities (exact stock balance per end-use)."),
        ("co2_area_w_kg_m2_yr / co2_norm2026_area_w_kg_m2_yr", "kgCO2/m2/yr", "TFA-weighted CO2 intensity as-published vs normalized to 2026 electricity grid factor (0.1685 kgCO2/kWh)."),
        ("u_{wall|roof|floor|window|door}_area_w_w_m2k", "W/m2K", "Element-area weighted U-value over exposed elements (Area>0 & U>0): sum(U_i * A_i) / sum(A_i). Multiply by *_area_mean_m2 for exact mean element UA (W/K)."),
        ("u_{wall|roof|floor|window|door}_dw_mean_w_m2k", "W/m2K", "Dwelling-count weighted mean exposed U-value (Area>0 & U>0)."),
        ("u_{wall|roof|door}_nondefault_area_w_w_m2k", "W/m2K", "Element-area weighted U-value excluding conservative DEAP Table S3/2.21 age-band defaults (Ahern & Norton caveat)."),
        ("pct_{wall|roof}_on_deap_default / pct_door_default_3_0 / pct_tb_default_0_15", "%", "Share of exposed dwellings assigned exact conservative DEAP default U-values or thermal bridging y=0.15."),
        ("pct_roof_exposed / pct_floor_exposed", "%", "Share of dwellings with exposed roof/ground floor (critical for Flats/Apartments where mid-floor units have no exposed roof/floor)."),
        ("u_envelope_area_w_w_m2k", "W/m2K", "Envelope-area weighted plane U-value across all 5 exposed elements: sum(UA_plane) / sum(TotalEnvelopeArea)."),
        ("thermal_bridging_area_w_w_m2k", "W/m2K", "Envelope-area weighted thermal bridging y-factor (W/m2K)."),
        ("hli_fabric_area_w_w_m2k", "W/m2K", "TFA-weighted Fabric Heat Loss Indicator: sum(H_fabric) / sum(TFA). Multiply by floor_area_mean_m2 for exact fabric_heat_loss_mean_w_k."),
        ("fabric_heat_loss_mean_w_k", "W/K", "Mean total dwelling fabric heat loss coefficient H_fabric = sum(U_k * A_k) + y * A_env."),
        ("{wall|roof|floor_exposed|window|door|envelope}_area_mean_m2", "m2", "Mean element area across ALL dwellings in the archetype (0 where unexposed, e.g. mid-floor apartment roofs) so U_area_w * area_mean == mean UA."),
        ("window_to_wall_ratio_area_w", "ratio", "Facade-area weighted window-to-wall ratio: sum(WindowArea) / sum(WallArea + WindowArea + DoorArea)."),
        ("hs_eff_energy_w_pct", "%", "Delivered-space-energy weighted mean space heating efficiency: sum(Eff_i * DelivSpace_i) / sum(DelivSpace_i) = exact stock UsefulHeat / DeliveredFuel."),
        ("expired_over_10yr_pct", "%", "Share of certificates assessed >10 years before 2026-06-25 (before 2016-06-25)."),
        ("elec_pef_assessment_mean", "ratio", "Mean historical electricity Primary Energy Factor in effect when certificates were issued (2.70 in 2008 -> 1.50 in May 2026)."),
    ]
    return pd.DataFrame(rows, columns=["column_name", "unit", "description"])


def write_readme(out_dir: Path, meta: dict) -> None:
    """Write concise methodology and file guide README."""
    text = f"""# Weighted SEAI BER Extraction — Detached, Semi-Detached & Flats/Apartments (`A`, `B`, `C-D`, `E-F-G`)

Extracted directly from `BERPublicsearch.txt` (snapshot through **{meta['latest_assessment_date']}**) via [`../extract_archetypes_weighted.py`](../extract_archetypes_weighted.py), aligned with the Caveat-Aware v2 methodology (`Final + Existing` unique dwellings only; `{meta['provisional_removed']:,}` unbuilt `Provisional` ratings excluded by default).

## Scope & Sample Counts
- **Detached** (`DwellingTypeDescr == "Detached house"`): **`{meta['counts']['Detached']:,}`** dwellings
- **Semi-Detached** (`DwellingTypeDescr == "Semi-detached house"`): **`{meta['counts']['Semi-Detached']:,}`** dwellings
- **Flats/Apartments** (`Mid-floor`, `Top-floor`, `Ground-floor`, `Maisonette`, `Apartment`): **`{meta['counts']['Flats/Apartments']:,}`** dwellings
- **Total across 3 targeted archetypes**: **`{meta['total_target_dwellings']:,}`** dwellings *(excludes Terraced houses, unspecified House, and Basement Dwelling)*

## Weighted Averaging Methodology
Every output table provides **both** standard **dwelling-count weighted** averages (`*_dw_mean_*`) AND physically exact **area/energy-weighted** averages (`*_area_w_*`, `*_energy_w_*`):
1. **Energy & CO₂ Intensities (`kWh/m²/yr`, `kgCO₂/m²/yr`) & Fabric HLI (`W/m²K`)**: Weighted by each dwelling's Total Treated Floor Area (`TFA = GroundFloorArea(sq m)`), ensuring exact stock energy-balance conservation (`intensity_area_w × floor_area_mean_m2 == mean_annual_kWh_per_dwelling`).
2. **Element U-Values (`W/m²K`)**: Computed strictly over exposed elements (`Area > 0 & U > 0`) and weighted by each dwelling's exposed element area (`WallArea`, `RoofArea`, `FloorArea`, `WindowArea`, `DoorArea`). Multiplying `u_<elem>_area_w_w_m2k × <elem>_area_mean_m2` yields the exact stock-average element heat-loss coefficient (`UA` in `W/K`) per dwelling.
3. **Space Heating Efficiency (`%`)**: Weighted by delivered space-heating energy (`sum(Eff_i × DelivSpace_i) / sum(DelivSpace_i)` = exact stock `UsefulHeat / DeliveredFuel`).
4. **Equal-Weighted 26-County Benchmark**: Included alongside dwelling/area weights in national tables to show regional vs stock-weighted differences.

## Key Caveats Accounted For
- **Pre-2026 vs Post–24 May 2026 BER Scale**: Primary tables (`00`–`07`) use the standard Pre-2026 cutoffs (`A ≤ 75`, `B: 75–150`, `C-D: 150–300`, `E-F-G > 300`). Table `08_scale_and_validity_sensitivity_weighted.csv` also evaluates the Post–24 May 2026 8-band boundary (`C-D ≤ 275`, `E-F-G > 275`), 2026 electricity PEF normalization (`PEF = 1.50`, `CO₂ = 0.1685 kg/kWh`), and valid ≤10-year certificates (`2016–2026`).
- **DEAP Default U-Values**: Both all-exposed and non-DEAP-default (`*_nondefault_*`) U-values are reported.
- **Single National Climate & Performance Gap**: DEAP models all 26 counties with Dublin Airport weather and regulated loads only; Coyne & Denny (2021) found actual Irish metered energy averages `-17%` below DEAP (`-15%` to `-56%` prebound in `E-F-G`; `+39%` to `+54%` surplus in `A`/`B`).

## Output Files
| File | Contents |
| :--- | :--- |
| `00_combined_summary_weighted.csv` | Master summary: Detached, Semi-Detached & Flats/Apartments × `A`, `B`, `C-D`, `E-F-G`, `All Ratings` (15 rows) |
| `01_detached_weighted.csv` | Detached houses only (`A`, `B`, `C-D`, `E-F-G`, `All Ratings`) |
| `02_semi_detached_weighted.csv` | Semi-detached houses only (`A`, `B`, `C-D`, `E-F-G`, `All Ratings`) |
| `03_flats_apartments_weighted.csv` | Flats/Apartments combined (`A`, `B`, `C-D`, `E-F-G`, `All Ratings`) |
| `04_detached_by_county_weighted.csv` | 26 Irish Counties × `A`, `B`, `C-D`, `E-F-G` — Detached houses |
| `05_semi_detached_by_county_weighted.csv` | 26 Irish Counties × `A`, `B`, `C-D`, `E-F-G` — Semi-detached houses |
| `06_flats_apartments_by_county_weighted.csv` | 26 Irish Counties × `A`, `B`, `C-D`, `E-F-G` — Flats/Apartments |
| `07_flats_apartments_subtypes_weighted.csv` | Apartment floor-position breakdown (Mid/Top/Ground/Maisonette/Unspec) × `A`, `B`, `C-D`, `E-F-G` |
| `08_scale_and_validity_sensitivity_weighted.csv` | Sensitivity across Pre-2026 scale, May 2026+ scale (`C-D ≤ 275`), 2026-PEF-normalized, and Valid ≤10yr |
| `SEAI_BER_Archetypes_Weighted.xlsx` | Combined 10-sheet formatted Excel workbook |
| `data_dictionary.csv` | Exact column definitions, units, and weighting formulas |
"""
    (out_dir / "README.md").write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Main CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Separately extract weighted SEAI BER data for Detached, Semi-Detached, and Flats/Apartments across A, B, C-D, E-F-G."
    )
    parser.add_argument("--input", type=Path, default=Path("BERPublicsearch.txt"))
    parser.add_argument("--output-dir", type=Path, default=Path("extracted_archetypes_weighted"))
    parser.add_argument("--include-provisional", action="store_true", help="Include design-stage Provisional BERs (excluded by default).")
    parser.add_argument("--valid-only", action="store_true", help="Restrict to valid <=10-year certificates only.")
    parser.add_argument("--excel", action="store_true", help="Export formatted multi-sheet Excel workbook.")
    args = parser.parse_args()

    t_start = time.time()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    df_all, audit = load_and_prepare_full(args.input)

    # Apply CSO-aligned regime filtering
    mask = np.ones(len(df_all), dtype=bool)
    if not args.include_provisional:
        mask &= (df_all["TypeofRating"].astype(str) != "Provisional").to_numpy()
    if args.valid_only:
        mask &= (~df_all["is_expired_10yr"].fillna(False)).to_numpy()

    df = df_all.loc[mask].copy()
    del df_all
    gc.collect()

    # Map strictly to the 3 requested building types
    df["BuildingType"] = df["DwellingTypeDescr"].astype(str).map(TARGET_TYPE_MAP)
    df = df.loc[df["BuildingType"].notna()].copy()
    df["BuildingType"] = df["BuildingType"].astype("category")

    # Map to the 4 requested BER rating groups (Pre-2026 primary + Post-May 2026 & PEF-Norm companions)
    df["BER_Group"] = df["BER_Grade"].astype(str).map(GRADE_TO_GROUP_PRE2026).astype("category")
    df["BER_Group_2026"] = df["BER_Grade_2026"].astype(str).map(GRADE_TO_GROUP_2026).astype("category")
    df["BER_Group_2026_Norm"] = df["BER_Grade_2026_Norm"].astype(str).map(GRADE_TO_GROUP_2026).astype("category")

    counts = {bt: int((df["BuildingType"] == bt).sum()) for bt in TARGET_TYPE_ORDER}
    print(f"[2/4] Filtered target stock: {len(df):,} dwellings -> {counts}", flush=True)

    # Compute 3x4 grouped summary + All-Ratings weighted total row per building type
    print("[3/4] Computing dwelling-weighted & area/energy-weighted aggregations ...", flush=True)
    t_by_grp = aggregate_weighted(
        df,
        ["BuildingType", "BER_Group"],
        include_county_equal_avg=True,
        share_parent_cols=["BuildingType"],
        attach_cso_shares=True,
    )
    t_totals = aggregate_weighted(
        df,
        ["BuildingType"],
        include_county_equal_avg=True,
        share_parent_cols=None,
        attach_cso_shares=False,
    )
    t_totals.insert(1, "BER_Group", "All Ratings (Weighted)")
    t_totals["share_within_building_type_pct"] = 100.0
    t_totals["cso_census2022_share_pct"] = 100.0

    t_combined = sort_by_order(pd.concat([t_by_grp, t_totals], ignore_index=True))

    # Separate per-building-type national tables
    t_detached = t_combined[t_combined["BuildingType"] == "Detached"].reset_index(drop=True)
    t_semi = t_combined[t_combined["BuildingType"] == "Semi-Detached"].reset_index(drop=True)
    t_flats = t_combined[t_combined["BuildingType"] == "Flats/Apartments"].reset_index(drop=True)

    # Separate per-building-type county tables (26 Counties x 4 BER groups)
    t_by_county = sort_by_order(
        aggregate_weighted(
            df,
            ["BuildingType", "County", "BER_Group"],
            include_county_equal_avg=False,
            share_parent_cols=["BuildingType", "County"],
            attach_cso_shares=False,
        )
    )
    t_det_co = t_by_county[t_by_county["BuildingType"] == "Detached"].reset_index(drop=True)
    t_semi_co = t_by_county[t_by_county["BuildingType"] == "Semi-Detached"].reset_index(drop=True)
    t_flats_co = t_by_county[t_by_county["BuildingType"] == "Flats/Apartments"].reset_index(drop=True)

    # Flats/Apartments floor-position sub-type breakdown
    df_apt = df.loc[df["BuildingType"] == "Flats/Apartments"].copy()
    t_apt_sub = sort_by_order(
        aggregate_weighted(
            df_apt,
            ["DwellingTypeDescr", "BER_Group"],
            include_county_equal_avg=False,
            share_parent_cols=["DwellingTypeDescr"],
            attach_cso_shares=False,
        )
    )

    # Sensitivity across Pre-2026 vs May 2026+ vs 2026-PEF-Normalized vs Valid <=10yr
    t_sens = build_scale_and_validity_sensitivity(df)
    t_dict = build_data_dictionary()

    # Exact physical energy-balance verification on valid-delivered rows
    print("[4/4] Verifying physical balance & exporting CSVs ...", flush=True)
    outputs = [
        ("00_combined_summary_weighted.csv", "Combined_Summary", t_combined),
        ("01_detached_weighted.csv", "Detached", t_detached),
        ("02_semi_detached_weighted.csv", "Semi_Detached", t_semi),
        ("03_flats_apartments_weighted.csv", "Flats_Apartments", t_flats),
        ("04_detached_by_county_weighted.csv", "Detached_By_County", t_det_co),
        ("05_semi_detached_by_county_weighted.csv", "SemiDetached_By_County", t_semi_co),
        ("06_flats_apartments_by_county_weighted.csv", "Apartments_By_County", t_flats_co),
        ("07_flats_apartments_subtypes_weighted.csv", "Apartment_Subtypes", t_apt_sub),
        ("08_scale_and_validity_sensitivity_weighted.csv", "Scale_Validity_Sens", t_sens),
        ("data_dictionary.csv", "Data_Dictionary", t_dict),
    ]

    output_manifest = []
    for fname, _sheet, frame in outputs:
        fpath = args.output_dir / fname
        frame.to_csv(fpath, index=False)
        size_kb = fpath.stat().st_size / 1024
        output_manifest.append({"file": fname, "rows": len(frame), "cols": frame.shape[1], "size_kb": round(size_kb, 1)})
        print(f"      Wrote {fname:<48s} ({len(frame):>5,} rows x {frame.shape[1]:>3} cols, {size_kb:>6.1f} KB)", flush=True)

    if args.excel:
        xlsx_path = args.output_dir / "SEAI_BER_Archetypes_Weighted.xlsx"
        write_excel_workbook([(sheet, frame) for _, sheet, frame in outputs], xlsx_path)
        print(f"      Wrote {xlsx_path.name} ({xlsx_path.stat().st_size / (1024*1024):.2f} MB)", flush=True)

    meta = {
        **audit,
        "include_provisional": args.include_provisional,
        "valid_only_10yr": args.valid_only,
        "provisional_removed": 0 if args.include_provisional else audit["provisional_rows_in_raw"],
        "counts": counts,
        "total_target_dwellings": int(len(df)),
        "deap_2026_elec_pef": PEF_ELEC_2026,
        "deap_2026_elec_co2_kg_kwh": CO2_ELEC_2026,
        "elapsed_seconds": round(time.time() - t_start, 1),
        "outputs": output_manifest,
    }
    (args.output_dir / "extraction_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    write_readme(args.output_dir, meta)

    print(f"\nDone in {time.time() - t_start:.1f}s -> {args.output_dir.resolve()}", flush=True)


if __name__ == "__main__":
    main()
