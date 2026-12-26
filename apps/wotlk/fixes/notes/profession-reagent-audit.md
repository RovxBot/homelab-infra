# Whole-profession reagent audit

Status: audit tooling prepared; live snapshot and runtime qualification pending.
Intended Wiki destination: AzerothCore-WotLK (profession reagent data).

## Observed symptom and prior evidence

Enchant Boots - Greater Agility (spell 20023) displays two Lesser Eternal
Essences and two Wildvine in a 3.3.5a client, but the operator reports the
server requiring Greater Eternal Essence. October's cooking correction
documented pre-3.1 reagent lists on the persistent server Spell.dbc and a
selective correction of 57 of 174 cooking recipes. It did not correct the
other professions. This is a strong hypothesis, not a measured count of
current mismatches.

The client data drives its recipe display. The server loads Spell.dbc and
then overlays spell_dbc SQL records; casting and consumption use the
resulting spell reagent arrays. SkillLineAbility.dbc also has a
skilllineability_dbc overlay. The profession audit compares these separately
against the same checksum-pinned 3.3.5a reference used for cooking.

All 14 primary and secondary profession skill lines are included, including
smelting, enchanting, milling, prospecting, and reagent-free profession
spells. No create-item-only filter is used. The audit compares the union
of reference, on-disk, and SQL-overlaid profession memberships, eight
reagent ID/count slots, two required tool items, two tool categories and
spell focus. It checks for missing item templates. Custom/unmatched rows
are flagged separately rather than assigned invented requirements.

The report models the DBC plus SQL data loaded at startup, not any
subsequent runtime script changes. It does not assess skill thresholds,
recipe acquisition, progression locks, or whether an existing item can
actually be obtained. Preserve all legitimate custom and progression
changes pending review.

## Collect a read-only snapshot

Run from a checkout of this repository on the authorized operator machine.
Do not start an extraction job or restart the server for this audit. Set
REFERENCE_DBC to the directory containing the extracted Spell.dbc and
SkillLineAbility.dbc from the same AzerothCore client-data v20.0 enUS bundle
used for the previous cooking repair. The script validates both pinned
SHA256 hashes. Only those two archive members are needed; reuse the previous
reference copy if available.

```bash
set -e
audit_dir="$(mktemp -d /tmp/wotlk-profession-audit.XXXXXX)"
mkdir -p "$audit_dir/server"
audit_script=apps/wotlk/fixes/scripts/audit_profession_reagents.py
# Set REFERENCE_DBC to the extracted reference directory before continuing.
: "${REFERENCE_DBC:?Set REFERENCE_DBC to the verified reference DBC directory}"

for name in Spell.dbc SkillLineAbility.dbc; do
  kubectl -n wotlk exec deployment/wotlk-worldserver -c worldserver -- \
    cat "/azerothcore/env/dist/data/dbc/$name" > "$audit_dir/server/$name"
done

# Only fixed numerical SELECTs; no character, account, credential or inventory data.
for dataset in spell-overrides skill-overrides item-ids; do
  sql="$(python3 "$audit_script" --sql "$dataset")"
  kubectl -n wotlk exec wotlk-mariadb-0 -c mysql -- \
    sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --no-defaults --protocol=socket --socket=/tmp/verify.sock -uroot --batch --raw --skip-column-names -e "$1"' sh "$sql" \
    > "$audit_dir/$dataset.tsv"
done

python3 "$audit_script" \
  --server-dir "$audit_dir/server" --reference-dir "$REFERENCE_DBC" \
  --spell-overrides "$audit_dir/spell-overrides.tsv" \
  --skill-overrides "$audit_dir/skill-overrides.tsv" \
  --item-ids "$audit_dir/item-ids.tsv" \
  --report "$audit_dir/report.json"
printf 'Evidence directory: %s\n' "$audit_dir"
```

Keep the generated report local; do not commit realm data or logs to Git.
Check that the captured DBC hashes match the live files and investigate
any change since startup before treating the overlay as runtime truth.
The JSON summary counts unique spell IDs globally and by profession;
multi-profession associations may appear in multiple groups. The full
report includes each difference and the original reference, disk and
effective requirements, plus spell 20023 as a probe.

## Remediation gate

Review the report before making corrections. Distinguish binary DBC drift,
a SQL override changing otherwise-correct data, SQL masking old data,
tool-only differences, missing spells, membership changes, and non-reference
custom spells. If the problem is widespread DBC drift, a subsequent repair
should copy only the confirmed mismatched profession material fields from
the checksum-pinned reference into a separately staged file, preserve
every other byte, and retain a checksum-verified rollback backup. SQL
changes must be scoped to confirmed recipe rows/columns. Never replace the
entire DBC or clear spell_dbc wholesale.

Require an explicit operator-approved deployment and graceful restart for
any correction. Repeat the audit and validate representative crafts and
enchants in game. The client extraction job can replace the DBC directory,
so a later repair should also be checked after any new extraction.
