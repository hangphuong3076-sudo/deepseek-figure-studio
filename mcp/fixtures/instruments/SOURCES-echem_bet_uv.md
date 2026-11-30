# Samples — group echem_bet_uv (autolab_nova_ascii, micromeritics_text, uvvis_text)

All files below are committed (small, permissive licence), byte-identical to the
upstream raw file (downloaded from raw.githubusercontent.com; note the GitHub
contents API re-encodes UTF-16/cp1252 files, so it was not used for the final copies).

| Fixture | Upstream | Licence | SHA-256 |
| --- | --- | --- | --- |
| autolab_nova_ascii_julschleinitz_cv.txt | https://github.com/julschleinitz/Electrochemistry/blob/HEAD/Fit_Experimental_CSV/Examples_ECE/Che207%20Ni(BinapSQ)%20200mV%20s.txt | MIT | df17ae46060e9c48d73b31348d2b21a2c7139728bfb16e0221802ccac6aa3774 |
| autolab_nova_ascii_theher_lsv.txt | https://github.com/jm96ps/TheHER/blob/HEAD/sample_data/LSV_Mo2C_EF0_3(1)_exemple.txt | MIT | 7afa9ab573995e92926a34361a5d276d569f5abf9f35d5d71c1e72b411b5edb4 |
| autolab_nova_ascii_fisicoquimica_eis.txt | https://github.com/davidalejandromiranda/fisicoquimica/blob/HEAD/data/parRedox/EIS_fe+3_fe+2_phi_0.28.txt | MIT | 6d7c82a0c3f17f66387efd9246e294cc3ae333b42a38ba1682580063c0967f8a |
| micromeritics_text_gemini_cheminfo.txt (UTF-16LE) | https://github.com/cheminfo/isotherm-analysis/blob/HEAD/testFiles/GVM-BET-Gemini.VII.2390.v1.03.TXT | MIT | cc3fdd4096a74c8c6ac89740a09595886b4946fb32c733f5abb10ba5a2ab49e5 |
| micromeritics_text_cheminfo.csv (cp1252) | https://github.com/cheminfo/isotherm-analysis/blob/HEAD/testFiles/micrometrics.csv | MIT | 076aee248a80b636d71ccb5caef8464b2b00feef7c966f905287936c8e621e89 |
| micromeritics_text_greenh2.txt | https://github.com/Raphaella-Tamyres/FINAL_PROJECT_GREEN_HYDROGEN/blob/HEAD/BET/Pristine/Pristine.txt | MIT | 4dd43d688d58e571f38c608daf45cc1b0d14490324d66cc82a1d1a3c7a9ed769 |
| uvvis_text_cary50_wrighttools.csv | https://github.com/wright-group/WrightTools/blob/HEAD/WrightTools/datasets/Cary/CuPCtS_H2O_vis.csv | MIT | b79dc439ebb52bbd5d3db55e07ad1b487d97b0609f53dbbc05060d57aefcc0fd |
| uvvis_text_cary300_rgiessmann.csv | https://github.com/rgiessmann/lab-data-uv-vis-cary300/blob/HEAD/2024-05/2024-05-14-RTG4-air.csv | CC0-1.0 | 5353cbf9ae5f86f2053f98d5cdab247a3c34730638af3e1dea2c7b397f4e5de6 |
| uvvis_text_uvprobe_taucauto.txt | https://github.com/LiamWilbraham/taucauto/blob/HEAD/example/spectrum_1.txt | MIT | 68497a5a54a95c462b470095d77f4c0ff6239dd6d4655443eb18ffe598083b9c |
| uvvis_text_uvprobe_parafac.txt | https://github.com/RichardLaBrie/paRafac_correction/blob/HEAD/data/CDOM/08.Canon_100x.txt | MIT | 7eefddf3678f127cf5e1c544d1324254965ed57a161089c4308e085897903e1e |

Additional samples parsed manually during development, not committed (not needed / unclear licence):
- NOVA CV with 3 scans, MIT: davidalejandromiranda/fisicoquimica data/parRedox/CV_fe+3_fe+2_-0.3_0.8_OCP_0.280.txt (174 KB) → 3 blocks × 724 rows.
- NOVA CV with charge + External(1) columns, BSD-3: stfc/alc_eqcm tutorial/exercise-05/...Scan1.txt → 1312 rows.
- NOVA EIS, MIT: Ir1n-a/NyquistCircuitModeling.jl sample_data/"RC series 47" → 50 rows.
- NOVA EIS with comma delimiter, no licence: ECSHackWeek/ECSHackWeek_Dallas tutorials/data/eis/LFP_1_Pristine_25C.txt → 71 rows.
- Cary CSV without method report, CC-BY-4.0: Edinburgh-Chemistry-Teaching/Data-driven-chemistry Unit_09/data/Section2/PAO_in_Ethanol_D_3.csv → 601 rows.

Not used: impedance.py `exampleDataAutolab.txt` is actually a Scribner ZPlot "Z60W Data File", not a NOVA export.
SD-fitter (GPL-3) was not needed.
