"""Test staging and fail-closed preservation without real client data."""

import copy
from pathlib import Path
import sys
import tempfile
import unittest

from test_profession_reagent_audit import SCRIPTS, spell, ability, write_dbc

sys.path.insert(0, str(SCRIPTS))
import repair_profession_reagents as repair


class ProfessionRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        refs = [spell(20023, [(16202, 2), (8153, 2)], categories=[9]),
                spell(3001, [(222, 1)], focus=0, tools=[111]),
                spell(5000, [(777, 2)])]
        live = [spell(3001, [(222, 1)], focus=1589, tools=[112]),
                spell(20023, [(16203, 8)], categories=[9]),
                spell(5000, [(999, 4)]), spell(9000, [(333, 5)])]
        # Preserve intentional non-material customization and differing row order.
        live[1][25] = 0xDEADBEEF
        live[0][224] = 42
        self.reference = write_dbc(self.folder / "reference", 234, refs)
        self.server = write_dbc(self.folder / "server", 234, live)
        abilities = [ability(1, 333, 20023), ability(2, 773, 3001)]
        self.ref_skill = write_dbc(self.folder / "ref_skill", 14, abilities)
        self.server_skill = write_dbc(self.folder / "server_skill", 14, abilities)
        self.items = {16202, 16203, 8153, 222, 111, 112}
        self.hashes = {"server/Spell.dbc": self.server.hash}
        self.report = self.audit({}, {}, self.items)

    def audit(self, spells, abilities, items):
        result = repair.audit(self.reference, self.ref_skill, self.server, self.server_skill,
                              spells, abilities, items)
        result["input_sha256"] = self.hashes
        return result

    def prepare(self, report=None, spells=None, abilities=None, items=None):
        return repair.prepare(
            self.report if report is None else report, self.hashes,
            self.reference, self.ref_skill, self.server, self.server_skill,
            spells or {}, abilities or {}, self.items if items is None else items,
        )

    def test_complete_stage_and_preservation(self):
        staged, receipt = self.prepare()
        self.assertEqual(receipt["patched_spell_count"], 2)
        self.assertEqual(receipt["after_summary"]["loaded_material_fields_differ"], 0)
        self.assertEqual(receipt["after_summary"]["audited_spell_ids"], 2)
        self.assertEqual(receipt["after_probe"]["reference"]["reagents"],
                         [{"slot": 1, "item": 16202, "count": 2},
                          {"slot": 2, "item": 8153, "count": 2}])
        output, record = self.folder / "staged", self.folder / "receipt.json"
        repair.write_outputs(output, record, staged, receipt)
        patched = repair.DBC(output, 234)
        self.assertEqual(patched.get(20023)[25], 0xDEADBEEF)
        self.assertEqual(patched.get(3001)[224], 42)
        self.assertEqual(patched.get(5000), self.server.get(5000))
        self.assertEqual(patched.get(9000), self.server.get(9000))
        self.assertEqual(list(patched.offsets), list(self.server.offsets))
        self.assertEqual(patched.data[patched.strings:], self.server.data[self.server.strings:])
        self.assertEqual((self.folder / "server").read_bytes(), self.server.data)
        self.assertEqual(receipt["staged_spell_sha256"], patched.hash)
        with self.assertRaises(FileExistsError):
            repair.write_outputs(output, record, staged, receipt)
        self.assertEqual(output.read_bytes(), staged)

    def test_stale_or_edited_review_rejected(self):
        stale = copy.deepcopy(self.report)
        stale["input_sha256"]["server/Spell.dbc"] = "bad"
        with self.assertRaisesRegex(ValueError, "checksums"):
            self.prepare(stale)
        edited = copy.deepcopy(self.report)
        edited["differences"].pop()
        with self.assertRaisesRegex(ValueError, "Reproduced audit"):
            self.prepare(edited)

    def test_sql_override_rejected_even_if_unchanged(self):
        spells = {20023: (None,) * len(repair.SPELL_COLUMNS)}
        report = self.audit(spells, {}, self.items)
        with self.assertRaisesRegex(ValueError, "manual review"):
            self.prepare(report, spells=spells)

    def test_missing_reference_items_and_changed_membership_rejected(self):
        items = self.items - {8153}
        with self.assertRaisesRegex(ValueError, "manual review"):
            self.prepare(self.audit({}, {}, items), items=items)
        abilities = {10: (185, 9000)}
        with self.assertRaisesRegex(ValueError, "manual review"):
            self.prepare(self.audit({}, abilities, self.items), abilities=abilities)

    def test_independent_verifier_rejects_corrupt_unrelated_bytes(self):
        selected = {20023, 3001}
        original = repair.patch_bytes(self.reference, self.server, selected)
        for offset in (0, self.server.strings, self.server.offsets[20023] + 25 * 4,
                       self.server.offsets[9000] + 25 * 4,
                       self.server.offsets[3001] + 18 * 4):
            bad = bytearray(original)
            bad[offset] ^= 1
            with self.assertRaises(ValueError):
                repair.verify_preservation(self.reference, self.server, bad, selected)

    def test_failed_receipt_creation_does_not_leave_output(self):
        staged, receipt = self.prepare()
        output, record = self.folder / "staged", self.folder / "receipt.json"
        record.write_text("preserve")
        with self.assertRaises(FileExistsError):
            repair.write_outputs(output, record, staged, receipt)
        self.assertFalse(output.exists())
        self.assertEqual(record.read_text(), "preserve")


if __name__ == "__main__":
    unittest.main()
