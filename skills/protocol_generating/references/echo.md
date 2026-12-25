# Echo acoustic dispenser — `self.echo` (`name="Echo"`)

**Kind:** `EchoServiceResource` — **a repo extension**, not stock pythonlab:
`cage2_automation/processes/pythonlab_extensions/echo_service_resource.py`
· **Category:** `acoustic_dispensers`
· **`capacity: 2`, `process_capacity: 1`, `allows_overlap: False`**
· **Plates must be unlidded**

An Echo 550 doing nanolitre acoustic transfer from a **source** plate to a **destination**
plate. The most constrained device in the lab, and the only one with a strict multi-step
protocol.

## Contents

- **1.** Methods — survey and transfer, string vs. DataFrame
- **2.** The strict sequence — plate types, roles, survey before transfer
- **3.** Transfer maps (DataFrame form)
- **4.** Rules

---

## 1. Methods

```python
def survey_for_protocol(self, source_plate, protocol, **kwargs)
def execute_transfer_protocol(self, source_plate, target_plate, protocol, **kwargs)
```

Both accept `protocol` as **either a name string or a pandas DataFrame**, and that choice
changes the generated step:

| call | `protocol` type | step function | default duration |
| --- | --- | --- | --- |
| `survey_for_protocol` | `str` | `survey` | 70 s |
| `survey_for_protocol` | `DataFrame` | `custom_survey` (rectangle derived from the map) | `num_rows * num_cols` |
| `execute_transfer_protocol` | `str` | `execute_protocol` | 120 s |
| `execute_transfer_protocol` | `DataFrame` | `custom_protocol` | `len(protocol)` (one second per transfer) |

Mind the argument order: `execute_transfer_protocol(source, target, protocol)`.

## 2. The strict sequence

1. **Tag the plate types** in a `create_resources` override — the Echo needs the labware
   geometry:

```python
def create_resources(self):
    super().create_resources()                       # ALWAYS first
    self.source_plates = self.containers[:num_source]
    self.dest_plates = self.containers[num_source:]
    for plate in self.source_plates:
        plate.kwargs["plate_type"] = "384PP_DMSO2"
    for plate in self.dest_plates:
        plate.kwargs["plate_type"] = "384PP_Dest"
```

2. **Move with a `role`.** `role="source"` maps to Echo position 0, `role="destination"` to
   position 1 (`Worker.determine_destination_position`). Omitting `role` logs a warning and
   takes the next free slot — always pass it. Both plates go in `lidded=False`.

3. **Survey the source, then transfer.** Never transfer before surveying that source.

```python
self.robot_arm.move(source_plate, self.echo, role="source", lidded=False)
self.echo.survey_for_protocol(source_plate=source_plate, protocol=source_dataframe)
self.robot_arm.move(dest_plate, self.echo, role="destination", lidded=False)
self.echo.execute_transfer_protocol(source_plate, dest_plate, partial_df)
self.robot_arm.move(dest_plate, self.hotel2)
```

4. **Move the source off last**, after its final destination plate is done.

## 3. Transfer maps (DataFrame form)

The CSV/DataFrame is the transfer map. `protocol_design` normally **writes** it and declares
it under the brief's *Generated artifacts* with an absolute path — read that path verbatim;
never re-derive its contents or reach for another CSV in the repo. Its columns are specified
in `references/compound_treatment.md` §1; what the code does with them is below.

The process code selects rows by plate: columns **`Source plate`** and **`Destination
plate`** (barcodes). The wrapper then reads the per-transfer columns, lower-casing headers
first, so it needs **`source well`**, **`destination well`** and **`transfer volume`** (any
casing).

```python
protocol_path = "<absolute path from the brief's *Generated artifacts*>"
dataframe = pd.read_csv(protocol_path)
source_barcodes = list(dict.fromkeys(dataframe["Source plate"].tolist()))
dest_barcodes   = list(dict.fromkeys(dataframe["Destination plate"].tolist()))

for i, source_plate in enumerate(self.source_plates):
    source_bc = source_barcodes[i]
    self.robot_arm.move(source_plate, self.echo, role="source", lidded=False)
    source_plate.wait_cost(20)
    source_dataframe = dataframe[dataframe["Source plate"] == source_bc]
    self.echo.survey_for_protocol(source_plate=source_plate, protocol=source_dataframe)
    source_plate.wait_cost(20)

    for j, dest_plate in enumerate(self.dest_plates):
        partial_df = dataframe[(dataframe["Source plate"] == source_bc) &
                               (dataframe["Destination plate"] == dest_barcodes[j])]
        if len(partial_df) > 0:                     # only if there is anything to transfer
            self.robot_arm.move(dest_plate, self.echo, role="destination", lidded=False)
            self.echo.execute_transfer_protocol(source_plate, dest_plate, partial_df)
            self.robot_arm.move(dest_plate, self.hotel2)
        source_plate.wait_cost(20)

    self.robot_arm.move(source_plate, self.hotel1)
```

**Bind the plates to the barcodes** before the run so each physical plate matches the row
naming it (`big_echo_protocol.py`; see `mover.md` §4):

```python
for plate, bc in zip(self.containers, source_barcodes + dest_barcodes):
    self.robot_arm.move(plate, plate.start_position.resource,
                        read_barcode=True, assumed_barcode=bc)
```

Working examples, smallest first: `echo5plates.py` (1 source, named protocol),
`two_source_four_dest_echo_process.py`, `big_echo_protocol.py` (3×4, DataFrame),
`full_echo_protocol.py` (6×9), `show_process.py` (Echo inside a larger recipe).

## 4. Rules

- **Survey before transfer**, per source plate. A transfer from an unsurveyed source is
  wrong, and the validator will not catch it.
- **Transfer only when the source→destination subset has rows** (`len(partial_df) > 0`). An
  empty map produces a zero-length step and a pointless plate move.
- **`lidded=False`** for both roles. The validator's unlidded check does *not* cover this
  class — this one is on you.
- **`capacity: 2` means one source + one destination**, and `process_capacity: 1,
  allows_overlap: False` means **never two operations at once**. Never keep two destinations
  on the deck.
- Both plates must physically be on the Echo for a transfer — hence the source stays put
  while destinations rotate through.
- `plate_type` tags belong in `create_resources`, not `process()`.
- Deliberate idle: `source_plate.wait_cost(20)` around the Echo steps tells the scheduler that
  leaving the source on the deck is cheap-but-not-free (`scheduling.md`).
