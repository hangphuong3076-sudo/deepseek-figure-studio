# Samples — xrd_ftir group (bruker_raw, rigaku_rasx, bruker_opus)

| File | Format | Source | License | Status |
| --- | --- | --- | --- | --- |
| `bruker_1318499_Clinker.raw` | Bruker RAW4.00 (pre-existing fixture) | https://doi.org/10.5281/zenodo.1318499 (`Clinker_Nist_MoKalpha1.raw`) | CC-BY-4.0 | committed (already tracked) |
| `bruker_raw_5013537_cooling2.raw` | Bruker RAW1.01, 3 ranges | https://zenodo.org/records/5013537 (`cooling2_140-40c_60min.raw`), KNbO3 thermal evolution | CC0-1.0 | committed |
| `rigaku_rasx_18768870_V22138B.rasx` | Rigaku SmartLab RASX (Omega rocking curve) | https://zenodo.org/records/18768870, `data - Rocking.zip` → `V22138B_10nm_Rocking-mono_ML.rasx` | CC-BY-4.0 | committed |
| `bruker_opus_brukeropus.0` | Bruker OPUS (VERTEX 80V, AB/ScSm/ScRf/PhSm/IgSm/IgRf) | https://github.com/joshduran/brukeropus/blob/master/examples/file.0 (git blob 6deaae3d…) | MIT (Copyright (c) Josh Duran; MIT license text at https://github.com/joshduran/brukeropus/blob/master/LICENSE) | committed |

Verified but not committed (downloaded to a temp dir only):
- Zenodo 19239317 `2_12a.raw` (RAW4.00, CC-BY-4.0): 3083 points, 3.0001 → 62.99339°, first 669, last 1814, Cu.
- Zenodo 5013537 `start_19-60deg_60min.raw` (RAW1.01, CC0): 2514 points, 19.0 → 60.0026°, first 1582, last 271.
- Zenodo 18768870 `V22138B_10nm_Rocking-mono_ML.txt` (vendor text twin, cps) used to establish expected RASX values.

Expected-value provenance: see the docstring of `mcp/test_instruments_xrd_ftir.py` (struct inspection, vendor text twin,
brukeropus 1.4.3 in a throwaway venv). No reader output was snapshotted.
