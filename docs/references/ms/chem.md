# Chemistry provenance and implemented conventions

Verified 2026-12-02. Numerical tables below are factual values; short quotations
identify the exact sections used. No third-party algorithm source code was copied.

## Atomic data and constants

1. [NIST Atomic Weights and Isotopic Compositions](https://www.nist.gov/pml/atomic-weights-and-isotopic-compositions-relative-atomic-masses),
   Coursey, Schwab, Tsai and Dragoset. Database last update **January 2015**;
   relative masses from AME2012, representative isotope compositions from
   Berglund & Wieser 2009, atomic-weight context from IUPAC 2013.
   This is deliberately a versioned NIST table, not a claim to use AME2020.
   Exact version excerpt: “Last update: January 2015”.
   [Complete linearized table used](https://physics.nist.gov/cgi-bin/Compositions/stand_alone.pl?all=all&ascii=ascii2&ele=&isotype=some).
   Public-domain NIST factual data; no NIST spectral library was downloaded.
   The JSON records URL, retrieval date, source response SHA-256 and version.

   Hand checks against the displayed source rows (masses in u):

   | Isotope | Mass | Natural abundance |
   | --- | ---: | ---: |
   | 1H | 1.00782503223 | 0.999885 |
   | 2H | 2.01410177812 | 0.000115 |
   | 13C | 13.00335483507 | 0.0107 |
   | 18O | 17.99915961286 | 0.00205 |
   | 37Cl | 36.965902602 | 0.2424 |
   | 81Br | 80.9162897 | 0.4931 |
   | 56Fe | 55.93493633 | 0.91754 |
   | 208Pb | 207.9766525 | 0.524 |

   For example, [the independent chlorine page](https://physics.nist.gov/cgi-bin/Compositions/stand_alone.pl?ascii=ascii2&ele=Cl&isotype=some)
   displays the 35Cl/37Cl values used for the analytic pattern tests.
   Quoted uncertainties in parentheses are removed for numerical calculation;
   no uncertainty propagation is claimed. Natural abundances are normalized per
   element at evaluation time (table rounding only), not fitted to a sample.
   NIST's listed 3H has zero natural abundance but remains available as `[3H]`.

   Reproduction procedure (no generator is included in the product): download
   the linearized HTML with a normal browser User-Agent, strip HTML tags, HTML
   unescape, split at `Atomic Number =`, read the five named fields, strip mass/
   abundance uncertainty suffixes, map D/T symbols to H mass numbers 2/3, keep
   the 53 requested element symbols and all their listed isotope rows. Empty
   abundances become zero. Do not let whitespace matching cross an empty field's
   newline. Compare the sample above and verify element abundance sums before
   writing `presets/ms_isotopes.json`. The original response is saved with the
   external worker report for audit.

2. [NIST complete CODATA constants table](https://physics.nist.gov/cuu/Constants/Table/allascii.txt),
   **2022 adjustment**, row `electron mass in u`:
   `5.485 799 090 441 e-4`, uncertainty `0.000 000 000 097 e-4 u`.
   Stored value **0.0005485799090441 u**, uncertainty **9.7e-15 u**.
   No other dimensional CODATA constant is needed by this implementation.

3. Published compound references: PubChem PUG REST fields `MolecularFormula`
   and `MonoisotopicMass`, fetched directly as JSON:
   [glucose CID5793](https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/cid/5793/property/MolecularFormula,MonoisotopicMass/JSON),
   [caffeine CID2519](https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/cid/2519/property/MolecularFormula,MonoisotopicMass/JSON),
   [dichloromethane CID6344](https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/cid/6344/property/MolecularFormula,MonoisotopicMass/JSON).
   Exact returned values: C6H12O6 **180.06338810**, C8H10N4O2
   **194.08037557**, CH2Cl2 **83.9533555**. The latter differs from the NIST
   atomic sum **83.95335542846** by 7.154e-8 Da (~0.000852 ppm); tests use
   1e-7 Da agreement, not exact equality between different table evaluations.
   The browser compound page challenged automated access, but these primary
   JSON endpoints were successfully fetched and saved with the worker report.

## Adducts, mass convention and isotope patterns

4. [Waters WKB67428, common ESI adducts](https://support.waters.com/KB_Chem/Other/WKB67428_What_are_common_adducts_in_ESI_Mass_Spectrometry),
   table of positive/negative adduct species. Species used include M+H, M+Na,
   M+K, M+NH4, M−H2O+H, 2M+H, 2M+Na, M+H2O+H, M+CH3CN+H, M−H,
   2M−H, M+Cl, M+Br, M+HCOO and M+CH3COO. **Only species definitions
   are used**: the page's rounded shifts sum neutral atoms and omit electron
   bookkeeping. This implementation computes each shift from the isotope table
   and the signed electron term. Multiple protonation/deprotonation and EI M+•
   follow mass/charge conservation, not a separately measured adduct mass.

   Convention: `m/z = (sum(neutral isotope atom masses) − z*me)/abs(z)`.
   Protonation adds a neutral 1H mass and removes one electron; deprotonation
   removes neutral 1H and adds one electron. The equivalent protonation shift
   here is **1.007276452320956 Da**. Ignoring ionization/binding-energy mass
   contributions is a stated systematic approximation, not numerical noise.
   Adduct atoms have natural abundances; lost atoms are removed before
   convolution. Explicitly labelled atoms are not silently exchanged during
   neutral loss. Monoisotopic mass uses the **most abundant isotope of each
   element**, which may differ from the lowest-mass peak (Li, B, Fe, etc.).

   Pattern calculations use independent isotope probabilities from item 1.
   Polynomial convolution groups by integer mass-number sum and propagates
   exact-mass first moments, yielding probability-weighted cluster centroids.
   Fine structure uses per-element multinomial enumeration followed by sparse
   probability convolution; grouping uses an explicit FWHM-span criterion.
   These are independently implemented probability identities, not copied code.
   Glucose, CH2Cl2 and CH3Br reference patterns are **analytically derived from
   NIST abundances**, not falsely described as measured spectra. Tests separately
   convolve binomial/multinomial polynomials with hard-coded source abundances.

## Formula rules

5. Kind & Fiehn (2007), [Seven Golden Rules](https://doi.org/10.1186/1471-2105-8-105),
   BMC Bioinformatics **8:105**. Full primary text opened via Springer and the
   Europe PMC [full-text XML](https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1851972/fullTextXML);
   Tables 2 and 3 were directly extracted and checked. Excerpt: “H/C ratios
   between 0.2–3.1”. Implemented Table 2 common limits are inclusive:

   | Ratio | Range |
   | --- | --- |
   | H/C | 0.2–3.1 |
   | N/C | 0–1.3 |
   | O/C | 0–1.2 |
   | P/C | 0–0.3 |
   | S/C | 0–0.8 |
   | F/C | 0–1.5 |
   | Cl/C, Br/C | 0–0.8 |
   | Si/C | 0–0.5 |

   Table 3 joint-count restrictions apply only below neutral 2000 Da:

   | Trigger (all strict >) | Required strict upper counts |
   | --- | --- |
   | N,O,P,S >1 | N<10, O<20, P<4, S<3 |
   | N,O,P >3 | N<11, O<22, P<6 |
   | O,P,S >1 | O<14, P<3, S<3 |
   | P,S,N >1 | P<3, S<3, N<4 |
   | N,O,S >6 | N<19, O<14, S<8 |

   Equation (1): RDBE = C+Si−(H+F+Cl+Br+I)/2+(N+P)/2+1.
   Integer/nonnegative RDBE and neutral nitrogen parity are explicit
   closed-shell standard-valence checks, disabled/not applicable for metals or
   unsupported formulas; isotope-labelled formulas skip nitrogen parity.
   The paper warns against using these rules indiscriminately for ions,
   radicals and hypervalent species. We do not claim a full seven-rule
   implementation: no exhaustive Senior/Lewis graph proof, database lookup or
   automatic TMS assignment. Table 1 mass-dependent count limits are not used;
   caller bounds are authoritative. Ratios/joint counts default to scoring
   rather than rejection and can be disabled for inorganic/metal chemistry.

## User spectral libraries and matching

6. [NIST MS Search v2.0f user guide, June 2008](https://chemdata.nist.gov/mass-spc/ms-search/docs/Ver20Man.pdf),
   printed p32, `NIST Text Format of Individual Spectra`: mandatory Name and
   Num Peaks; optional Formula, MW, CAS, comments; mass/intensity pairs.
   Short exact excerpt: “Each spectrum must start with the field title ‘Name:’.”
   Reverse matching follows the p14/p25 definition: sample-only peaks are
   ignored, while missing reference peaks still reduce similarity.
   Only the format manual was used, never licensed spectra from that manual.

7. [MassBank record specification](https://github.com/MassBank/MassBank-documentation/blob/dev/MassBankRecordFormat.md),
   Table 1 and fields CH$NAME/FORMULA/EXACT_MASS/LINK,
   AC$CHROMATOGRAPHY RETENTION_INDEX, PK$NUM_PEAK/PEAK, LICENSE.
   Exact licence-field excerpt: “Creative Commons License of Re-use of MassBank
   Record.” Test records, authors, SHA-256 and licence declarations are recorded
   in [SOURCES-ms_chem.md](../../../mcp/fixtures/instruments/SOURCES-ms_chem.md).
   CC BY-NC-SA examples were inspected outside the repository and **excluded**;
   the two redistributed EI records are CC BY-SA.

8. Lampen et al. (1994), [JCAMP-DX for Mass Spectrometry](https://media.iupac.org/jcamp/protocols/dxms01.pdf),
   Applied Spectroscopy 48, 1545–1552, section 4.1 and example 1.
   Exact table marker used: `##PEAK TABLE= (XY..XY)`.
   Only discrete AFFN/PAC numeric pairs, factors and linked discrete records
   are supported. ASDF/SQZ/DIF/DUP, continuous XYDATA and NTUPLES fail with a
   clear error and require an upstream reader/centroiding step.

9. Stein & Scott (1994), [Optimization and testing of mass spectral library
   search algorithms](https://doi.org/10.1016/1044-0305(94)87009-8), JASMS
   **5, 859–866**. Bibliographic identity verified on
   [NIST's publication list](https://chemdata.nist.gov/mass-spc/pubs/).
   Original full text could not be opened. Equations and exponents were
   verified in the primary benchmarking research article
   [Kim et al., Anal Chem 2012, PMC3418476](https://pmc.ncbi.nlm.nih.gov/articles/PMC3418476/),
   equations (2)–(6), and
   [Kim et al., Bioinformatics 2012, 28:1158](https://academic.oup.com/bioinformatics/article/28/8/1158/194735).
   Excerpt from the former: “intensity to the power of 0.6 times its m/z value
   cubed”. Implemented weights: **m/z³ I^0.6**.

   Our explicitly defined NIST-style variant uses squared normalized cosine
   `D=(q·r)^2/[(q·q)(r·r)]`, and the mean of `min(t,1/t)` over consecutive
   matched peaks, `t=(Iq[i]/Iq[i-1])/(Ir[i]/Ir[i-1])`.
   `C=(Nq*D+Nc*R)/(Nq+Nc)` for Nc≥2; with one match C=D, with zero C=0.
   Neighbor averaging uses **Nc−1 valid pairs** and no artificial boundary
   pair. The cited 2012 paper prints cosine and a 1/Nc neighbor normalization;
   we expose our squared-cosine and valid-pair conventions explicitly rather
   than claim binary compatibility with that implementation or commercial
   NIST Match Factor. Reverse match uses the same squared dot with sample-only
   peaks removed from its norm. Scores are 0–1, never probabilities.

   RI Gaussian multiplier `exp[-0.5*(ΔRI/ri_tol)^2]`, identity-mode hard
   filtering beyond ri_tol, similarity-mode soft penalty, ≥0.7 and ≥3 matches
   for a non-low-confidence status, and score-gap cutoff 0.05 are all
   **经验默认值 (empirical defaults)**, not thresholds endorsed by Stein & Scott.
   Comparable columns, conditions and RI definitions must be confirmed.

## Labelling and gas-channel assumptions

10. Millard et al. (2012), [IsoCor](https://doi.org/10.1093/bioinformatics/bts127),
    Bioinformatics **28:1294–1296**, sections 2.1/2.2; primary text accessible
    through DOI search and [publisher PDF](https://academic.oup.com/bioinformatics/article-pdf/28/9/1294/48876819/bioinformatics_28_9_1294.pdf).
    Exact excerpt: “The fitted isotopologue distribution is normalized to 1.”
    Correction-matrix columns are distributions of molecules with 0…n
    tracer-derived sites, including natural isotopes in unlabelled sites,
    derivatization atoms, and per-atom tracer purity. IsoCor 2012 uses bounded
    L-BFGS-B; our independent implementation uses SciPy **NNLS**, solving the
    same nonnegative linear least-squares problem with equal channel weights.
    No clipping of a negative unconstrained solution; fitted coefficients
    are normalized after optimization. Both L2 and relative residuals are
    exposed, together with matrix rank, condition number and column coverage.
    Rows start at the sum of lightest natural isotope masses (fixed isotope
    labels remain fixed), exposed as bin_origin_mz, rather than assuming the
    most-abundant isotope is the lowest peak for every element.

    [Millard et al. (2019)](https://academic.oup.com/bioinformatics/article/35/21/4484/5418798),
    doi:10.1093/bioinformatics/btz209, shows why HR fine windows require
    resolution-dependent matrices. Our correction is intentionally only for
    **contiguous nominal bins**, including odd M+k bins for 18O; it does not
    implement or claim the 2019 high-resolution correction algorithm.

    Gas isotope mass-channel positions are obtained by adding the NIST mass
    numbers from item 1: CO2=44, CO/N2=28, O2=32, H2=2; labels shift by 1
    (13C/15N/D) or 2 (18O). Molecule fractions require equalized molar channel
    responses; label atom fraction is Σ(j*f_j)/n without assuming binomial
    scrambling. Only non-tracer natural isotope contributions are removed;
    tracer natural abundance remains in this total atom fraction.
    Formula/mass-number arithmetic itself proves the CO/N2 overlap,
    CO+ from CO2 overlap, H2O/18O+ nominal-18 overlap, 17O17O/16O18O overlap,
    Ar36/O2-labelled overlap and He4/D2 overlap. No fragment coefficients are
    invented or bundled in this worker.

    Warnings about upstream background/CO2→CO+, NO30, N2O44, H3+ and
    other possible fragments are qualitative interference alerts, **not
    validated response calibrations**; codex-4 must supply measured/source-
    backed fragmentation and response correction. NH3 is rejected because no
    verified ammonia-specific channel model was obtained.
    Direct NIST WebBook EI pages for CO2 (C124389), CO (C630080), N2
    (C7727379) and O2 (C7782447) could not be opened during this run, e.g.
    [CO2 EI page](https://webbook.nist.gov/cgi/cbook.cgi?ID=C124389&Mask=200&Units=SI).
    They are not claimed as checked fragmentation-pattern sources.
    Where oxygen's 17O component cannot be separated, the reported 18O result
    is explicitly conditional on **17O=0 (经验默认值)** and requires confirmation.
    It is not a unique inference for arbitrary mixtures. Cross-labelling of
    both C and O is outside the single-tracer gas model.

## Empirical defaults and uncertainty limits

Search domain CHNOPS: C0–60/H0–120/N0–10/O0–20/P0–3/S0–3; ranking weights
mass/rules=0.5/0.5, or mass/rules/isotopes=0.3/0.2/0.5; nominal pattern
matching 0.1/|z| Da; top=20, rule filtering off. These are **经验默认值**.
Isotope min_rel=1e-4, fine-state probability cutoff 1e-14, one-FWHM group
span and Gaussian sample count 4000 are computational/display defaults,
not instrument settings or detection limits. Fine-computation caps are
explicit errors, never silent truncation. Correction defaults 13C, purity
0.99, charge 1; residual alert 0.02 and condition alert 1e8 are empirical.
All effective parameters and applicable warnings appear in result summaries.
Natural isotope source variation, mass convention, fragmentation and response
calibration are systematic/model uncertainties; residuals measure model-data
disagreement and are not statistical confidence intervals. Noise confidence
intervals are not calculated in this phase.

## Phase 2: lenient import and sparse prefilter (2026-12-02)

11. [SciPy CSR dot documentation](https://docs.scipy.org/doc/scipy/reference/generated/scipy.sparse.csr_matrix.dot.html),
    opened directly. Excerpt: “Ordinary dot product.” The cached CSR rows contain
    nominal-mass weights m/z³ I^0.6 with row L2 normalization; matrix-vector dot
    squared supplies the candidate prefilter. It does not change the published
    weight exponents or the exact score conventions in item 9. Rounding to nominal
    bins and K=200 are **经验默认值**, not Stein–Scott guarantees. Because the
    composite includes a separate neighbor term, finite-K rank recall is an
    empirical property tested against exhaustive scoring, not a theorem.

12. [MS-DIAL MSP spectral kit v1, Zenodo 10951913](https://zenodo.org/records/10951913),
    Tsugawa (2024-04-10), DOI 10.5281/zenodo.10951913, opened directly. File listing
    excerpt: “GCMS DB-Public-KovatsRI-VS3.msp”; MD5
    `34c20f2d8fbfb21c53b44e7ebab6b1ad`, 23.1 MB. The supplied local file has
    23,075,883 bytes and SHA-256
    `a1035f8d6c4e717e5fe086f11baadb5f5d44bec3d98d68c7415a1295ae304a70`.
    Used only from the specified external temporary-library path, never bundled.
    The record is CC-BY-4.0; individual metadata licences must still be checked
    (including CC BY-SA). Derivative spectra and parent/ion formula metadata
    prevent treating name or formula agreement as chemical validation.

13. [MassBank record format](https://github.com/MassBank/MassBank-documentation/blob/dev/MassBankRecordFormat.md)
    was opened again to verify field context. Existing MSP/MassBank/JCAMP format
    sources above define structure, not our recovery policy. Empty, negative or
    nonnumeric optional metadata becoming null, per-record skipping, five error
    examples and strict=True are this project's explicit import policy.
    Raw values are preserved. The observed real-library failure counts and
    speed/recall measurements are evaluations, not external standards; see
    [chem.md](../../ms/chem.md). No missing mass/RI was inferred or repaired.

## Polish 2: duplicate provenance (2026-12-02)

14. Duplicate grouping is a product equivalence rule, not a chemical identity
    standard: Unicode NFKC + casefold + whitespace normalization of the complete
    name and an identical canonical numeric peak list. No synonym resolution,
    isomer merging, relative-intensity rescaling or experimental-spectrum merging
    is performed. The SHA-256 of that key labels a group; all original record IDs
    and metadata remain in the SHA-addressed cache. The record endpoint returns
    that cached record unchanged; MassBank/MSP metadata provenance remains items
    6/7/12 above. Group members may have different RI or licenses, so eligibility
    and scores are still computed per record and the best eligible score wins.
    Retrieval of one record does not imply a license for its whole group.

15. Distinct ambiguity uses the same existing empirical 0.05 gap but compares
    distinct exact-name-plus-spectrum groups. It is not uniqueness of a compound.
    Raw record gap/count fields are retained, alongside distinct group fields.
    Top-K candidate selection counts groups when grouping is enabled; finite-K
    forward scoring still cannot guarantee composite ranking. Old-input sampled
    recall and new-default sampled recall must be reported separately. Neither
    agrees-with-GCMSsolution names/formulas/MW nor a mirror resemblance is an
    independent chemical identification benchmark.
