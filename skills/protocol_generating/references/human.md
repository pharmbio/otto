# Human — `self.human` (`name="Human"`)

**Kind:** `HumanServiceResource` · **Category:** `humans`
· **`capacity: 2`** (two hands) **, `process_capacity: 99`** (can multitask)

A person as a schedulable device: a gate, a manual action, or a value fed back into the
recipe. Driven by `HumanWrapper` → `HumanController.CustomCommand`.

## 1. Methods

```python
def ask_for_ok(self, labware=None, **kwargs)                              # duration 5 s
def request_number(self, labware=None, message="Hello World!", **kwargs)  # duration 5 s, RETURNS a value
def do_task(self, labware=None, message='', **kwargs)                     # duration 60 s
```

Verified against `pythonlab/resources/services/human.py`. `labware` is optional on all three
(a step with no plate is allowed); `do_task` also accepts a **list** of labware. `message` is
what the person actually sees — write it as an instruction.

```python
self.human.ask_for_ok(cont)                                    # gate until someone confirms
self.human.do_task(cont, message="Put in freezer for 10 min")  # instruct a manual action
answer = self.human.request_number(cont, message="Score it")   # ask for a number
```

`ask_for_ok` takes no message — the person just sees "Say OK". Use `do_task` when they need
to know *what* to do.

## 2. Runtime branching on `request_number`

`request_number` is the **only** call in this API that returns something. The value arrives as
`answer.Response.value`, and the parser turns a branch on it into a real `if_node` in the
workflow graph — both arms are scheduled, and the choice is made at runtime
(`interesting_example.py`):

```python
def judge_answer(self, answer) -> bool:
    number = answer.Response.value
    return number % 2 == 0

def process(self):
    for cont in self.containers:
        self.robot_arm.move(cont, self.human)
        answer = self.human.request_number(cont, message=f"assign number to {cont.name}!")
        if self.judge_answer(answer):
            self.robot_arm.move(cont, self.hotel2)
        else:
            self.robot_arm.move(cont, self.hotel1)
```

- Branch **only** on a value derived from `request_number`. An `if` on an ordinary Python
  value is evaluated once, at parse time, and only that arm ever exists.
- Keep the computation on the value simple and self-contained (a method like `judge_answer`,
  or an inline expression) — it is captured and re-evaluated at runtime.
- Both arms must leave the plate somewhere sensible; the scheduler plans for both.

## 3. Rules

- **`move` the plate to `self.human` first** if the person must physically handle it
  (`interesting_example.py`). For a pure gate, or a question about a plate that stays put, no
  move is needed — `human_test.py` calls all three with no move at all.
- **Capacity 2**: at most two plates in a person's hands at once. `process_capacity: 99`
  means the human step is not itself a throughput bottleneck.
- The default durations (5 s / 5 s / 60 s) are scheduling placeholders, not a promise about
  how fast anyone answers. Pass `duration=` if a task genuinely takes minutes.
- A human step blocks that plate's chain until answered — never use one as a casual
  checkpoint inside a long unattended batch.
- `Human` is in `USE_REAL_SERVERS`: these steps really do prompt a person.
