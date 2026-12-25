# What this lab can do — the wet-lab capability menu

Cage 2, Uppsala. Your **feasibility gate**: design only steps that appear in §1, and check
§4 before promising anything else. Stated in wet-lab terms, not as an API.

**Machine-level truth is not yours.** Device names, attributes, slot counts and signatures
live in `cage2_automation/platform_config.yaml` and `protocol_generating`'s
`references/device_index.md`; that skill reads them, you do not. Where the repo disagrees
with a number here, **the repo wins**.

Name the **capability**, not the device. Device names appear below only so you can
recognise a capability — never put one in a brief.

## Contents

- **1.** The capability menu — what the platform can physically do
- **2.** Throughput reality — serial devices, batch size
- **3.** Named protocols — why they must come from the human
- **4.** What this cage2_automation cannot do

---

## 1. The capability menu

| Capability | What it does | Hard limits |
| --- | --- | --- |
| **Hold at temperature** | Timed incubation at a set °C, lidded unless the human asked otherwise; optional shaking. Two incubators. | Dozens of plates each — never the bottleneck, and the right place to park a batch. Needs a duration **and** a temperature; 37 °C for mammalian culture. |
| **Park a plate** | Room-temperature parking in a hotel, or cold parking in the fridge. | Hotel space is small and shared with run traffic — not bulk storage; use an incubator for that. The fridge is roomy but has **no settable temperature**: a cold shelf, not a cold incubator. |
| **Wash** | Buffer exchange / aspirate–dispense cycles on a plate washer, by named protocol. Can leave a defined residual volume per well. | One plate at a time; wet, open step. |
| **Wash + spin** | The BlueWasher: dispense plus **centrifugal evacuation** (or a gentle tilt-and-shake decant) in one device, run by a program the `bluewasher_programming` skill can write. | One plate at a time. The spin **throws liquid out** of the wells (residual ~0.1–0.5 µL/well); it is not a spin-down, and anything not attached leaves with the liquid. No aspirator tip in the well, so it is gentle on adherent layers. Needs a balance plate loaded by the operator. |
| **Dispense** | Bulk reagent addition to every well (or a well subset) on a multi-channel dispenser, by named protocol; each channel primed before use. | One plate at a time; wet, open step. Dispenses the **same** pattern to the whole plate — not a cherry-picking liquid handler. |
| **Acoustic compound transfer** | Nanolitre well-to-well transfer, source plate → destination plate, no tips (Echo). How compounds get onto plates. | One source + one destination at a time, **never two operations at once** — S sources × D destinations is S×D sequential transfers, and that time is real. Requires a **transfer map** (`compound_treatment.md`). |
| **Image** | Whole-plate acquisition on a Squid microscope by named protocol; channels, exposure, objective and well selection live **inside** that protocol. | Two microscopes, one plate each. 30–60 min/plate — usually the throughput ceiling. |
| **Seal** | Heat-seals a plate. | One plate at a time. **Irreversible — no de-sealer or peeler in this cage2_automation.** Seal only after that plate's last wet step. |
| **Read a barcode** | Reads a plate's barcode during handling, optionally checking it against an expected string. | Free to add; the cheapest traceability there is. |
| **A person** | A scheduled manual step: do a task, confirm before continuing, or type a number the protocol branches on. | For anything the instruments cannot do (§4), and for go/no-go gates. A person handles a plate or two at a time — a manual step is not free. |

Transport and lids on/off are automatic: never design a move or a lid step of your own.
The exception is a handling detail the **human** asked for — an open hold, a lid back on at
the end, a lidding check, a named location. That is a given, carried verbatim under
*Handling requirements* (`design_brief_template.md` §0, §1). "Automatic" means downstream
lids every dry step it is not told about, not that it will work out what the human wanted.

---

## 2. Throughput reality — plan the batch size

- **Serial devices.** Washer, dispenser, BlueWasher, sealer, Echo and each microscope take
  **one plate at a time**: a step applied to N plates costs N × its duration.
- **Imaging dominates.** ~45 min/plate on two scopes → 8 plates is ~3 h of acquisition.
  Fine for a fixed, sealed assay; not for a time-critical one.
- **A timed window shrinks as plates queue.** "Wash 20–21 min after fix" is easy for 4
  plates and impossible for 20 — every plate needs the same single washer inside its own
  one-minute window. Tight window → keep the group small and say so.
- **Open plates evaporate** (`plate_handling.md`). Keep wet, open stretches short and
  consecutive.

Batch does not fit → **propose splitting it into runs** in the brief. The scheduler will
not absorb it.

---

## 3. Named protocols — there is no registry, so ask

Every wash, dispense and imaging step runs a **protocol that already exists on that
instrument's server**, referenced by name — a lab-local string, and **no list of real names
exists anywhere in this repo**.

- **Use a name only if the human gave it to you in this conversation.** Otherwise write a
  placeholder describing what the step must do — `<protocol name needed: 60 µL/well 4 % PFA
  dispense>` — and list it under *Needs from you*.
- **An invented name is not caught by the validator.** Washer/dispenser/BlueWasher names
  are checked once at run start; an imaging name is not checked at all, so it fails with
  the plate already on the scope.
- **Do not mine the example processes.** Strings in `cage2_automation/processes/*.py` are
  illustrative scaffolding — several pass `""` to the live call and keep descriptive names
  only in commented-out lines. A name copied from there fails at run start with the plates
  committed. Same for any file path in those files: none is a real location.
- **Placeholders cost nothing.** `protocol_generating` takes protocol names *only* from
  your brief and turns each placeholder into a visible TODO constant, still delivering a
  complete, validated process file.
- **Priming a reagent line is normally a separate protocol**, run before that reagent's
  dispense. Reagent new to the run → say in the brief that its line needs priming, and ask
  for both names.
- **Echo transfers are not named protocols** but **transfer maps**, a CSV you generate
  yourself (`compound_treatment.md`).
- **BlueWasher protocols can be written, not only named.** When the human names none, the
  `bluewasher_programming` skill writes the program (a `.prog` file) from your design's
  values, and the brief declares it as a generated artifact. The only lab-local strings
  inside it are the input channels, which stay placeholders until the human gives them.

---

## 4. What this cage2_automation cannot do

Never design these as routine. Route them to a **person** (§1, last row) or raise them
under *Open questions*:

- **No plate reader** — no absorbance, fluorescence-intensity or luminescence endpoint.
  Microscope imaging is the only readout.
- **No tip-based liquid handler** — no cherry-picking, no per-well pipetting, no serial
  dilution on deck. Compounds arrive by acoustic transfer from a source plate someone
  prepared; bulk reagents by whole-plate dispense.
- **No centrifuge for spinning a plate down.** The BlueWasher's spin evacuates the wells
  (they face outwards on the rotor); it cannot settle cells or pellet anything with the
  liquid kept.
- **No de-sealer / peeler** — sealing is terminal for that plate in this run.
- **No cell seeding, trypsinising, passaging or counting** — cells arrive already seeded.
- **No cold or CO₂-free incubation as a settable thing** — incubators run at the
  temperature you ask for; the fridge is a passive cold shelf.
- **No aspiration to dryness by design** — the plate washer leaves a residual volume per
  well (what `leaves20ul` means). The BlueWasher's evacuation leaves only ~0.1–0.5 µL/well:
  near-dry, so a plate that must never dry gets its next dispense in the same BlueWasher
  program.
- **No thermocycling, no shaking outside an incubator hold, no plate hotel at temperature.**

State an infeasibility plainly and design the rest of the protocol in full. Silently
dropping the step is the one unacceptable option.
