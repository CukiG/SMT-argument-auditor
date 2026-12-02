#!/usr/bin/env python3
"""
Non-vacuous Z3 SMT argument auditor for LLM agents.
Implements:
  1. Dual-check entailment (Premises SAT AND Premises & ~Conclusion UNSAT)
  2. Minimal unsat-core extraction via assert_and_track
  3. Concrete countermodel extraction
  4. Non-trivial domain probe (catches silent 1-element sort collapses)
  5. Extensional consequence probing (ENTAILED / REFUTED / CONTINGENT)
  6. Multi-interpretation divergence detection
"""

from __future__ import annotations
import json
import re
import sys
from typing import Any

try:
    import z3
except ImportError:
    print(
        json.dumps(
            {
                "status": "DEPENDENCY_ERROR",
                "error": "z3-solver is not installed.",
                "fix": "Run: pip install z3-solver",
            },
            indent=2,
        )
    )
    sys.exit(1)


_COMMENT_RE = re.compile(r";[^\n]*")
_ASSERT_IN_DECL_RE = re.compile(r"\(\s*assert\b", re.IGNORECASE)
_SORT_DECL_RE = re.compile(r"\(\s*declare-sort\s+([^\s()]+)\s+0\s*\)")


def _strip_comments(smt: str) -> str:
    return _COMMENT_RE.sub("", smt)


def _unwrap_assert(smt: str) -> str:
    """Accept either a bare SMT-LIB2 boolean term or an (assert <term>) form."""
    s = smt.strip()
    if re.match(r"^\(\s*assert\b", s, re.IGNORECASE) and s.endswith(")"):
        inner = re.sub(r"^\(\s*assert\b", "", s, count=1, flags=re.IGNORECASE)
        return inner[:-1].strip()
    return s


def _serialize_model(model: z3.ModelRef) -> dict[str, Any]:
    """Convert a Z3 model into readable JSON, stripping internal tracking symbols."""
    assignments: dict[str, Any] = {}
    for decl in model.decls():
        name = decl.name()
        if name.startswith("__track_") or name.startswith("__nt_"):
            continue
        val = model[decl]
        if isinstance(val, z3.FuncInterp):
            entries = [
                f"({', '.join(str(a) for a in entry[:-1])}) -> {entry[-1]}"
                for entry in val.as_list()[:-1]
            ]
            else_val = val.else_value()
            assignments[name] = {
                "cases": entries,
                "else": str(else_val),
            }
        else:
            assignments[name] = str(val)

    universes: dict[str, list[str]] = {}
    try:
        for s in model.sorts():
            universes[str(s)] = [str(v) for v in model.get_universe(s)]
    except z3.Z3Exception:
        pass

    return {"assignments": assignments, "universes": universes}


def audit_claim(payload: dict[str, Any]) -> dict[str, Any]:
    """Audit a single formalization of premises, optional conclusion, and probes."""
    declarations = (payload.get("declarations") or "").strip()
    premises = payload.get("premises") or []
    conclusion = payload.get("conclusion")
    probes = payload.get("probes") or []
    timeout_ms = int(payload.get("timeout_ms", 5000))

    if not premises:
        return {
            "status": "INPUT_ERROR",
            "error": "At least one premise is required in 'premises'.",
        }

    if _ASSERT_IN_DECL_RE.search(_strip_comments(declarations)):
        return {
            "status": "INPUT_ERROR",
            "error": "Found '(assert ...)' inside 'declarations'. Move all assertions into 'premises' with IDs.",
        }

    # Identify zero-arity uninterpreted sorts for the non-triviality probe
    uninterp_sorts = _SORT_DECL_RE.findall(_strip_comments(declarations))
    nt_decls = []
    nt_asserts = []
    for sort_name in uninterp_sorts:
        nt_decls.append(f"(declare-const __nt_{sort_name}_1 {sort_name})")
        nt_decls.append(f"(declare-const __nt_{sort_name}_2 {sort_name})")
        nt_asserts.append(f"(assert (distinct __nt_{sort_name}_1 __nt_{sort_name}_2))")

    # Build one unified SMT-LIB2 script so parse_smt2_string resolves all symbols once
    assert_blocks: list[str] = []
    for idx, p in enumerate(premises):
        term = _unwrap_assert(p["smt"])
        assert_blocks.append(f"(assert {term})")

    has_conc = conclusion is not None and bool(str(conclusion.get("smt", "")).strip())
    if has_conc:
        assert_blocks.append(f"(assert {_unwrap_assert(conclusion['smt'])})")

    for pr in probes:
        assert_blocks.append(f"(assert {_unwrap_assert(pr['smt'])})")

    assert_blocks.extend(nt_asserts)

    full_script = "\n".join(
        [declarations, *nt_decls, *assert_blocks]
    )

    ctx = z3.Context()
    try:
        parsed = z3.parse_smt2_string(full_script, ctx=ctx)
    except z3.Z3Exception as exc:
        raw = exc.args[0] if exc.args else exc
        if isinstance(raw, bytes):
            error_text = raw.decode("utf-8", "replace")
        else:
            error_text = str(raw)
        return {
            "status": "SYNTAX_ERROR",
            "error": error_text.strip(),
            "hint": "Verify parentheses, declared symbols, and sort types in SMT-LIB2.",
        }

    n_p = len(premises)
    n_c = 1 if has_conc else 0
    n_pr = len(probes)
    expected_len = n_p + n_c + n_pr + len(nt_asserts)

    if len(parsed) != expected_len:
        return {
            "status": "INPUT_ERROR",
            "error": f"Expected {expected_len} assertions after parsing, got {len(parsed)}. Ensure each premise/probe is a single boolean expression.",
        }

    premise_exprs = [parsed[i] for i in range(n_p)]
    conc_expr = parsed[n_p] if has_conc else None
    probe_exprs = [parsed[n_p + n_c + i] for i in range(n_pr)]
    nt_exprs = [parsed[n_p + n_c + n_pr + i] for i in range(len(nt_asserts))]

    solver = z3.Solver(ctx=ctx)
    solver.set(unsat_core=True)
    solver.set("timeout", timeout_ms)

    track_to_id: dict[str, str] = {}
    for p, expr in zip(premises, premise_exprs):
        p_id = str(p.get("id") or f"premise_{len(track_to_id)+1}")
        tracker = z3.Bool(f"__track_{p_id}", ctx=ctx)
        track_to_id[str(tracker)] = p_id
        solver.assert_and_track(expr, tracker)

    # Guardrail 1: Non-vacuity check (Premises must be consistent on their own)
    prem_status = solver.check()
    if prem_status == z3.unsat:
        core = [track_to_id[str(t)] for t in solver.unsat_core() if str(t) in track_to_id]
        return {
            "status": "INCONSISTENT_PREMISES",
            "premises_satisfiable": False,
            "unsat_core": core,
            "message": "Premises are mutually contradictory. Entailment is vacuous until this conflict is resolved.",
        }
    if prem_status == z3.unknown:
        return {
            "status": "UNKNOWN",
            "stage": "premises_consistency",
            "reason": solver.reason_unknown(),
        }

    baseline_model = _serialize_model(solver.model())

    # Guardrail 2: Non-trivial universe check for uninterpreted sorts
    forced_singleton_sorts: list[str] = []
    for sort_name, nt_expr in zip(uninterp_sorts, nt_exprs):
        solver.push()
        solver.add(nt_expr)
        if solver.check() == z3.unsat:
            forced_singleton_sorts.append(sort_name)
        solver.pop()

    # Extensional consequence probing
    probe_results: dict[str, str] = {}
    for pr, pr_expr in zip(probes, probe_exprs):
        pr_id = str(pr.get("id", "probe"))
        solver.push()
        solver.add(pr_expr)
        sat_with = solver.check()
        solver.pop()

        solver.push()
        solver.add(z3.Not(pr_expr))
        sat_without = solver.check()
        solver.pop()

        if sat_with == z3.sat and sat_without == z3.unsat:
            probe_results[pr_id] = "ENTAILED"
        elif sat_with == z3.unsat and sat_without == z3.sat:
            probe_results[pr_id] = "REFUTED"
        elif sat_with == z3.sat and sat_without == z3.sat:
            probe_results[pr_id] = "CONTINGENT"
        else:
            probe_results[pr_id] = "UNKNOWN"

    result: dict[str, Any] = {
        "premises_satisfiable": True,
        "forced_singleton_sorts": forced_singleton_sorts,
    }
    if probe_results:
        result["probes"] = probe_results

    if not has_conc:
        result["status"] = "CONSISTENT"
        result["sample_model"] = baseline_model
        return result

    # Guardrail 3: Entailment check with minimal core / concrete countermodel
    conc_tracker = z3.Bool("__track___NOT_CONCLUSION__", ctx=ctx)
    solver.push()
    solver.assert_and_track(z3.Not(conc_expr), conc_tracker)
    entail_status = solver.check()

    if entail_status == z3.unsat:
        used_premises = [
            track_to_id[str(t)] for t in solver.unsat_core() if str(t) in track_to_id
        ]
        solver.pop()
        result.update(
            {
                "status": "VALID",
                "minimal_sufficient_premises": used_premises,
                "unused_premises": [
                    str(p.get("id"))
                    for p in premises
                    if str(p.get("id")) not in used_premises
                ],
            }
        )
        return result

    if entail_status == z3.sat:
        countermodel = _serialize_model(solver.model())
        solver.pop()
        result.update(
            {
                "status": "INVALID_COUNTEREXAMPLE",
                "countermodel": countermodel,
            }
        )
        return result

    reason = solver.reason_unknown()
    solver.pop()
    result.update({"status": "UNKNOWN", "stage": "entailment", "reason": reason})
    return result


def compare_interpretations(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Run competing formalizations in parallel logically and check whether
    the ambiguity changes the verdict (load-bearing divergence).
    """
    interpretations = payload.get("interpretations") or []
    if len(interpretations) < 2:
        return {
            "status": "INPUT_ERROR",
            "error": "'compare' mode requires at least 2 items in 'interpretations'.",
        }

    outcomes: list[dict[str, Any]] = []
    statuses: set[str] = set()
    for idx, interp in enumerate(interpretations):
        label = str(interp.get("label") or f"interpretation_{idx+1}")
        res = audit_claim(interp)
        statuses.add(res["status"])
        outcomes.append({"label": label, **res})

    return {
        "mode": "compare",
        "divergence_detected": len(statuses) > 1,
        "distinct_statuses": sorted(statuses),
        "results": outcomes,
    }


def run_self_test() -> dict[str, Any]:
    """Built-in verification suite exercising all guardrails."""
    # Test 1: Vacuous contradiction trap
    t1 = audit_claim(
        {
            "declarations": "(declare-sort S 0) (declare-fun A (S) Bool) (declare-fun B (S) Bool) (declare-const x S) (declare-const moon_cheese Bool)",
            "premises": [
                {"id": "p1_all_A_are_B", "smt": "(forall ((s S)) (=> (A s) (B s)))"},
                {"id": "p2_x_is_A", "smt": "(A x)"},
                {"id": "p3_x_not_B", "smt": "(not (B x))"},
                {"id": "p4_irrelevant", "smt": "(=> true true)"},
            ],
            "conclusion": {"id": "absurd", "smt": "moon_cheese"},
        }
    )

    # Test 2: Counterexample + extensional probes
    t2 = audit_claim(
        {
            "declarations": "(declare-sort System 0) (declare-fun X (System) Bool) (declare-fun Y (System) Bool)",
            "premises": [
                {"id": "p1_only_some", "smt": "(exists ((s System)) (and (X s) (Y s)))"},
            ],
            "conclusion": {
                "id": "c_all_X_are_Y",
                "smt": "(forall ((s System)) (=> (X s) (Y s)))",
            },
            "probes": [
                {"id": "exists_Y", "smt": "(exists ((s System)) (Y s))"},
                {"id": "exists_X_not_Y", "smt": "(exists ((s System)) (and (X s) (not (Y s))))"},
            ],
        }
    )

    # Test 3: Competing interpretations divergence tripwire
    t3 = compare_interpretations(
        {
            "interpretations": [
                {
                    "label": "strict_universal",
                    "declarations": "(declare-sort Student 0) (declare-fun Studies (Student) Bool) (declare-fun Passes (Student) Bool) (declare-const alex Student)",
                    "premises": [
                        {"id": "rule", "smt": "(forall ((s Student)) (=> (Studies s) (Passes s)))"},
                        {"id": "obs", "smt": "(Studies alex)"},
                    ],
                    "conclusion": {"id": "c", "smt": "(Passes alex)"},
                },
                {
                    "label": "defeasible_with_exception",
                    "declarations": "(declare-sort Student 0) (declare-fun Studies (Student) Bool) (declare-fun Passes (Student) Bool) (declare-fun AbsentExam (Student) Bool) (declare-const alex Student)",
                    "premises": [
                        {"id": "rule", "smt": "(forall ((s Student)) (=> (and (Studies s) (not (AbsentExam s))) (Passes s)))"},
                        {"id": "obs", "smt": "(Studies alex)"},
                    ],
                    "conclusion": {"id": "c", "smt": "(Passes alex)"},
                },
            ]
        }
    )

    passed = (
        t1["status"] == "INCONSISTENT_PREMISES"
        and set(t1["unsat_core"]) == {"p1_all_A_are_B", "p2_x_is_A", "p3_x_not_B"}
        and t2["status"] == "INVALID_COUNTEREXAMPLE"
        and t2["probes"]["exists_Y"] == "ENTAILED"
        and t2["probes"]["exists_X_not_Y"] == "CONTINGENT"
        and t3["divergence_detected"] is True
    )

    return {
        "self_test_passed": passed,
        "test_1_vacuity_guard": t1,
        "test_2_counterexample_and_probes": t2,
        "test_3_divergence_tripwire": t3,
    }


def main() -> None:
    if "--self-test" in sys.argv:
        report = run_self_test()
        print(json.dumps(report, indent=2))
        sys.exit(0 if report["self_test_passed"] else 1)

    raw = sys.stdin.read().strip()
    if not raw:
        print(
            json.dumps(
                {
                    "status": "INPUT_ERROR",
                    "error": "No JSON payload provided on stdin. Pass JSON or run with --self-test.",
                },
                indent=2,
            )
        )
        sys.exit(1)

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(json.dumps({"status": "JSON_ERROR", "error": str(exc)}, indent=2))
        sys.exit(1)

    mode = payload.get("mode", "audit")
    if mode == "compare":
        out = compare_interpretations(payload)
    else:
        out = audit_claim(payload)

    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
