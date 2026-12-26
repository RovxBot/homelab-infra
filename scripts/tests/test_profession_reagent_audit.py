"""Exercise the profession audit without a running realm or proprietary DBC data."""

import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "apps/wotlk/fixes/scripts"
spec = importlib.util.spec_from_file_location("profession_audit", SCRIPTS / "audit_profession_reagents.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def spell(spell_id, reagents=(), tools=(), focus=0, categories=()):
    row = [0] * 234
    row[0] = spell_id
    row[18] = focus
    row[50:50 + len(tools)] = tools
    for slot, (item, count) in enumerate(reagents):
        row[52 + slot] = item
        row[60 + slot] = count
    row[136] = 1
    row[222:222 + len(categories)] = categories
    return row


def ability(record_id, skill, spell_id):
    return [record_id, skill, spell_id] + [0] * 11


def write_dbc(path, fields, rows):
    strings = b"\0Fixture\0"
    path.write_bytes(struct.pack("<4s4I", b"WDBC", len(rows), fields, fields * 4, len(strings)) +
                     b"".join(struct.pack(f"<{fields}I", *row) for row in rows) + strings)
    return audit.DBC(path, fields)


class ProfessionAuditTests(unittest.TestCase):
    def test_compares_reagents_tools_missing_rows_and_sql_overlays(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            refs = [
                spell(20023, [(16202, 2), (8153, 2)], tools=[111]),
                spell(3001, [(222, 2)], focus=3),
                spell(3002, [(333, 1)], categories=[2]),
                spell(3003, [(444, 3)]),
                spell(3004, [(555, 2), (666, 1)]),
                spell(3005, [(777, 1)]),
                spell(3006),
            ]
            skills = [333, 186, 171, 197, 202, 129, 185]
            ref_abilities = [ability(i+1, skill, row[0]) for i, (skill, row) in enumerate(zip(skills, refs))]
            reference = write_dbc(folder / "ref-spell", 234, refs)
            ref_skill = write_dbc(folder / "ref-skill", 14, ref_abilities)
            live_rows = [
                spell(20023, [(16203, 8)], tools=[111]),
                refs[1],
                spell(3002, [(333, 2)], categories=[3]),
                spell(3004, [(666, 1), (555, 2)]),
                refs[5],
                spell(3006, [(888, 1)]),
                spell(90000, [(999, 1)]),
            ]
            live = write_dbc(folder / "live-spell", 234, live_rows)
            live_skill = write_dbc(folder / "live-skill", 14, ref_abilities + [ability(10, 165, 90000)])
            hashes = [audit.sha256(x.data) for x in (reference, ref_skill, live, live_skill)]
            db_override = {
                3001: audit.spell_requirements(spell(3001, [(222, 3)], focus=4)),
                3002: audit.spell_requirements(refs[2]),
            }
            # Replace an existing association by record ID, not append.
            skill_override = {6: (164, 3005)}
            result = audit.audit(reference, ref_skill, live, live_skill, db_override, skill_override,
                                 {16202, 16203, 8153, 111, 222, 333, 444, 555, 666, 777, 888})
            details = {entry["spell_id"]: entry for entry in result["differences"]}
            self.assertEqual(result["probe"]["reference"]["reagents"][0]["item"], 16202)
            self.assertIn("dbc_material_fields_differ", details[20023]["flags"])
            self.assertIn("loaded_reagents_differ", details[20023]["flags"])
            self.assertIn("sql_overlay_introduces_difference", details[3001]["flags"])
            self.assertIn("loaded_tools_or_focus_differ", details[3001]["flags"])
            self.assertIn("sql_overlay_corrects_dbc", details[3002]["flags"])
            self.assertNotIn("loaded_material_fields_differ", details[3002]["flags"])
            self.assertIn("missing_after_sql", details[3003]["flags"])
            self.assertIn("reagent_slot_order_differs", details[3004]["flags"])
            self.assertNotIn("loaded_reagents_differ", details[3004]["flags"])
            self.assertIn("loaded_skill_membership_differs", details[3005]["flags"])
            self.assertIn("loaded_reagents_differ", details[3006]["flags"])
            self.assertIn("no_reference_profession_spell", details[90000]["flags"])
            self.assertEqual(details[90000]["missing_loaded_item_ids"], [999])
            self.assertEqual(set(result["by_profession"]), set(audit.PROFESSIONS.values()))
            self.assertEqual(result["summary"]["audited_spell_ids"], 8)
            self.assertEqual(hashes, [audit.sha256(x.data) for x in (reference, ref_skill, live, live_skill)])

    def test_rejects_bad_layout_and_snapshot_instead_of_silently_ignoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "bad.dbc"
            db.write_bytes(b"bad")
            with self.assertRaises(ValueError):
                audit.DBC(db, 234)
            tsv = folder / "sql.tsv"
            tsv.write_text("1\t2\t3\n1\t2\t4\n")
            with self.assertRaises(ValueError):
                audit.read_tsv(tsv, 3)
            tsv.write_text("1\tNULL\t3\n")
            self.assertEqual(audit.read_tsv(tsv, 3), {1: (None, 3)})
            self.assertEqual(audit.overlay((2, 4), (None, 3)), (2, 3))
            with self.assertRaises(ValueError):
                audit.read_tsv(tsv, 2)


if __name__ == "__main__":
    unittest.main()
