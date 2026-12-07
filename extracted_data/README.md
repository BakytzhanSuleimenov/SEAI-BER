# Extracted SEAI BER Energy & Building Parameters (Caveat-Aware v2)

This directory contains aggregated energy consumption and building thermal/envelope parameters extracted from `BERPublicsearch.txt` (SEAI snapshot through **25 June 2026**, `1,416,995` raw records) via [`../extract_ber_data.py`](../extract_ber_data.py), incorporating official **SEAI**, **CSO**, and **peer-reviewed** caveats.

For full documentation of all database caveats (May 2026 scale switch, electricity PEF/CO₂ drift, Provisional ratings, 10-year expiry, DEAP default U-values, single-climate assumption, Energy Performance Gap, and CSO Census selection bias), see [`CAVEATS_AND_METHODOLOGY.md`](CAVEATS_AND_METHODOLOGY.md).

## Default Sample Regime (CSO-Aligned)
- **Included**: `Final` (completed new build) + `Existing` BERs (`1,376,211` unique dwellings, excluding `40,729` unbuilt design-stage `Provisional` BERs and `55` extreme corrupt BER/area outliers `> 2500` or `< -500 kWh/m²/yr`).
- **Retained**: Identical multi-unit development rows (verified as distinct physical dwellings in anonymized estates/apartments; sensitivity tested in Table `11`).

## Output Tables

| File | Grouping / Purpose | Cross-County Equal-Weighted Stats |
| :--- | :--- | :---: |
| `01_by_building_category_and_ber_band.csv` | Building Category (5) × Pre-2026 BER 15-Band (`A1`–`G`) | Yes |
| `02_by_dwelling_type_and_ber_band.csv` | Exact SEAI `DwellingTypeDescr` (11) × Pre-2026 BER 15-Band (`A1`–`G`) | Yes |
| `03_by_building_category_and_ber_grade.csv` | Building Category (5) × Pre-2026 Parent 7-Grade (`A`–`G`) | Yes |
| `03b_by_building_category_and_ber_2026_scale.csv` | Building Category (5) × **Post–24 May 2026 Official 8-Band Scale (`A0`–`G`)** (as-published BER) | Yes |
| `03c_by_building_category_and_ber_2026_pef_norm.csv` | Building Category (5) × **Post–24 May 2026 8-Band Scale (`A0`–`G`) using 2026 DEAP 4.3.1 PEF-normalized BER & CO₂** | Yes |
| `04_by_county_building_category_and_ber_band.csv` | Standardized Irish County (26) × Building Category × BER 15-Band | — |
| `05_by_county_dwelling_type_and_ber_band.csv` | Standardized Irish County (26) × Exact Dwelling Type (11) × BER 15-Band | — |
| `06_by_seai_region_building_category_and_ber_grade.csv` | Raw SEAI Region (55: Dublin 1–24, Cities, Counties) × Building Category × BER 7-Grade | — |
| `07_by_building_category_construction_era_and_ber_grade.csv` | Building Category × Construction Era (Part L milestones) × BER 7-Grade | Yes |
| `08_by_building_category_heating_system_and_ber_grade.csv` | Building Category × Space Heating System (splitting Heat Pumps vs Direct Electric) × BER 7-Grade | Yes |
| `09a_by_county_summary.csv` | Standardized Irish County (26) overall summary (incl. BER grade shares & expiry/default diagnostics) | — |
| `09b_by_seai_region_summary.csv` | Raw SEAI Region (55) overall summary | — |
| `10a_building_parameters_by_category.csv` | Building Category overall summary (all BER bands combined) | Yes |
| `10b_building_parameters_by_dwelling_type.csv` | Exact SEAI Dwelling Type (11) overall summary | Yes |
| `11_caveat_sensitivity_comparison.csv` | Quantitative sensitivity across 6 filtering regimes (CSO default, Valid ≤10yr only, Expired >10yr, Incl. Provisional, Excl. MultiDwellingMPRN, Excl. Exact Duplicates) | — |
| `12_cso_census_weighting_comparison.csv` | Raw unweighted BER stock shares vs **CSO Q3 2026 Table 9 (2022 Census-weighted national stock)** + Coyne & Denny (2021) Energy Performance Gap benchmarks | — |
| `data_dictionary.csv` | Complete column-by-column definitions, units, formulas, and caveat notes | — |
| `SEAI_BER_Extracted_Summary.xlsx` | Combined formatted 17-sheet Excel workbook containing all tables above | — |
| `extraction_metadata.json` | Audit log of loaded rows, cleaning counts, expiry cutoff, and table dimensions | — |

## Re-running with Custom Options

```bash
# Default CSO-aligned extraction (Final + Existing only) + Excel workbook
uv run --with openpyxl python extract_ber_data.py --excel

# Restrict strictly to currently valid BER certificates (<= 10 years old, 2016-2026)
uv run --with openpyxl python extract_ber_data.py --valid-only --excel --output-dir extracted_data_valid10yr

# Include unbuilt design-stage Provisional ratings
uv run python extract_ber_data.py --include-provisional --output-dir extracted_data_with_provisional
```
