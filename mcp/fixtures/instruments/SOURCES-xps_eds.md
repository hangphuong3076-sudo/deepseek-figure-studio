# Samples — group xps_eds (specs_sle, edax_spc, oxford_h5oina)

| File | Format | Source | License | Status |
| --- | --- | --- | --- | --- |
| `mcp/fixtures/instruments/edax_13834660_Fig1.spc` (20 994 B) | edax_spc | Zenodo 13834660 `Fig1_EDS_AlTiNbMoV_as-sintered.spc`, https://doi.org/10.5281/zenodo.13834660 | CC-BY-4.0 | committed earlier (shared README); reused |
| `docs/optimization/instruments/fixtures/xps_eds/edax_spc_13834660_Fig5.spc` | edax_spc | same record, `Fig5_EDS_AlTiNbZrTa_as-sintered.spc` | CC-BY-4.0 | ignored (second check; test skips if absent) |
| `docs/optimization/instruments/fixtures/xps_eds/edax_spc_13834660_Fig10.spc` | edax_spc | same record, `Fig10_EDS_AlTiNbMoCr_as-sintered.spc` | CC-BY-4.0 | ignored, not used by tests |
| `docs/optimization/instruments/fixtures/xps_eds/specs_sle_16086027_RRGV13_fresh.sle` (851 968 B) | specs_sle | Zenodo 16086027 `Raw Data Collection Ti3C2.zip` → `Figure 5/a/RRGV13 fresh.sle`, https://doi.org/10.5281/zenodo.16086027 | CC-BY-4.0 | ignored (>300 KB); test skips if absent |
| `docs/optimization/instruments/fixtures/xps_eds/specs_sle_16086027_RRGV13_fresh.vms` | VAMAS twin of the .sle | same zip, `Figure 5/a/RRGV13 fresh.vms` (Prodigy export) | CC-BY-4.0 | ignored; independent expected values |
| `docs/optimization/instruments/fixtures/xps_eds/h5oina_14854284_Site3.h5oina` (8.4 MB) | oxford_h5oina | Zenodo 14854284 `Meteorite2_Ripples Long Dwell Times Site 3.h5oina` | CC-BY-4.0 | ignored; electron image only (no EDS) |
| `docs/optimization/instruments/fixtures/xps_eds/h5oina_14854284_Site6Map3.h5oina` (41 MB) | oxford_h5oina | same record, `Project 1 Specimen 1 Site 6 Map Data 3.h5oina` | CC-BY-4.0 | ignored; EDS map with window integrals only, no stored spectra |
| `docs/optimization/instruments/fixtures/xps_eds/h5oina_14854284_Site12Map3.h5oina` (80 MB) | oxford_h5oina | same record, `Project 1 Specimen 1 Site 12 Map Data 3.h5oina` | CC-BY-4.0 | ignored; EBSD only |
| `docs/optimization/instruments/fixtures/xps_eds/h5oina_14854284_Spectrum20.msa.txt` | (EMSA text, AZtec export) | same record, `Spectrum 20.txt` | CC-BY-4.0 | ignored; not an h5oina file |

To re-fetch: `https://zenodo.org/api/records/<id>/files/<url-encoded name>/content`
(the 16086027 zip is 15 MB; extract only `Figure 5/a/RRGV13 fresh.*`).
