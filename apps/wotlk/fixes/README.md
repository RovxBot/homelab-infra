# WotLK Fixes and Updates

This folder is for small, targeted fixes and updates applied on top of the
server stack (e.g., Smart AI tweaks, DB hotfixes, or scripted adjustments).

Suggested layout:
- `sql/` for database patches and queries.
- `notes/` for context, links, and validation steps.
- `scripts/` for small helper scripts (idempotent where possible).

Please include:
- A short description of the issue being fixed.
- The source of the fix (issue URL, commit, or forum post).
- Any rollout or verification steps.

## Applied data fixes

- [Cooking reagent correction](notes/cooking-reagents.md): sync obsolete recipe
  ingredients in the server's `Spell.dbc` with the pinned AzerothCore client data.

## Diagnostic tools

- Whole-profession material comparison: `scripts/audit_profession_reagents.py`.
  The operator procedure in `notes/profession-reagent-audit.md` describes the
  read-only DBC and SQL snapshot. No live recipe is changed by the audit.

- Local profession material repair staging: `scripts/repair_profession_reagents.py`.
  Reproduces the reviewed audit, writes a separately staged Spell.dbc and
  checksum receipt, and verifies preserved unrelated bytes and zero remaining
  differences. Deployment is a separate operator-approved step.
