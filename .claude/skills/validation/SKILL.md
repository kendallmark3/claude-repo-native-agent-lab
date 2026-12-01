---
name: validation
description: Verify a readiness scan before trusting it — run the local test suite, check output/evidence.json against the schema and output/report.md, and confirm no secrets appear unmasked. Use after the implementation skill, or whenever asked to validate, verify or double-check readiness evidence.
---

# Validate readiness evidence

Reports are evidence to verify, not proof of success. Give a PASS/FAIL verdict with reasons.

## Procedure

1. **Run the tests** (local, no credentials):

   ```bash
   python agent.py test
   ```

   Exit code 0 = tests pass. Any other code = **FAIL**; quote the failing test names and stop.
2. **Check the evidence schema** by reading `output/evidence.json`:
   - `schema_version` is `"1.0"`; `target` matches the scanned directory.
   - every check has `id`, `status` (`pass` | `warn` | `fail`), `detail`, `recommendation`, `files`.
   - `summary` counts equal the number of checks with each status, and sum to the check count.
   - `redaction_applied` is `true`.
3. **Cross-check the report** `output/report.md`: same target, same summary counts, one table row
   per check id, a "Recommended next actions" entry for every `fail` and `warn`, and an
   "Evidence source" section naming `output/evidence.json`.
4. **Secret check:** use Grep on `output/` for unmasked credentials, e.g. patterns `sk-`,
   `Bearer [A-Za-z0-9]`, `ghp_`, `AKIA`. Matches inside `[REDACTED]` are fine; any raw value is **FAIL**.

## Success criteria

PASS only if steps 1–4 all hold. Report each step as ✓ or ✗ with the evidence you saw.

## Stop conditions

- Tests fail, evidence is missing or unparseable, counts disagree, or a secret is unmasked → verdict
  FAIL; stop and report. Do not edit files to make validation pass.
- A command is denied by the guard → report the denial; do not try a workaround.
