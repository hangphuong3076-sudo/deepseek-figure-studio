# Thermal / GC-MS reader samples

| Format | File | Source | License | Placement |
| --- | --- | --- | --- | --- |
| `ta_trios_text` | `ta_trios_text_chm343_indium.txt` | [CHM343/Calorimetry, Indium DSC text export](https://raw.githubusercontent.com/CHM343/Calorimetry/main/Data/2024_09_17_Indium_DSC.txt) | Repository license not verified | `docs/optimization/instruments/fixtures/` (ignored; 645,510 bytes) |
| `netzsch_ngb` | `MultipleData Onset and Peaks.ngb-taa` in `DSC curves.zip` | [Zenodo record 19471500](https://zenodo.org/records/19471500), `DSC curves.zip` | CC-BY-4.0 | Inspected in `%TEMP%`; not copied into repo |
| `agilent_chemstation_d` | `yellow.D/data.ms` | [evanyeyeye/rainbow test fixture](https://github.com/evanyeyeye/rainbow/tree/main/tests/inputs/yellow.D) | Fixture has no separate license; repository code is LGPL-3.0 | `docs/optimization/instruments/fixtures/` (ignored; 847,212 bytes; data only, no code copied) |
| `mettler_stare_text` | `MettlerToledo_example_file.txt` | [MyonicS/pyTGA example data](https://github.com/MyonicS/pyTGA/tree/main/example_data/manufacturers) | MIT repository license | `docs/optimization/instruments/fixtures/` (ignored; 1,925,652 bytes) |

The NGB file is an analysis export (`.ngb-taa`), not independently established as a raw measurement stream; no channel extraction is claimed. The STARe sample's source copy contains replacement characters in the temperature-unit marker; the reader preserves that marker rather than normalizing it to °C.
