#!/usr/bin/env python3
"""Stage a narrow 3.3.5a profession Spell.dbc repair from a reviewed audit."""

import argparse
import json
from pathlib import Path
import struct
import tempfile

from audit_profession_reagents import (
    DBC, REFERENCE_HASHES, SPELL_COLUMNS, audit, read_tsv, sha256,
    spell_requirements,
)

# Only focus, required tools, reagent IDs/counts and required tool categories.
MATERIAL_FIELDS = (18, *range(50, 68), 222, 223)
ALLOWED_FLAGS = {
    "dbc_material_fields_differ", "loaded_material_fields_differ",
    "loaded_reagents_differ", "loaded_tools_or_focus_differ",
    "reagent_slot_order_differs",
}
REQUIRED_FLAGS = {"dbc_material_fields_differ", "loaded_material_fields_differ"}


def checked_audit(report, hashes, reference, ref_skill, server, server_skill,
                  spells, abilities, items):
    if not items:
        raise ValueError("Empty item-template snapshot")
    if report.get("input_sha256") != hashes:
        raise ValueError("Input checksums differ from the reviewed report; re-audit")
    probe = report["probe"]["spell_id"]
    before = audit(reference, ref_skill, server, server_skill,
                   spells, abilities, items, probe)
    if any(report.get(key) != value for key, value in before.items()):
        raise ValueError("Reproduced audit differs from the reviewed report")
    # Never use this binary-only repair to address SQL or membership changes.
    summary = before["summary"]
    blocked = {key: count for key, count in summary.items()
               if count and key not in ALLOWED_FLAGS
               and key not in {"audited_spell_ids", "reference_spell_ids",
                               "reference_material_item_spell_ids"}}
    if blocked:
        raise ValueError(f"Audit requires manual review before repair: {blocked}")
    if summary["audited_spell_ids"] != summary["reference_spell_ids"]:
        raise ValueError("Not all audited spells have a reference")
    selected = set()
    for diff in before["differences"]:
        flags = set(diff["flags"])
        if (not REQUIRED_FLAGS <= flags or not flags <= ALLOWED_FLAGS
                or diff["sql_override_present"]):
            raise ValueError(f"Not an eligible binary-only repair: {diff['spell_id']}")
        selected.add(diff["spell_id"])
    if (not selected or len(selected) != len(before["differences"])
            or len(selected) != summary["dbc_material_fields_differ"]
            or len(selected) != summary["loaded_material_fields_differ"]):
        raise ValueError("No repair needed or inconsistent spell selection")
    return before, selected, probe


def patch_bytes(reference, server, selected):
    staged = bytearray(server.data)
    for spell_id in selected:
        current = server.get(spell_id)
        expected = reference.get(spell_id)
        if current is None or expected is None:
            raise ValueError(f"Missing source record: {spell_id}")
        for index in MATERIAL_FIELDS:
            if current[index] != expected[index]:
                struct.pack_into("<I", staged, server.offsets[spell_id] + index * 4,
                                 expected[index])
    return staged


def verify_preservation(reference, server, staged, selected):
    """Prove every unselected row, header and string byte was preserved."""
    if (len(staged) != len(server.data) or staged[:20] != server.data[:20]
            or staged[server.strings:] != server.data[server.strings:]):
        raise ValueError("DBC header, length or string-block change")
    changed_spells = set()
    changed_fields = 0
    size = server.record.size
    for spell_id, offset in server.offsets.items():
        if staged[offset:offset + size] == server.data[offset:offset + size]:
            continue
        if spell_id not in selected:
            raise ValueError(f"Unexpected change to spell {spell_id}")
        current = server.get(spell_id)
        patched = server.record.unpack_from(staged, offset)
        expected = reference.get(spell_id)
        changed = {i for i, (old, new) in enumerate(zip(current, patched)) if old != new}
        if (not changed <= set(MATERIAL_FIELDS)
                or spell_requirements(patched) != spell_requirements(expected)):
            raise ValueError(f"Unexpected fields or incomplete repair: {spell_id}")
        changed_spells.add(spell_id)
        changed_fields += len(changed)
    if changed_spells != selected:
        raise ValueError("Patched spell IDs do not match the reviewed selection")
    return changed_fields


def prepare(report, hashes, reference, ref_skill, server, server_skill,
            spells, abilities, items):
    before, selected, probe = checked_audit(
        report, hashes, reference, ref_skill, server, server_skill, spells, abilities, items,
    )
    staged = patch_bytes(reference, server, selected)
    changed_fields = verify_preservation(reference, server, staged, selected)
    # Reparse the staged binary itself and run the entire audit again.
    with tempfile.TemporaryDirectory(prefix="profession-repair-") as tmp:
        stage_path = Path(tmp) / "Spell.dbc"
        stage_path.write_bytes(staged)
        repaired = DBC(stage_path, 234)
        after = audit(reference, ref_skill, repaired, server_skill,
                      spells, abilities, items, probe)
    if after["differences"]:
        raise ValueError("Post-repair audit still reports differences")
    for key in ("audited_spell_ids", "reference_spell_ids", "reference_material_item_spell_ids"):
        if after["summary"][key] != before["summary"][key]:
            raise ValueError(f"Post-repair audit changed coverage: {key}")
    if after["probe"]["reference"] != after["probe"]["loaded_from_dbc_and_sql"]:
        raise ValueError("Post-repair probe still differs from reference")
    receipt = {
        "input_sha256": hashes,
        "staged_spell_sha256": sha256(staged),
        "patched_spell_count": len(selected),
        "changed_32bit_field_count": changed_fields,
        "preservation_check": "passed",
        "before_summary": before["summary"],
        "after_summary": after["summary"],
        "after_by_profession": after["by_profession"],
        "after_probe": after["probe"],
    }
    return staged, receipt


def write_outputs(output, receipt_path, staged, receipt):
    # Exclusive creation: never replace a live, existing or symlinked file.
    created = []
    try:
        with output.open("xb") as file:
            created.append(output)
            file.write(staged)
        if sha256(output.read_bytes()) != receipt["staged_spell_sha256"]:
            raise ValueError("Staged output checksum mismatch")
        with receipt_path.open("x", encoding="utf-8") as file:
            created.append(receipt_path)
            json.dump(receipt, file, indent=2)
            file.write("\n")
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("server-dir", "reference-dir", "spell-overrides", "skill-overrides",
                 "item-ids", "reviewed-report", "output", "receipt"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists() or args.receipt.exists() or args.output.resolve() == args.receipt.resolve():
        parser.error("Choose two distinct, new output paths")
    reference = DBC(args.reference_dir / "Spell.dbc", 234, REFERENCE_HASHES["Spell.dbc"])
    ref_skill = DBC(args.reference_dir / "SkillLineAbility.dbc", 14,
                    REFERENCE_HASHES["SkillLineAbility.dbc"])
    server = DBC(args.server_dir / "Spell.dbc", 234)
    server_skill = DBC(args.server_dir / "SkillLineAbility.dbc", 14)
    hashes = {
        "reference/Spell.dbc": reference.hash, "reference/SkillLineAbility.dbc": ref_skill.hash,
        "server/Spell.dbc": server.hash, "server/SkillLineAbility.dbc": server_skill.hash,
    }
    snapshots = ((args.spell_overrides, "spell-overrides.tsv", 1 + len(SPELL_COLUMNS)),
                 (args.skill_overrides, "skill-overrides.tsv", 3),
                 (args.item_ids, "item-ids.tsv", 1))
    parsed = []
    for path, key, width in snapshots:
        hashes[key] = sha256(path.read_bytes())
        parsed.append(read_tsv(path, width))
        if sha256(path.read_bytes()) != hashes[key]:
            raise ValueError(f"Snapshot changed while reading: {path}")
    report = json.loads(args.reviewed_report.read_text(encoding="utf-8"))
    staged, receipt = prepare(report, hashes, reference, ref_skill, server, server_skill,
                              parsed[0], parsed[1], set(parsed[2]))
    write_outputs(args.output, args.receipt, staged, receipt)
    print(f"Patched spells: {receipt['patched_spell_count']}")
    print(f"Changed fields: {receipt['changed_32bit_field_count']}")
    print(f"Staged SHA256: {receipt['staged_spell_sha256']}")
    print("Post-repair audit: zero differences; all unrelated bytes preserved")
    print(f"Receipt: {args.receipt}")
    print("Staged only. No live files or SQL modified.")


if __name__ == "__main__":
    main()
