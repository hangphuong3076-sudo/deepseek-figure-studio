# MassBank data notice (bundled EI subset)

This plugin bundles an EI subset derived from the open MassBank data release
**MassBank 2026.11**, retrieved on 2026-12-24.

- MassBank homepage: <https://massbank.eu/MassBank/>
- Data repository: <https://github.com/MassBank/MassBank-data>
- Release 2026.11: <https://github.com/MassBank/MassBank-data/releases/tag/2026.11>
- Record page: `https://massbank.eu/MassBank/RecordDisplay?id=<DB#>`
- MassBank paper: *MassBank: an open and FAIR mass spectral data resource*,
  <https://pmc.ncbi.nlm.nih.gov/articles/PMC12807615/>
- Earlier MassBank paper: Horai et al., *J. Mass Spectrom.* 45 (2010) 703–714,
  doi:10.1002/jms.1777

## What is included

Only records with `Spectrum_type: MS` and `Instrument_type` containing `EI`
were selected from the official `MassBank_NISTformat.msp` release asset
(SHA-256 `436efa9197ba7e255f6da0822fe2172f47422c3529d63df5afc607cdb012d236`).
Licenses were joined from the official `MassBank.json` release asset
(SHA-256 `293e4738173558c3c344b7eb9ecb05187ada8e99922c65d216060f7b981e472d`).
Peak values and names were not modified. Three metadata lines were added to
each selected record: `License`, `Source_URL`, and `Library`.

| Library | Records | Peaks | Licenses | Intended use |
|---|---:|---:|---|---|
| `massbank-ei-open.msp` | 1,964 | 319,337 | CC BY 4.0 (799), CC BY-SA 4.0 (1,165) | Default built-in library; redistribution-compatible with attribution and share-alike compliance |
| `massbank-ei.msp` | 13,584 | 836,617 | CC BY 4.0 (799), CC BY-SA 4.0 (1,165), CC BY-NC-SA 4.0 (11,620) | Optional full EI subset; **contains non-commercial records** |

License URLs are preserved verbatim in each record's `License` field. The
bundled files and the derived database remain under the licenses of their
respective records; the plugin's MIT license does not replace those data
licenses. In particular:

- CC BY 4.0: attribution required.
- CC BY-SA 4.0: attribution and share-alike; the adapted selection is
  redistributed under CC BY-SA 4.0.
- CC BY-NC-SA 4.0: attribution, non-commercial use only, share-alike. The
  `massbank-ei.msp` file is provided only as an optional non-commercial
  convenience; users are responsible for checking that their use qualifies.

## Attribution

MassBank is a community-curated open spectral library. Records are
contributed by many institutions (including, in these EI selections, Osaka
University, MSSJ, Kazusa, NILU, RIKEN, GL Sciences, Empa Air Pollution, the
University of Tokyo Faculty of Engineering, Nihon University, and others).
Each record keeps its original MassBank accession (`DB#`) and can be inspected
at `https://massbank.eu/MassBank/RecordDisplay?id=<DB#>` (also added as
`Source_URL`).

## Limitations

- This is an EI subset of MassBank, not the full MassBank collection and not
  NIST/Wiley. Coverage is limited to compounds present in these records.
- Library search returns similarity candidates on a 0–1 scale; it is not an
  identification probability, not NIST Match Factor / SI, and not a substitute
  for retention-index, authentic-standard, or instrument-condition checks.
- The selection was filtered by metadata (`Spectrum_type`, instrument type,
  license). Users should verify ionization energy, instrument type, and
  suitability for their own method.
