# SEAI National BER Research Tool Database — Caveats, Limitations & Mitigations

This document catalogues the official **SEAI**, **CSO**, and **peer-reviewed research** caveats of the SEAI Domestic BER Public Search database (`BERPublicsearch.txt`, snapshot through **25 June 2026**, `1,416,995` records), quantifies each caveat empirically on this file, and explains how [`../extract_ber_data.py`](../extract_ber_data.py) accounts for them.

---

## 1. Structural & Regulatory Caveats

### 1.1 May 24, 2026 BER Scale Overhaul (15-Band → 8-Band `A0`–`G` with Changed D–G Cutoffs)
- **Official Source**: CSO *Domestic Building Energy Ratings Q2/Q3 2026 Background Notes*; SEAI *DEAP Guide v4.3.1*.
- **What Changed**: On **24 May 2026** (transposing the 2024 EU EPBD Recast), Ireland replaced the 15-grade scale (`A1`–`G`) with an **8-grade scale (`A0, A, B, C, D, E, F, G`)**:
  - **Pre–24 May 2026 (15-band)**: `A1 ≤ 25`, `A2 ≤ 50`, `A3 ≤ 75`, `B1 ≤ 100`, `B2 ≤ 125`, `B3 ≤ 150`, `C1 ≤ 175`, `C2 ≤ 200`, `C3 ≤ 225`, `D1 ≤ 260`, `D2 ≤ 300`, `E1 ≤ 340`, `E2 ≤ 380`, `F ≤ 450`, `G > 450`.
  - **Post–24 May 2026 (8-band)**: **`A0 ≤ 42` AND Zero Emission Building (`CO₂ ≤ 5 kg/m²/yr`, zero on-site fossil fuel, grid-signal capable)**, `A ≤ 75`, `B ≤ 150`, `C ≤ 225`, **`D ≤ 275`**, **`E ≤ 325`**, **`F ≤ 375`**, **`G > 375`**.
  - Certificates issued before 24 May 2026 remain valid for 10 years with their old labels, so `BERPublicsearch.txt` contains a **mixed schema** (`20,451` records assessed on/after 24 May 2026 — including `19,019` carrying distinct post–24 May 2026 `A0, A, B, C, D, E` labels — alongside ~1.396M pre–24 May 2026 certificates; `D/E/F/G` thresholds are **incompatible** across the two scales).
- **How Accounted For**:
  - Tables `01`, `02`, `03` standardize all dwellings onto the pre–24 May 2026 15-band / 7-grade scale (for continuity with existing Irish literature and the `B2` retrofit target).
  - Tables **`03b_by_building_category_and_ber_2026_scale.csv`** and **`03c_by_building_category_and_ber_2026_pef_norm.csv`** classify every dwelling onto the **new official post–24 May 2026 8-band `A0`–`G` scale** (applying ZEB `A0` criteria and `D≤275 / E≤325 / F≤375 / G>375` thresholds).

### 1.2 Historical Electricity Primary Energy Factor (PEF) & CO₂ Drift (2008–2026)
- **Official Source**: SEAI *DEAP Guide v4.3.1 (Table 12.1)* & *DEAP Guidance Document (Table 24)*.
- **Caveat**: SEAI periodically lowers the DEAP electricity PEF and CO₂ emission factor as Ireland adds wind/renewables, **without retroactively recalculating published BERs**:
  - `2008–2011`: PEF = **2.70**, CO₂ = **0.643** kg/kWh
  - `2012–2016`: PEF = **2.58 → 2.45 → 2.37 → 2.19**, CO₂ = **0.556 → 0.473**
  - `2017–2022`: PEF = **2.08**, CO₂ = **0.409**
  - `2023–May 2026`: PEF = **1.75**, CO₂ = **0.224**
  - `May 24, 2026+ (DEAP 4.3.1)`: PEF = **1.50**, CO₂ = **0.1685**
  - Consequently, an **identical** electrically heated apartment drops nearly **two full BER bands** purely from assessment date (observed in direct-electric stock: mean BER `381.4` in 2009–12 vs `202.7` in 2025–26; mean CO₂ `90.4` vs `28.4 kg/m²/yr`). Additionally, some 2008–2009 assessments contain mixed internal factors (`2.70` lighting vs `2.08` space/water).
- **How Accounted For**:
  - **Delivered Energy (`kWh/m²/yr` and `kWh/yr`)** is reported in every table — it is **completely immune** to grid PEF drift.
  - Every table ALSO reports **`ber_norm2026_mean_kwh_m2_yr`** and **`co2_norm2026_mean_kg_m2_yr`**, re-evaluating all electrical end-uses (`PE/DE ≥ 1.45`, strictly above the max non-electric PEF of `1.34`) and on-site PV/wind production at **DEAP 4.3.1 (2026) factors (`1.50` PEF, `0.1685 kgCO₂/kWh`)**, alongside `elec_pef_assessment_mean`.

### 1.3 Design-Stage `Provisional` BERs (Unbuilt Off-the-Plans Dwellings)
- **Official Source**: CSO *Domestic BER Background Notes* (CSO analyzes **Final + Existing only**).
- **Empirical Audit**: `40,729` records (**2.87%**) are `Provisional` — concentrated heavily in `A2`/`A3` (10–15% of A2 stock, 44–75% of unspecified House/Basement A bands). These represent unbuilt design plans that may differ from as-built dwellings or later be superseded by a `Final` BER.
- **How Accounted For**: **Excluded by default** (yielding `1,376,211` clean Final + Existing unique dwellings after removing `55` extreme corrupt BER/area outliers, matching CSO's Q2 2026 unique-dwelling count of ~1.37M). Quantified in `11_caveat_sensitivity_comparison.csv`; opt back in via `--include-provisional`.

### 1.4 Expired Certificates (> 10 Years Old) & Unrecorded Post-BER Retrofits
- **Official Source**: S.I. No. 243/2012; CSO *Background Notes*.
- **Empirical Audit**: BER certificates expire after **10 years** (and become invalid upon material upgrades, though self-funded retrofits without SEAI grants rarely trigger a reassessment). In this snapshot (latest date `2026-06-25`), **`403,614` Final + Existing records (29.33%) are expired (>10 years old)** (`411,234` = `29.02%` across all non-outlier rows including Provisional), with a dramatically higher mean BER (**`264.90`** vs **`180.94`** for the `972,597` valid ≤10-yr certificates; Apartments: `264.40` expired vs `158.09` valid).
- **How Accounted For**: Every table reports `expired_over_10yr_pct` and `assessment_year_median`. Table `11_caveat_sensitivity_comparison.csv` explicitly compares all Final+Existing vs valid-only (≤10 yr) vs expired (>10 yr), and `--valid-only` filters the entire pipeline to valid certificates.

---

## 2. Building Physics & Modelling Caveats

### 2.1 Theoretical Asset Rating, Single National Climate & Excluded Plug Loads
- **Official Source**: SEAI *DEAP Guide v4.3.1* (`General Principles`, `Heating Systems`, `Total Energy Use`); CSO *Background Notes*.
- **Caveats**:
  1. **Not metered energy**: DEAP models a standardized notional family (heating 07:00–09:00 & 17:00–23:00 Oct–May, 21 °C living area / 18 °C rest of dwelling, 56 hrs/week).
  2. **Single national climate**: DEAP explicitly uses **one weather station (Dublin Airport reference: 9.9 °C annual mean, 7.6 °C Oct–May mean)** for all 26 counties (*"A given dwelling specification will yield the same result in all parts of Ireland... independent of dwelling location"*). Therefore, county differences in BER or delivered energy reflect **building stock differences** (age, size, U-values, fuel mix, dwelling mix) — **NOT colder weather in Donegal/Leitrim vs Cork/Kerry**.
  3. **Appliances & cooking excluded**: BER and Delivered Energy cover **only regulated loads** (space heating, DHW, fixed lighting, pumps/fans, fixed cooling). Cooking, refrigeration, laundry, electronics, and EV charging are **not included**.

### 2.2 The Energy Performance Gap — Prebound & Rebound Effects
- **Peer-Reviewed Sources**: Coyne & Denny (2021, *Energy Efficiency* 14:57, n = 9,923 Irish homes); Meles et al. / ESRI WP749 (2022/2023); SEAI Project REDUCE (2023–2026).
- **Empirical Irish Findings**:
  - Actual metered whole-home energy averages **~17% below** DEAP theoretical predictions overall.
  - **Prebound effect (inefficient E/F/G stock)**: Actual energy use is **15% to 56% LOWER** than DEAP predicts (under-heating, partial-room heating, lower setpoints, pessimistic DEAP defaults). Do **not** assume a DEAP G-rated detached mean of ~51,000 kWh/yr equals actual household fuel bills.
  - **Rebound / surplus (efficient A/B stock)**: Actual energy use is **39% to 54% HIGHER** than DEAP predicts (higher indoor temperatures, longer heating hours, comfort take-back).
  - Post-retrofit empirical realization in Ireland typically captures only **~1/3 to 1/2** of theoretical DEAP savings (ESRI / Central Bank of Ireland retrofit studies).

### 2.3 Conservative / Pessimistic DEAP Default U-Values & Thermal Bridging
- **Peer-Reviewed Sources**: Ahern & Norton (2016, 2020, 2026, TU Dublin); SEAI *DEAP Guide v4.3.1 (Table 2.21 / Table S3)*.
- **Empirical Audit**: When assessors lack documentary evidence of insulation, DEAP forces conservative age-band defaults:
  - `ThermalBridgingFactor == 0.15` W/m²K (default): **`89.9%`** of all dwellings (`0.08` ACD default = `8.6%`).
  - `UvalueDoor == 3.00` W/m²K (default): **`47.8%`** of all exposed doors.
  - `UValueWall` spikes sharply at exact Table S3/2.21 defaults (`0.55` = 11.3%, `0.37` = 9.3%, `0.60` = 4.6%, `0.27` = 3.9%, `2.10` = 3.4%).
  - `UValueRoof` spikes at exact defaults (`0.40`, `0.25`, `0.16`, `2.30`), and `UValueWindow` at (`2.20`, `2.80`, `3.10`, `2.70`).
  - Ahern & Norton showed default U-values systematically overstate heat loss in older Irish homes and create multi-modal non-parametric distributions (hence **both mean AND median** should always be inspected!).
- **How Accounted For**:
  - Non-exposed elements (`Area == 0`, `UValue == 0.00`, e.g., ~147k non-top-floor apartment roofs and ~161k non-ground-floor apartment floors) are masked to `NaN` before averaging.
  - Every table reports **mean AND median** U-values PLUS **non-default U-value means** (`u_wall_nondefault_mean_w_m2k`, `u_roof_nondefault_mean_w_m2k`, `u_door_nondefault_mean_w_m2k`) and exact DEAP default shares (`pct_wall_on_deap_default`, `pct_roof_on_deap_default`, `pct_door_default_3_0`, `pct_tb_default_0_15`).

---

## 3. Sampling, Anonymisation & Schema Quirks

### 3.1 Incomplete Stock Coverage & Self-Selection Bias (~65–72% of Irish Homes)
- **Official Source**: CSO *Domestic BER Q3 2026 Background Notes (Table 9)*.
- **Caveat**: A BER is legally mandatory only on new build (post-2007), sale/letting (post-2009), or SEAI grant retrofit. Long-term owner-occupied pre-1970 houses and exempt protected structures are systematically underrepresented, while 100% of post-2019 new builds appear.
- **Measured Bias (`12_cso_census_weighting_comparison.csv`)**: Unweighted Final+Existing BER overstates A0/A shares nationally by **+2.6 pp** relative to CSO's 2022 Census-weighted national stock (**18.6%** unweighted vs **16.0%** Census-weighted overall; Semi-detached `+3.7 pp`, Terraced `+3.3 pp`, Apartment `+2.8 pp`, Detached `+2.2 pp` [14.2% vs 12.0%]), and understates G-rated Detached houses (`7.7%` vs `9.0%`).

### 3.2 Exact Duplicate Rows (`~30.6k–49k`) Are Distinct Multi-Unit Homes — Do NOT Blindly Deduplicate
- **Empirical Audit**: Because SEAI strips MPRNs and addresses for GDPR (while retaining only the **most recent** BER per MPRN — verified since Final+Existing count `1,376,211` matches CSO's `1.37M` unique dwellings), identical units in modern estates/apartment blocks appear as identical rows (`58%` Final new-builds, median construction year **`2020`** vs `1997` for non-duplicates; predominantly Semi-detached, Mid-terrace, and Mid-floor apartments). Blindly running `drop_duplicates()` removes `42,151` Final+Existing units and biases A0/A share downward (`18.58% → 17.12%`, quantified in `11_caveat_sensitivity_comparison.csv`).

### 3.3 `MultiDwellingMPRN`, Small Area Anonymisation (`SA_Code`) & Schema Traps
- **`MultiDwellingMPRN == YES`**: `10,341` clean-outlier records (`0.73%`; `10,256` Final+Existing) share an electricity meter with another dwelling (typically older subdivided houses / granny flats; median TFA `73.0 m²`, mean BER **`316.1`**). Tracked via `multi_dwelling_mprn_pct` and sensitivity-tested in Table `11`.
- **`SA_Code` Redaction & Probabilistic Error**: `SA_Code` is redacted in **25.83%** of records (`74.17%` populated), and **5.22%** (`73,940` rows) have `prob_smarea_error_0corr > 0.05`. County-level aggregations avoid this small-area assignment noise.
- **Unescaped Quotes in TSV**: Standard CSV parsers drop `1,627–34,856` rows; parsed with `csv.QUOTE_NONE` (0 rows dropped).
- **Blank `TotalDeliveredEnergy` (65.8% missing)**: Reconstructed from the 6 delivered components (100.00% exact match where reported), excluding ~2.8% unreported communal-heating rows where `PrimaryEnergyMainSpace` is null.
- **Misleading Column Names**:
  - `GroundFloorArea(sq m)` = **Total Treated Floor Area across all storeys** (not ground floor only; `FloorArea` is exposed ground floor area).
  - `ElectricityConsumption` = **Solar water heating pump electricity only** (75 kWh/yr default), NOT household electricity.
  - `InsulationThickness` / `InsulationType` = **Hot water storage cylinder insulation**, NOT wall/roof insulation.
  - `PermeabilityTestResult` = `0` when untested (`PermeabilityTest == NO`), and in DEAP units of `ACH = q50 / 20` when tested.
