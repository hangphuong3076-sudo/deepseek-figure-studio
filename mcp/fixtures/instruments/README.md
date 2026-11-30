# Instrument reader public fixtures

These small public samples are test inputs only. Test expectations come from raw text/XML/binary inspection, contest expected shapes, or an independent parser; they are not snapshots of the bundled readers' output. The public `.wdf` file is mislabeled and tests ensure it is rejected.

| Fixture | Format | Source | License |
|---|---|---|---|
| `autosorb_18850109.txt` | Quantachrome ASiQwin text | https://doi.org/10.5281/zenodo.18850109 | CC-BY-4.0 |
| `biologic_7245929.mpt` | BioLogic EC-Lab MPT | https://doi.org/10.5281/zenodo.7245929 | CC0-1.0 |
| `gamry_7245929.DTA` | Gamry DTA | https://doi.org/10.5281/zenodo.7245929 | CC0-1.0 |
| `chi_impedance_mit.txt` | CH Instruments impedance text | https://github.com/ECSHackWeek/impedance.py/tree/main/ | MIT |
| `netzsch_4958743.txt` | NETZSCH Proteus text | https://doi.org/10.5281/zenodo.4958743 | CC0-1.0 |
| `neware_14205654.ndax` | Neware NDAX/NDC | https://doi.org/10.5281/zenodo.14205654 | CC-BY-4.0 |
| `renishaw_4060237_mislabeled.wdf` | Mislabelled sample; header says Windsond, not WDF | https://doi.org/10.5281/zenodo.4060237 | CC-BY-4.0 |
| `nicolet_10885924.SPA` | Nicolet OMNIC SPA (detection only) | https://doi.org/10.5281/zenodo.10885924 | CC-BY-4.0 |
| `jcamp_lancashire.jdx` | JCAMP-DX IR (detection only) | https://github.com/nzhagen/jcamp/blob/master/data/Robert_J_Lancashire_test_data/compound.jdx | MIT |
| `vamas_4899130_3rd.vms` | VAMAS XPS | https://doi.org/10.5281/zenodo.4899130 | CC-BY-4.0 |
| `brml_10891027_Pentalofos.brml` | Bruker BRML | https://doi.org/10.5281/zenodo.10891027 | CC-BY-4.0 |
| `bruker_1318499_Clinker.raw` | Bruker RAW | https://doi.org/10.5281/zenodo.1318499 | CC-BY-4.0 |
| `rigaku_17575248_Gyp-AFS-Coated.ras` | Rigaku RAS | https://doi.org/10.5281/zenodo.17575248 | CC-BY-4.0 |
| `xrdml_1291900_Cu_calcite.xrdml` | PANalytical XRDML | https://doi.org/10.5281/zenodo.1291900 | CC-BY-4.0 |
| `edax_13834660_Fig1.spc` | EDAX SPC | https://doi.org/10.5281/zenodo.13834660 | CC-BY-4.0 |
| `emsa_4986420_JRCNM62001a.msa` | EMSA/MAS EDS | https://doi.org/10.5281/zenodo.4986420 | CC-BY-4.0 |
| `biologic_15747202_110MG09_C02.mpr` | BioLogic MPR | https://doi.org/10.5281/zenodo.15747202 | CC-BY-4.0 |
| `thermo_avantage_1436_Interior.xlsx` | Thermo Avantage multi-region XPS export | https://researchdata.bath.ac.uk/1436/ | CC-BY-4.0 |

The 3 MiB Neware CSV fixture is kept under the ignored `docs/optimization/instruments/fixtures/` directory to avoid adding a large data file to the repository. Its public source is https://zenodo.org/api/records/21631502/files/SINTEF__SLPBA842124HV__20241023__Rate__25degC__Neware__TimeBug.csv/content (CC-BY-4.0).
The Landt CSV, ANDI-CDF, Micromeritics XLS, AIF, HORIBA LabSpec and PHI SPE examples, a valid Renishaw WDF spectrum, and a Nicolet SPA/CSV comparison pair are also kept in that ignored directory; wave-specific provenance is recorded in the source notes below.

Appended (extra readers pass): the SPA and JCAMP-DX fixtures above are now parsed by `nicolet_spa` and `jcamp_dx` readers (see `mcp/test_instruments_extra.py`).

| Fixture | Format | Source | License |
|---|---|---|---|
| `chi_cv_ecat_mit.txt` | CH Instruments CHI660D Cyclic Voltammetry text export | https://github.com/ljelissiry/eCAT/blob/master/examples/data/fe_phoh_cv/MeCN_Ar_0.1MTBAPF6_-1.2_to_1V_100mVs.txt | MIT (repository LICENSE, © 2026 Luke Elissiry) |

The 720 KB CHI660D Amperometric i-t sample from the same MIT repository (`examples/data/chrono_ca/CO2_0.1MKCl_Fe-2imm_-0.95VvsAgAgCl_60min_cpe_0.6516C.txt`) is kept as ignored `docs/optimization/instruments/fixtures/chi_it_ecat_mit.txt`.

## Source and license notes

Full provenance and licensing notes are maintained separately:

- [XRD and FTIR readers](SOURCES-xrd_ftir.md)
- [XPS and EDS readers](SOURCES-xps_eds.md)
- [Electrochemistry, BET, and UV-Vis readers](SOURCES-echem_bet_uv.md)
- [Thermal analysis and GC-MS readers](SOURCES-thermal_gcms.md)
