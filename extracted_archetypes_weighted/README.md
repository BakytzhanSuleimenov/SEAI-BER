# Weighted SEAI BER Extraction — Detached, Semi-Detached & Flats/Apartments (`A`, `B`, `C-D`, `E-F-G`)

Extracted directly from `BERPublicsearch.txt` (snapshot through **2026-06-25**) via [`../extract_archetypes_weighted.py`](../extract_archetypes_weighted.py), aligned with the Caveat-Aware v2 methodology (`Final + Existing` unique dwellings only; `40,729` unbuilt `Provisional` ratings excluded by default).

## Scope & Sample Counts
- **Detached** (`DwellingTypeDescr == "Detached house"`): **`424,594`** dwellings
- **Semi-Detached** (`DwellingTypeDescr == "Semi-detached house"`): **`363,689`** dwellings
- **Flats/Apartments** (`Mid-floor`, `Top-floor`, `Ground-floor`, `Maisonette`, `Apartment`): **`271,638`** dwellings
- **Total across 3 targeted archetypes**: **`1,059,921`** dwellings *(excludes Terraced houses, unspecified House, and Basement Dwelling)*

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
