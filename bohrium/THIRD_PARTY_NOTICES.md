# Third-party notices

DeepSeek Figure Studio is distributed under the MIT License in `LICENSE`.
Runtime dependency versions are locked in `uv.lock`; license identifiers below
are taken from the installed wheel metadata and license files.

| Component | License |
|---|---|
| Pillow 11.3.0 | MIT-CMU |
| openpyxl 3.1.5 | MIT |
| et-xmlfile 2.0.0 | MIT |
| xlrd 2.0.2 | BSD-3-Clause |
| NumPy 2.5.5 | BSD-3-Clause |
| SciPy 1.18.1 | BSD-3-Clause |
| vamas 0.2.0 | BSD-3-Clause |
| renishawWiRE 0.1.16 | MIT |
| pywebview 5.4 | BSD-3-Clause |
| proxy-tools 0.1.0 | MIT |
| bottle 0.13.4 | MIT |
| pythonnet 3.2.1 | MIT |
| clr-loader 0.3.1 | MIT |
| cffi 2.1.1 | MIT-0 |
| pycparser 3.12 | BSD-3-Clause |
| typing-extensions 4.16.0 | PSF-2.0 |
| svg2pdf-py 1.1.0 | MIT |
| typst/svg2pdf and usvg used by svg2pdf-py | Apache-2.0 and MIT |
| pypdfium2 5.15.2 | BSD-3-Clause and Apache-2.0 |
| PDFium / pdfium-binaries shipped with pypdfium2 | BSD-3-Clause |
| pypdfium2 bundled dependencies | Abseil and Highway (Apache-2.0); agg23 (MIT); Dragonbox (Apache-2.0 with LLVM exception / Boost-1.0); fast_float (MIT); FreeType (FreeType License); HarfBuzz (MIT); ICU (Unicode License v3); LCMS (MIT); libjpeg-turbo (IJG / BSD-style); OpenJPEG (BSD-2-Clause); libpng (libpng license); libtiff (BSD-style); simdutf (Apache-2.0 / MIT); zlib (zlib); Brotli and musl (MIT); libyuv and Catapult (BSD-3-Clause); cpu_features (Apache-2.0); LLVM libc++ and libunwind (Apache-2.0 with LLVM exception); plus V8/XFA, bigint, fdlibm, fp16, inspector_protocol and Strongtalk notices, including the wheel's CC-BY-4.0 notice. |
| Node.js | MIT (future bundled runtime; Node.js is currently supplied by the host system and is not bundled). |

The installed pypdfium2 wheel includes `licenses/BUILD_LICENSES/` and
`licenses/LICENSES/` with the full notices and license texts for PDFium and
its bundled dependencies. The svg2pdf-py wheel includes its MIT license; its
upstream Rust SVG/PDF components retain their Apache-2.0/MIT licenses.

## Bundled MassBank EI subset

`presets/libraries/massbank-ei-open.msp` and `presets/libraries/massbank-ei.msp`
are derived from the open MassBank data release 2026.11 (https://massbank.eu).
The selected records keep their original MassBank accession (`DB#`), peak
list, and per-record `License` field; `Source_URL` and `Library` metadata are
added. License counts and attribution are recorded in
`presets/libraries/manifest.json` and `presets/libraries/MASSBANK_NOTICE.md`.
The data is licensed separately from the plugin's MIT license; the full EI
subset includes CC BY-NC-SA 4.0 records and is restricted to non-commercial
use. MassBank is not NIST or Wiley, and the bundled search returns similarity
candidates only, not identification probability or NIST Match Factor/SI.
