---
name: literature_search
description: Search PubMed and PMC full text (NCBI LitSense2) for passages that answer a research question or support or contradict a claim — mechanisms, dose-response, assay and protocol conditions (cell handling, washing, centrifugation, incubation, instrument settings), hazard and toxicology data. Use before designing an experiment whose factors or settings the literature can inform, whenever the human asks for relevant studies, and to back a claim with a PMID. Not for database records (use database_lookup).
---

# Literature Search (PubMed / PMC via LitSense2)

Every literature claim you make, in a plan, an analysis or a report, traces back to a PMID
(or PMCID) found through this skill. Never write "known from the literature" without one, and
never invent a PMID.

The backing API is NCBI LitSense2, which differs from PubMed E-utilities in two ways that drive
everything below:

1. **Semantic, not boolean.** Natural-language phrases outperform field-tagged queries. Boolean
   operators, parentheses and MeSH tags are ignored at best and degrade the embedding at worst.
2. **Passage-level, not record-level.** Results are paragraphs (or sentences). One PMID can return
   several passages from different sections. The passage is the unit of evidence; map it back to
   the parent article afterwards.

---

## Step 1 — Frame the question

Fill four slots before writing a query. A slot you cannot fill becomes a variable the query set
varies across (Step 3), never a reason to write one vague query.

| Slot | Experiment-design question | Hazard / pharmacology question |
|---|---|---|
| **System** | cell type and how it adheres, plate format, organism | species, strain, cell line, human subpopulation |
| **Factor** | the setting you will vary: dispense flow, wash volume, centrifugation force and time, incubation, concentration | substance, route, dose range, duration |
| **Endpoint** | what is measured: cells retained, residual volume, viability, signal quality | the observation: histopathology, LC50, enzyme level |
| **Context** | the assay or device class: plate washer, high-content imaging, HTS | mechanistic or regulatory frame (AOP key event, IARC, REACH) |

## Step 2 — Expand the vocabulary

LitSense2 does no synonym resolution, so recall depends on the terms you supply.

- **Methods and devices.** Papers rarely name the lab's instrument model; describe the operation
  instead, in several wordings: "centrifugal plate washer", "inverted plate centrifugation to
  remove liquid", "microplate washing aspiration"; "loosely adherent", "weakly adherent",
  "semi-adherent", plus well-known examples of the cell type when the human named none.
- **Substances.** Cover the IUPAC name, common name, trade name or INN, CAS number, acronym and
  any active or hazard-driving metabolite. Given only a CAS or SMILES, resolve it to names first
  with the `database_lookup` skill (PubChem, its *Identifiers* section). The model favours prose
  over identifiers, so a CAS-only query under-recalls badly.

Issue one query per term form × endpoint. Clean phrases rank better than disjunctions.

## Step 3 — Build a query set (3–6 queries, a floor not a ceiling)

Write noun phrases of at most 15 words; longer queries dilute semantic focus. Include the
species or cell type when the endpoint depends on it.

Vary the angle:
- **Experiment design:** each factor's effect on the endpoint; the mechanism behind it (shear
  stress, detachment force); method papers that report working settings (their METHODS sections
  are the payload); comparisons between methods; the automation or high-throughput context.
- **Hazard / pharmacology:** mechanism, apical effect, dose (NOAEL, LOAEL), species bridge
  (human ↔ animal ↔ in vitro), mode of action.

Two angles are mandatory, and a third is conditional:
- **Null / negative.** Search for evidence against what you expect. Skipping it is cherry-picking.
- **Review / comparison.** Reviews and method comparisons cover many settings or studies at once.
- **Regulatory frame** (EFSA, ECHA, IARC, EPA, OECD TG number) only when the deliverable feeds a
  dossier or safety conclusion.

```python
# Experiment design: which wash settings keep loosely adherent cells attached?
queries = [
    "shear stress during microplate washing detaches adherent cells",          # mechanism
    "centrifugation speed and duration effect on adherent cell retention",      # factor → endpoint
    "loosely adherent cell line cell loss during washing steps",               # system
    "dispense flow rate aspiration disrupts cell monolayer in microplates",     # factor
    "gentle washing does not reduce cell number in high content imaging",      # null
    "comparison of automated microplate washers for cell based assays",         # review
]

# Hazard: hepatotoxicity of a substance
queries = [
    "bisphenol A hepatocyte oxidative stress mitochondrial dysfunction",        # mechanism
    "bisphenol A NOAEL LOAEL hepatic effects rodent",                          # dose
    "bisphenol A no observed adverse effect liver rodent",                     # null
    "bisphenol A hepatotoxicity systematic review",                            # review
]
```

## Step 4 — Retrieve

Run this in `python_executor`. Import through the full package path: the sandbox allows
`skills` (and `core`, `backend`, `cage2_automation`), and a bare `scripts.` import would point
at the repo's own `scripts/` folder.

```python
from skills.literature_search.scripts.literature_search import (
    batch_literature_search,
    dedupe_across_queries,
    format_passages_for_prompt,
    literature_search,
)

per_query = batch_literature_search(
    queries,
    per_query_limit=10,   # 5–15; higher mostly adds low-relevance passages and token cost
    mode="passages",      # paragraph context; METHODS settings need the surrounding sentences
    rerank=True,          # disable only to inspect raw retrieval ordering
    min_score=None,       # local post-fetch filter, not an API param
)

unique_passages = dedupe_across_queries(per_query)  # by pmid + pmcid + text prefix
print(format_passages_for_prompt(unique_passages, max_passages=30))
```

Use `mode="sentences"` only when you need one precise fact (a quoted speed, a NOAEL). Calibrate
`min_score` per topic: start at `None`, look at the scores, then set a floor (around 0.5) on later
runs.

Both search functions swallow HTTP and JSON errors and return `[]`. An empty result is a
retrieval gap (Step 6), never proof that the literature is silent.

## Step 5 — Attribute and extract

Record for each passage you keep: **PMID** (required), PMCID, **section**, verbatim text, LitSense
score. Keep the text verbatim here; paraphrase only when you write the summary (Step 8).

The section decides what a passage can carry. LitSense2 labels them as below:

| `section` value | What it can support |
|---|---|
| `METHODS` | Protocol settings (speeds, volumes, times, cell types, devices): the main source for experiment-design questions. Also how reliable the study is. |
| `RESULTS`, `FIG`, `TABLE` | Measured outcomes and numbers (cell loss, NOAEL, LC50). |
| `TITLEABSTRACT` | Screening only; never enough for a number. |
| `DISCUSS`, `CONCL` | The authors' interpretation: cite it as opinion. |
| `INTRO` | Context; never the only source of a number. |

If the setting you need sits in METHODS and that section was not retrieved, re-query with
methods wording (e.g. "plates were centrifuged upside down at 50 g for 1 min to remove medium").

## Step 6 — Thin or empty results

Work down this list before concluding anything:

1. Broaden the term: device model → operation ("BlueWasher" → "centrifugal plate washer" →
   "plate centrifugation"); trade name → IUPAC; metabolite → parent compound.
2. Drop the species or cell type, then filter afterwards.
3. Retry in `sentences` mode.
4. Lower the endpoint's specificity ("cell retention" → "cell detachment"; "hepatotoxicity" →
   "liver adverse effect").
5. Swap a failed effect query for a mechanism or method-comparison one, or the reverse.

Still empty? Record it as a gap. Absence of retrieval is not absence of effect, and for an
experiment it is exactly what the experiment has to answer.

## Step 7 — Evidence table

One row **per passage**, not per PMID: three findings from one article are three rows.

| ID | PMID | PMCID | Section | Query | Score | Verbatim text | Relevance (factor or claim) | Direction (supports / conflicts / neutral) | Notes |
|---|---|---|---|---|---|---|---|---|---|

Save it with `prepare_output_path("research/<run_name>/literature_evidence.csv")`, or
`literature/<topic>.csv` outside a run, so the retrieval can be checked later.

Assign the direction by reading the passage: the score measures semantic closeness to your
query, not the direction or strength of the finding. Leave out any row without a PMID; it may
not be peer-reviewed.

## Step 8 — Use it

**For an experiment design**, summarise per factor:
- what the literature reports, with the settings and the system they were used in;
- the range it supports for your design, and which end it points to;
- how strong that is: independent sources, same system or analogous (another cell type or
  device), METHODS or RESULTS evidence;
- the gaps the experiment itself must fill.

This summary goes into the plan file, short and with inline PMIDs, and the ranges set the
factor levels.

**For a claim**, report the passages that support it and those that conflict with it, with
their sections, and say which side is stronger and why. The LitSense score is a retrieval score,
never a quality score.
