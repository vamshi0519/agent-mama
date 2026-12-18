"""Phase 03 / Milestone M003 verification tests.

Validates the 23-family, 556+ rule Tessent DRC Knowledge Base (drc_kb.json),
O(1) lookup by rule/occurrence ID and context, handling override policy checks,
and Visualizer callout rendering.
"""

from __future__ import annotations

import copy
import json
import unittest

from agent_mama.errors import DrcViolationError, KnowledgeError
from agent_mama.knowledge import (
    DEFAULT_DRC_KB_PATH,
    MIN_DRC_RULE_COUNT,
    VALID_DRC_FAMILIES,
    get_default_drc_kb,
    load_drc_kb,
    validate_drc_kb,
)


class TestPhase03DrcKB(unittest.TestCase):
    """Milestone M003 test suite."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_data = json.loads(DEFAULT_DRC_KB_PATH.read_text(encoding="utf-8"))
        cls.kb = get_default_drc_kb()

    def test_23_families_and_556_plus_rules_valid(self) -> None:
        self.assertTrue(DEFAULT_DRC_KB_PATH.is_file())
        errors = validate_drc_kb(self.raw_data, min_rules=MIN_DRC_RULE_COUNT)
        self.assertEqual(errors, [])
        self.assertEqual(self.kb.family_count, 23)
        self.assertEqual(set(self.kb.families.keys()), set(VALID_DRC_FAMILIES))
        self.assertGreaterEqual(self.kb.rule_count, 556)

    def test_rule_id_and_occurrence_lookup(self) -> None:
        c1 = self.kb.get_rule("C1")
        self.assertEqual(c1.rule_id, "C1")
        self.assertEqual(c1.family, "C")
        self.assertEqual(self.kb.get_rule("c1-1").rule_id, "C1")
        self.assertEqual(self.kb.get_rule("T3-12").rule_id, "T3")
        self.assertEqual(self.kb.get_rule("ASSERT1-1").rule_id, "ASSERT1")
        self.assertEqual(self.kb.get_rule("DFT_C10-3").rule_id, "DFT_C10")
        self.assertEqual(self.kb.get_rule("SSN_ICL4-1").rule_id, "SSN_ICL4")
        self.assertEqual(self.kb.get_rule("A12").number, 12)

        with self.assertRaises(KnowledgeError):
            self.kb.get_rule("BOGUS999")
        with self.assertRaises(KnowledgeError):
            self.kb.get_rule("   ")

    def test_family_and_fn_fp_fg_subprefix_lookup(self) -> None:
        fn_fp_fg = self.kb.get_rules_by_family("FN/FP/FG")
        fn_only = self.kb.get_rules_by_family("FN")
        fp_only = self.kb.get_rules_by_family("FP")
        fg_only = self.kb.get_rules_by_family("FG")

        self.assertTrue(all(r.prefix == "FN" for r in fn_only))
        self.assertTrue(all(r.prefix == "FP" for r in fp_only))
        self.assertTrue(all(r.prefix == "FG" for r in fg_only))
        self.assertEqual(len(fn_fp_fg), len(fn_only) + len(fp_only) + len(fg_only))
        self.assertGreaterEqual(len(fn_only), 9)
        self.assertGreaterEqual(len(fp_only), 13)
        self.assertGreaterEqual(len(fg_only), 8)

    def test_context_and_filtered_lookup(self) -> None:
        scan_rules = self.kb.get_rules_by_context("dft -scan")
        scan_ids = {r.rule_id for r in scan_rules}
        self.assertIn("C1", scan_ids)
        self.assertIn("S1", scan_ids)
        self.assertIn("T3", scan_ids)
        self.assertIn("FN1", scan_ids)  # '*' rules included

        edt_errors = self.kb.list_rules(context="dft -edt", default_handling="Error")
        edt_ids = {r.rule_id for r in edt_errors}
        self.assertIn("F1", edt_ids)
        self.assertIn("K1", edt_ids)

    def test_handling_override_policy(self) -> None:
        self.assertEqual(self.kb.validate_handling_override("C1", "warning"), "Warning")
        self.assertEqual(self.kb.validate_handling_override("C1", "Ignore"), "Ignore")

        # Fatal non-overridable rules must reject downgrades.
        with self.assertRaises(DrcViolationError):
            self.kb.validate_handling_override("G1", "Warning")
        with self.assertRaises(DrcViolationError):
            self.kb.validate_handling_override("P1", "Ignore")
        with self.assertRaises(DrcViolationError):
            self.kb.validate_handling_override("T9", "Note")

        with self.assertRaises(KnowledgeError):
            self.kb.validate_handling_override("C1", "BogusSeverity")

    def test_callout_rendering_and_help_formatting(self) -> None:
        full_callout = self.kb.render_callout(
            "T3-2",
            chain="chain0",
            instance="u_icg",
            pin="EN",
            detail="Enable tied to 0",
        )
        self.assertIn("[T3]", full_callout)
        self.assertIn("chain0", full_callout)
        self.assertIn("u_icg", full_callout)

        # Partial fields must fall back cleanly without KeyError.
        partial_callout = self.kb.render_callout("C1-1", instance="u_ff0")
        self.assertIn("[C1]", partial_callout)
        self.assertIn("u_ff0", partial_callout)
        self.assertIn("<pin>", partial_callout)

        help_text = self.kb.format_rule_help("S1")
        self.assertIn("Rule: S1", help_text)
        self.assertIn("Overridable: Yes", help_text)
        self.assertIn("Remediation:", help_text)

    def test_validator_catches_invalid_schema_and_policies(self) -> None:
        broken = copy.deepcopy(self.raw_data)
        del broken["families"]["XB"]
        errs = validate_drc_kb(broken)
        self.assertTrue(any("Family mismatch" in e for e in errs))

        broken2 = copy.deepcopy(self.raw_data)
        broken2["rules"]["G1"]["allowed_handlings"] = ["Error", "Ignore"]
        errs2 = validate_drc_kb(broken2)
        self.assertTrue(any("Non-overridable rule 'G1'" in e for e in errs2))

    def test_load_drc_kb_from_default_path(self) -> None:
        kb2 = load_drc_kb(DEFAULT_DRC_KB_PATH)
        self.assertEqual(kb2.family_count, 23)
        self.assertEqual(kb2.rule_count, self.kb.rule_count)


if __name__ == "__main__":
    unittest.main()
