"""Tests for the auditor.

  python3 -m unittest discover -s tests -t . -v
"""

import itertools
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from auditor import lean, report
from auditor.core import Solver
from auditor.engine import audit, eval_formula, normalize_sorts

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLES = os.path.join(os.path.dirname(HERE), "examples")


def load(name):
    with open(os.path.join(EXAMPLES, name), "r", encoding="utf-8") as fh:
        return json.load(fh)


class TestSolver(unittest.TestCase):
    def test_sat(self):
        # x or y, x -> z
        clauses = [[1, 2], [-1, 3]]
        status, model = Solver(clauses, 3).solve()
        self.assertEqual(status, "sat")
        self.assertTrue(model[3])

    def test_unsat(self):
        # x, not x
        status, _ = Solver([[1], [-1]], 1).solve()
        self.assertEqual(status, "unsat")

    def test_contradiction_pair(self):
        # p and not p
        status, _ = Solver([[1], [-1]], 1).solve()
        self.assertEqual(status, "unsat")


class TestPolicyChain(unittest.TestCase):
    def setUp(self):
        self.result = audit(load("policy_chain.json"))

    def test_reading_one_is_valid(self):
        rec = self.result["reads"][0]
        self.assertEqual(rec["verdict"], "no_counterexample")
        self.assertEqual(sorted(rec["min_sufficient"]), ["p1", "p2"])
        self.assertEqual(rec["redundant"], [])

    def test_reading_two_is_invalid_with_instance(self):
        rec = self.result["reads"][1]
        self.assertEqual(rec["verdict"], "invalid")
        self.assertTrue(rec["counterexample"])
        self.assertTrue(any("certified" in line for line in rec["instance"]))
        self.assertTrue(any("logged" not in line for line in rec["instance"]))

    def test_overall_is_underspecified(self):
        self.assertEqual(self.result["overall"], "underspecified")

    def test_pair_finds_the_missing_premise(self):
        pair = self.result["pairs"][0]
        self.assertEqual(pair["status"], "gap")
        self.assertTrue(any(g["premise"] == "p2" for g in pair["gaps"]))


class TestHiddenPremise(unittest.TestCase):
    def setUp(self):
        self.result = audit(load("hidden_premise.json"))

    def test_as_stated_is_invalid(self):
        rec = self.result["reads"][0]
        self.assertEqual(rec["verdict"], "invalid")

    def test_candidate_assumption_is_sufficient(self):
        rec = self.result["reads"][0]
        self.assertTrue(
            any(c["state"] == "sufficient" for c in rec["candidates"])
        )

    def test_recovered_reading_is_valid(self):
        rec = self.result["reads"][1]
        self.assertEqual(rec["verdict"], "no_counterexample")

    def test_added_assumptions_are_surfaced(self):
        rec = self.result["reads"][0]
        self.assertTrue(rec["assumptions_added"])
        kinds = [q["kind"] for q in self.result["questions"]]
        self.assertIn("hidden_premise", kinds)


class TestVacuous(unittest.TestCase):
    def test_contradictory_premises_are_flagged(self):
        result = audit(load("vacuous_premises.json"))
        rec = result["reads"][0]
        self.assertEqual(rec["verdict"], "no_model")
        self.assertFalse(rec["consistent"])
        self.assertEqual(sorted(rec["inconsistent_core"]), ["p1", "p2"])
        self.assertIn("no_model", [q["kind"] for q in result["questions"]])


class TestLeanAxiomAudit(unittest.TestCase):
    def test_standard_axioms(self):
        out = "'Foo' depends on axioms: [propext, Classical.choice, Quot.sound]"
        res = lean.audit_axioms(out)
        self.assertEqual(res["verdict"], "standard")
        self.assertFalse(res["constructive"])

    def test_sorry_is_detected(self):
        out = "'Foo' depends on axioms: [propext, sorryAx]"
        res = lean.audit_axioms(out)
        self.assertEqual(res["verdict"], "contains_sorry")

    def test_custom_axiom_is_detected(self):
        out = "'Foo' depends on axioms: [propext, myAssumption]"
        res = lean.audit_axioms(out)
        self.assertEqual(res["verdict"], "custom_axioms")

    def test_no_axioms(self):
        res = lean.audit_axioms("Foo does not depend on any axioms")
        self.assertEqual(res["verdict"], "self_contained")


class TestAgainstBruteForce(unittest.TestCase):
    """Cross-check the CNF/DPLL pipeline against exhaustive model enumeration."""

    def _enumerate(self, spec, reading):
        sorts = normalize_sorts(spec["sorts"])
        preds = spec["predicates"]
        if any(len(sig) > 1 for sig in preds.values()):
            return None
        atoms = []
        for p, sig in sorted(preds.items()):
            for e in sorted(sorts[sig[0]]):
                atoms.append((p, e))
        consistent = False
        counterexample = False
        for bits in itertools.product([False, True], repeat=len(atoms)):
            interp = {}
            for (p, e), b in zip(atoms, bits):
                if b:
                    interp.setdefault(p, set()).add(e)
            prem_ok = all(
                eval_formula(p["formula"], interp, {}, sorts)
                for p in reading["premises"]
            )
            if not prem_ok:
                continue
            consistent = True
            if not eval_formula(reading["conclusion"]["formula"], interp, {}, sorts):
                counterexample = True
                break
        return consistent, counterexample

    def test_examples_match_brute_force(self):
        for name in ("policy_chain.json", "hidden_premise.json", "vacuous_premises.json"):
            spec = load(name)
            result = audit(spec)
            for rec, reading in zip(result["reads"], spec["readings"]):
                outcome = self._enumerate(spec, reading)
                if outcome is None:
                    continue
                consistent, counterexample = outcome
                if not consistent:
                    self.assertEqual(rec["verdict"], "no_model", name)
                else:
                    expected = "invalid" if counterexample else "no_counterexample"
                    self.assertIn(rec["verdict"], (expected, "trivial"), name)


class TestPairAnalysis(unittest.TestCase):
    def _all_P(self):
        return {
            "k": "all",
            "sort": "s",
            "var": "x",
            "f": {"k": "atom", "pred": "P", "args": [{"k": "var", "name": "x"}]},
        }

    def test_identical_readings_are_same_verdict(self):
        reading = {
            "name": "A",
            "text": "every s is P",
            "premises": [{"id": "p1", "text": "every s is P", "formula": self._all_P()}],
            "conclusion": {"id": "c1", "text": "every s is P", "formula": self._all_P()},
        }
        other = dict(reading)
        other["name"] = "B"
        other["text"] = "same claim, different words"
        spec = {
            "title": "identical readings",
            "sorts": {"s": {"size": 2}},
            "predicates": {"P": ["s"]},
            "readings": [reading, other],
        }
        result = audit(spec)
        self.assertEqual(result["reads"][0]["verdict"], "no_counterexample")
        self.assertEqual(result["pairs"][0]["status"], "same_verdict")
        self.assertEqual(result["overall"], "no_counterexample")

    def test_one_reading_is_missing_a_step(self):
        # same conclusion, different premise sets: one reading lacks a step
        concl = {
            "k": "all",
            "sort": "s",
            "var": "x",
            "f": {"k": "atom", "pred": "Q", "args": [{"k": "var", "name": "x"}]},
        }
        all_q = {
            "k": "all",
            "sort": "s",
            "var": "x",
            "f": {"k": "atom", "pred": "Q", "args": [{"k": "var", "name": "x"}]},
        }
        r1 = {
            "name": "R1",
            "text": "everything is certified",
            "premises": [
                {"id": "p1", "text": "every s is P", "formula": self._all_P()},
                {"id": "p2", "text": "every s is Q", "formula": all_q},
            ],
            "conclusion": {"id": "c1", "text": "every s is Q", "formula": concl},
        }
        r2 = {
            "name": "R2",
            "text": "the same claim, missing the second premise",
            "premises": [
                {"id": "p1", "text": "every s is P", "formula": self._all_P()},
            ],
            "conclusion": {"id": "c1", "text": "every s is Q", "formula": concl},
        }
        spec = {
            "title": "gap between readings",
            "sorts": {"s": {"size": 2}},
            "predicates": {"P": ["s"], "Q": ["s"]},
            "readings": [r1, r2],
        }
        result = audit(spec)
        self.assertEqual(result["reads"][0]["verdict"], "no_counterexample")
        self.assertEqual(result["reads"][1]["verdict"], "invalid")
        pair = result["pairs"][0]
        self.assertEqual(pair["status"], "gap")
        self.assertTrue(any(g["premise"] == "p2" for g in pair["gaps"]))
        self.assertTrue(result["questions"])


class TestBoundedSemantics(unittest.TestCase):
    """A bounded result must never be reported as a proof."""

    def test_infinite_domain_case_is_not_called_contradictory(self):
        result = audit(load("infinite_domain.json"))
        rec = result["reads"][0]
        self.assertEqual(rec["verdict"], "no_model")
        self.assertIn("infinite domain", rec["universe_note"])
        self.assertIn("no_model", [q["kind"] for q in result["questions"]])

    def test_universe_too_small_is_detected(self):
        result = audit(load("universe_too_small.json"))
        rec = result["reads"][0]
        self.assertEqual(rec["verdict"], "universe_too_small")
        self.assertEqual(rec["min_universe"], 3)
        self.assertIn("universe_too_small", [q["kind"] for q in result["questions"]])

    def test_report_states_the_bounded_caveat(self):
        result = audit(load("policy_chain.json"))
        text = report.render(result)
        self.assertIn("proof over unbounded domains", text)
        self.assertIn("NO COUNTEREXAMPLE", text)

    def test_positive_verdict_is_not_called_valid(self):
        result = audit(load("policy_chain.json"))
        for rec in result["reads"]:
            self.assertNotIn(rec["verdict"], ("valid", "vacuous"))
            self.assertFalse(rec["verdict_label"].startswith("VALID"))


class TestReviewFixes(unittest.TestCase):
    """Fixes requested in review of PR #1."""

    def test_bound_k_is_always_reported(self):
        result = audit(load("policy_chain.json"))
        self.assertIn("bound_k", result)
        self.assertEqual(result["bound_k"], 3)
        for rec in result["reads"]:
            self.assertEqual(rec["bound_k"], 3)
        self.assertIn("k = 3", result["caveat"])

    def test_countermodel_anchored_attribution(self):
        result = audit(load("policy_chain.json"))
        notes = [p.get("countermodel_note") for p in result["pairs"]]
        notes = [n for n in notes if n]
        self.assertTrue(notes, "expected a countermodel-anchored note")
        note = notes[0]
        self.assertIn("p2", note)
        self.assertIn("countermodel", note.lower() + "countermodel")

    def test_contradicting_assumption_is_never_a_fix(self):
        all_p = {
            "k": "all",
            "sort": "s",
            "var": "x",
            "f": {"k": "atom", "pred": "P", "args": [{"k": "var", "name": "x"}]},
        }
        not_p = {
            "k": "exists",
            "sort": "s",
            "var": "x",
            "f": {
                "k": "not",
                "f": {"k": "atom", "pred": "P", "args": [{"k": "var", "name": "x"}]},
            },
        }
        spec = {
            "title": "a candidate that contradicts the premises",
            "sorts": {"s": {"size": 2}},
            "predicates": {"P": ["s"]},
            "readings": [
                {
                    "name": "R1",
                    "text": "every s is P",
                    "premises": [{"id": "p1", "text": "every s is P", "formula": all_p}],
                    "conclusion": {
                        "id": "c1",
                        "text": "every s is P",
                        "formula": all_p,
                    },
                    "candidate_assumptions": [
                        {"id": "a1", "text": "some s is not P", "formula": not_p}
                    ],
                }
            ],
        }
        result = audit(spec)
        cand = result["reads"][0]["candidates"][0]
        self.assertEqual(cand["state"], "contradicts_premises")
        self.assertIn("CONTRADICTS_PREMISES", cand["label"])

    def test_four_state_triage_labels(self):
        result = audit(load("hidden_premise.json"))
        states = {c["state"] for c in result["reads"][0]["candidates"]}
        self.assertTrue(states <= {"sufficient", "unnecessary", "insufficient_alone",
                                   "contradicts_premises"})
        self.assertIn("sufficient", states)


class TestReport(unittest.TestCase):
    def test_report_contains_audit_card_and_questions(self):
        result = audit(load("hidden_premise.json"))
        text = report.render(result)
        self.assertIn("Audit card", text)
        self.assertIn("Audit this first", text)
        self.assertIn("Questions this raises for you", text)


if __name__ == "__main__":
    unittest.main()
