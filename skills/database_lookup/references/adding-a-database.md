# Adding a Database or Editing a Reference File

For maintainers. Lookups do not need this file.

## Contents
- Admission rule
- Steps
- Reference file layout
- Writing rules
- Testing

## Admission rule

Add only databases that can be queried without an API key, account or licence. An optional key
that only raises rate limits is fine (NCBI, OpenFDA).

## Steps

```
Adding a database:
- [ ] 1. Write references/<database-name>.md using the layout below
- [ ] 2. Add a row to the matching table under "Databases" in SKILL.md (Use for, Fallback)
- [ ] 3. Add identifier formats to "Identifiers" in SKILL.md if they are new
- [ ] 4. Add pagination to the table in references/exhaustive-retrieval.md
- [ ] 5. Run every python block through the real python_executor (see Testing)
- [ ] 6. Update the database count in the SKILL.md description if it changed
```

## Reference file layout

Use the section names the existing files use, in this order. Leave out sections that do not apply.

- `# <Database name>`, then `## Contents` if the file is over 100 lines
- `## Base URL`
- `## Auth`: "No API key required", or the optional key and what it raises
- `## Key Endpoints`: HTTP notation (`GET /path/{id}`) plus parameter tables
- `## Example Calls`: `requests` or `fetch` snippets that run in `python_executor`
- `## Response Format`: the fields a lookup needs, with a short example
- `## Pagination`: style, parameter names, page-size cap, the total-count field
- `## Rate Limits`
- `## Notes`: server-side vs. local filters, identifier conventions, known completeness or
  ambiguity hazards

## Writing rules

- **Link only to SKILL.md**, never to another reference file. Agents may read a second-level link
  only partially.
- **Show calls, not URLs with baked-in values**: raw values in `params`, `requests.utils.quote`
  for path segments, GraphQL values in `variables`.
- **Respect the sandbox** (SKILL.md, **The python_executor sandbox**): no `x or y` for defaults,
  no `continue` in `for` loops, no `urllib`, end each block with a small summary expression.
- **Date live observations**: write "On 2026-10-07 this returned HTTP 500 …" rather than
  "currently" or "recently", and keep the instruction itself valid after the date passes.
- **Justify constants**: a non-default timeout, page size or sleep gets a comment saying why.
- **Keep terminology**: "reference file", "endpoint", "server-side filter", "local filter",
  "targeted lookup", "exhaustive retrieval", "count reconciliation".

## Testing

Run each `python` block through the real executor from the repo root in the `safechem` env, with
the `fetch` helper from SKILL.md defined first:

```python
import re
from core.tools.python_executor import python_executor

skill = open("skills/database_lookup/SKILL.md").read()
python_executor.func(re.findall(r"```python\n(.*?)```", skill, re.S)[0])  # defines fetch
for block in re.findall(r"```python\n(.*?)```", open("skills/database_lookup/references/<file>.md").read(), re.S):
    print(repr(python_executor.func(block))[:500])
```

A block passes when it returns its summary rather than an `InterpreterError` or HTTP error. Then
run the scenarios in `evals/evals.json` that touch the database.
