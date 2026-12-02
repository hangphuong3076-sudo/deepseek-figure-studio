# MS chemistry test fixtures

Downloaded unchanged on 2026-12-02 from the official MassBank-data repository.
These are test inputs only, not a searchable product library. No NIST/Wiley
library is bundled. Both source records explicitly declare `LICENSE: CC BY-SA`;
the records do not specify a licence version. Preserve that declaration and the
attribution when redistributing them; see [CC BY-SA](https://creativecommons.org/licenses/by-sa/).

Authors: Miyagawa H, Akimoto S, Yamasaki K, GL Sciences Inc.
Copyright: GL Sciences Inc. Record date: 2016.01.19, created 2012.08.03,
modified 2013.07.31. Instrument: Shimadzu GCMS-2010 Plus, EI-B.

| File / official source | Bytes | SHA-256 |
| --- | ---: | --- |
| [MSBNK-GL_Sciences_Inc-GLS00001.txt](https://raw.githubusercontent.com/MassBank/MassBank-data/main/GL_Sciences_Inc/MSBNK-GL_Sciences_Inc-GLS00001.txt) | 10437 | `e649cc9e50a65ebab8f1b76405f5e252aa059645079f3b8945b340e8abd16cac` |
| [MSBNK-GL_Sciences_Inc-GLS00002.txt](https://raw.githubusercontent.com/MassBank/MassBank-data/main/GL_Sciences_Inc/MSBNK-GL_Sciences_Inc-GLS00002.txt) | 10642 | `bccf7f227725def043309daefd587528c9aed1d36374916626eb3cf6a919fd00` |

GLS00001: alpha-MethylBenzylamine (n TMS), retention index 1051.
GLS00002: Sarcosine (2 TMS), retention index 1143.
These are derivatized GC-MS spectra: CH$FORMULA describes the parent compound,
not necessarily the detected derivative. The loader preserves this metadata;
do not use these formula fields as a molecular-ion reference without reviewing
`MS$FOCUSED_ION: DERIVATIVE_TYPE` and `COMMENT`.

The [MassBank record specification](https://github.com/MassBank/MassBank-documentation/blob/dev/MassBankRecordFormat.md)
describes the per-record licence field. Tests perturb the declared peak intensities
by a deterministic ±3% and verify retrieval from this two-record fixture.
