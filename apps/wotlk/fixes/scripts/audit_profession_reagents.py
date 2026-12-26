#!/usr/bin/env python3
"""Read-only 3.3.5a profession material audit: DBC, SQL overrides, item templates."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import struct

# Same qualified v20.0 enUS data as the earlier cooking correction.
REFERENCE_HASHES = {
    "Spell.dbc": "d5cce1a83550dcfa9eb2f0251dbb11fd24c272534b2b1a9b230924a44d817ab3",
    "SkillLineAbility.dbc": "4154b833d6a26b9b9ce53851d56cb594f0813c0936a72ec89f933cc69abe42c3",
}
PROFESSIONS = {
    129: "First Aid", 164: "Blacksmithing", 165: "Leatherworking",
    171: "Alchemy", 182: "Herbalism", 185: "Cooking", 186: "Mining",
    197: "Tailoring", 202: "Engineering", 333: "Enchanting", 356: "Fishing",
    393: "Skinning", 755: "Jewelcrafting", 773: "Inscription",
}
SPELL_COLUMNS = (
    "RequiresSpellFocus", "Totem_1", "Totem_2",
    *(f"Reagent_{i}" for i in range(1, 9)),
    *(f"ReagentCount_{i}" for i in range(1, 9)),
    "RequiredTotemCategoryID_1", "RequiredTotemCategoryID_2",
)
SQL = {
    "spell-overrides": "SELECT ID," + ",".join(SPELL_COLUMNS) + " FROM acore_world.spell_dbc ORDER BY ID",
    "skill-overrides": "SELECT ID,SkillLine,Spell FROM acore_world.skilllineability_dbc ORDER BY ID",
    "item-ids": "SELECT entry FROM acore_world.item_template ORDER BY entry",
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class DBC:
    """Index records without retaining millions of unpacked integer objects."""

    def __init__(self, path, fields, reference_hash=None):
        self.data = Path(path).read_bytes()
        self.hash = sha256(self.data)
        if reference_hash and self.hash != reference_hash:
            raise ValueError(f"Reference checksum mismatch: {path}")
        if len(self.data) < 20:
            raise ValueError(f"Truncated DBC: {path}")
        magic, count, actual_fields, record_size, strings = struct.unpack_from("<4s4I", self.data)
        if magic != b"WDBC" or actual_fields != fields or record_size != fields * 4:
            raise ValueError(f"Wrong DBC layout: {path}")
        self.strings = 20 + count * record_size
        if self.strings + strings != len(self.data):
            raise ValueError(f"Wrong DBC length: {path}")
        self.record = struct.Struct(f"<{fields}I")
        self.offsets = {}
        for offset in range(20, self.strings, record_size):
            record_id, = struct.unpack_from("<I", self.data, offset)
            if record_id in self.offsets:
                raise ValueError(f"Duplicate DBC ID {record_id}: {path}")
            self.offsets[record_id] = offset

    def get(self, record_id):
        offset = self.offsets.get(record_id)
        return self.record.unpack_from(self.data, offset) if offset is not None else None

    def name(self, record_id):
        row = self.get(record_id)
        if row is None:
            return None
        for offset in row[136:152]:
            if not offset:
                continue
            pos = self.strings + offset
            if pos >= len(self.data):
                raise ValueError(f"Invalid string offset for spell {record_id}")
            end = self.data.index(b"\0", pos)
            return self.data[pos:end].decode("utf-8", errors="replace")
        return None


def signed32(value):
    return value - 2**32 if value >= 2**31 else value


def spell_requirements(row):
    if row is None:
        return None
    return (row[18], *row[50:52], *map(signed32, row[52:60]),
            *row[60:68], *row[222:224])


def read_tsv(path, width):
    """Read exact numeric SELECT output; NULL denotes a partial SQL override."""
    result = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        parts = line.split("\t")
        if len(parts) != width:
            raise ValueError(f"{path}:{number}: expected {width} columns, got {len(parts)}")
        values = tuple(None if value == "NULL" else int(value) for value in parts)
        key = values[0]
        if key is None or key < 0 or key in result:
            raise ValueError(f"{path}:{number}: invalid or duplicate ID")
        result[key] = values[1:]
    return result


def overlay(base, override):
    if override is None:
        return base
    source = base if base is not None else (0,) * len(override)
    if len(source) != len(override):
        raise ValueError("SQL override width does not match DBC")
    return tuple(a if b is None else b for a, b in zip(source, override))


def associations(skill_dbc):
    return {key: skill_dbc.get(key)[1:3] for key in skill_dbc.offsets}


def profession_memberships(abilities):
    result = defaultdict(set)
    for skill, spell in abilities.values():
        if skill in PROFESSIONS and spell:
            result[spell].add(skill)
    return result


def describe(requirements):
    if requirements is None:
        return None
    return {
        "spell_focus": requirements[0],
        "tool_items": list(requirements[1:3]),
        "reagents": [
            {"slot": slot, "item": item, "count": count}
            for slot, (item, count) in enumerate(zip(requirements[3:11], requirements[11:19]), 1)
            if item or count
        ],
        "tool_categories": list(requirements[19:21]),
    }


def reagent_pairs(requirements):
    if requirements is None:
        return None
    return tuple(sorted((i, c) for i, c in zip(requirements[3:11], requirements[11:19]) if i or c))


def required_items(requirements):
    if requirements is None:
        return set()
    return {item for item in requirements[1:11] if item > 0}


def audit(reference_spell, reference_skills, server_spell, server_skills,
          spell_overrides, skill_overrides, item_ids, probe=20023):
    ref = profession_memberships(associations(reference_skills))
    file_abilities = associations(server_skills)
    file = profession_memberships(file_abilities)
    for record_id, override in skill_overrides.items():
        file_abilities[record_id] = overlay(file_abilities.get(record_id), override)
    loaded = profession_memberships(file_abilities)
    profession_counts = {skill: Counter() for skill in PROFESSIONS}
    counts = Counter()
    # Include zeroes so a clean profession is distinguishable from absent data.
    metrics = ("audited_spell_ids", "reference_spell_ids", "reference_material_item_spell_ids",
               "dbc_material_fields_differ", "loaded_material_fields_differ",
               "loaded_reagents_differ", "loaded_tools_or_focus_differ", "reagent_slot_order_differs",
               "missing_on_disk", "missing_after_sql", "no_reference_profession_spell",
               "dbc_skill_membership_differs", "loaded_skill_membership_differs",
               "sql_override_present", "sql_overlay_corrects_dbc", "sql_overlay_introduces_difference",
               "sql_overlay_still_differs", "loaded_item_template_missing", "reference_item_template_missing")
    counts.update({key: 0 for key in metrics})
    for count in profession_counts.values():
        count.update({key: 0 for key in metrics})
    details = []
    probe_detail = None

    for spell_id in sorted(set(ref) | set(file) | set(loaded) | {probe}):
        ref_members = ref.get(spell_id, set())
        file_members = file.get(spell_id, set())
        loaded_members = loaded.get(spell_id, set())
        skills = ref_members | file_members | loaded_members
        expected = spell_requirements(reference_spell.get(spell_id))
        disk = spell_requirements(server_spell.get(spell_id))
        sql = spell_overrides.get(spell_id)
        effective = overlay(disk, sql)
        # A server-only/custom profession ability needs review, never an invented baseline.
        comparable = bool(ref_members and expected is not None)
        flags = []
        if not comparable:
            flags.append("no_reference_profession_spell")
        if ref_members != file_members:
            flags.append("dbc_skill_membership_differs")
        if ref_members != loaded_members:
            flags.append("loaded_skill_membership_differs")
        if disk is None:
            flags.append("missing_on_disk")
        if effective is None:
            flags.append("missing_after_sql")
        if comparable and disk is not None and disk != expected:
            flags.append("dbc_material_fields_differ")
        if comparable and effective is not None and effective != expected:
            flags.append("loaded_material_fields_differ")
            if reagent_pairs(effective) != reagent_pairs(expected):
                flags.append("loaded_reagents_differ")
            elif effective[3:19] != expected[3:19]:
                flags.append("reagent_slot_order_differs")
            if effective[:3] != expected[:3] or effective[19:21] != expected[19:21]:
                flags.append("loaded_tools_or_focus_differ")
        if sql is not None:
            if comparable and effective != expected:
                flags.append("sql_overlay_still_differs")
            if comparable and disk != expected and effective == expected:
                flags.append("sql_overlay_corrects_dbc")
            if comparable and disk == expected and effective != expected:
                flags.append("sql_overlay_introduces_difference")
        missing_items = sorted(required_items(effective) - item_ids)
        missing_expected = sorted(required_items(expected) - item_ids) if comparable else []
        if missing_items:
            flags.append("loaded_item_template_missing")
        if missing_expected:
            flags.append("reference_item_template_missing")

        detail = {
            "spell_id": spell_id,
            "name": reference_spell.name(spell_id) or server_spell.name(spell_id),
            "reference_professions": [PROFESSIONS[s] for s in sorted(ref_members)],
            "disk_professions": [PROFESSIONS[s] for s in sorted(file_members)],
            "loaded_professions": [PROFESSIONS[s] for s in sorted(loaded_members)],
            "reference": describe(expected),
            "server_dbc": describe(disk),
            "sql_override_present": sql is not None,
            "loaded_from_dbc_and_sql": describe(effective),
            "flags": flags,
            "missing_loaded_item_ids": missing_items,
            "missing_reference_item_ids": missing_expected,
        }
        if spell_id == probe:
            probe_detail = detail
        if not skills:
            continue
        keys = ["audited_spell_ids", *flags]
        if comparable:
            keys.append("reference_spell_ids")
        if comparable and required_items(expected):
            keys.append("reference_material_item_spell_ids")
        if sql is not None:
            keys.append("sql_override_present")
        counts.update(keys)
        for skill in skills:
            profession_counts[skill].update(keys)
        if flags:
            details.append(detail)

    return {
        "summary": dict(counts),
        "by_profession": {PROFESSIONS[skill]: dict(profession_counts[skill]) for skill in PROFESSIONS},
        "probe": probe_detail,
        "differences": details,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sql", choices=SQL, help="Print a read-only snapshot query and exit")
    parser.add_argument("--server-dir", type=Path)
    parser.add_argument("--reference-dir", type=Path)
    parser.add_argument("--spell-overrides", type=Path)
    parser.add_argument("--skill-overrides", type=Path)
    parser.add_argument("--item-ids", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--probe-spell", type=int, default=20023)
    args = parser.parse_args()
    if args.sql:
        print(SQL[args.sql] + ";")
        return
    needed = ("server_dir", "reference_dir", "spell_overrides", "skill_overrides", "item_ids", "report")
    if any(getattr(args, attr) is None for attr in needed):
        parser.error("A full audit requires both DBC directories, all three SQL snapshots, and a new JSON report")
    ref_spell = DBC(args.reference_dir / "Spell.dbc", 234, REFERENCE_HASHES["Spell.dbc"])
    ref_ability = DBC(args.reference_dir / "SkillLineAbility.dbc", 14, REFERENCE_HASHES["SkillLineAbility.dbc"])
    live_spell = DBC(args.server_dir / "Spell.dbc", 234)
    live_ability = DBC(args.server_dir / "SkillLineAbility.dbc", 14)
    spells = read_tsv(args.spell_overrides, 1 + len(SPELL_COLUMNS))
    abilities = read_tsv(args.skill_overrides, 3)
    items = read_tsv(args.item_ids, 1)
    if not items:
        raise ValueError("Empty item-template snapshot; refusing to claim a full audit")
    result = audit(ref_spell, ref_ability, live_spell, live_ability, spells, abilities, set(items), args.probe_spell)
    result["input_sha256"] = {
        "reference/Spell.dbc": ref_spell.hash, "reference/SkillLineAbility.dbc": ref_ability.hash,
        "server/Spell.dbc": live_spell.hash, "server/SkillLineAbility.dbc": live_ability.hash,
        "spell-overrides.tsv": sha256(args.spell_overrides.read_bytes()),
        "skill-overrides.tsv": sha256(args.skill_overrides.read_bytes()),
        "item-ids.tsv": sha256(args.item_ids.read_bytes()),
    }
    result["source_note"] = "Models DBC plus database overlays at load; runtime script changes require separate verification."
    with args.report.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2)
        out.write("\n")
    print(json.dumps({key: value for key, value in result.items() if key != "differences"}, indent=2))
    print(f"Detailed report: {args.report}")


if __name__ == "__main__":
    main()
