# 0020 — Column mapping needs a named approval

- Status: accepted
- Date: 2026-12-22

## Decision
`ecl map-suggest` matches names (exact, synonym, similar spelling) and writes a YAML proposal with
`approved: false`. The engine refuses it until a person sets `approved`, `approved_by` and
`approved_on`. With the LLM module on, unmatched columns can be sent as a name and five masked
values (digits become 9, letters become A or a); columns that look personal are never sent, and
the model cannot override a name match.

## Consequences
The approved mapping is written into the archived config, so a run does not depend on the file.
Masked values still reveal length and format.
