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


def _conclusion_alone_is_valid(
    declarations: str, conclusion_smt: str, timeout_ms: int
) -> bool | None:
    """Is the conclusion entailed by the declarations alone, with no premises?

    A separate context is used on purpose: the question is about the
    declarations, not the premises, so the premises must not be in scope.
    Returns None when the solver cannot decide.
    """
    script = "\n".join(
        [declarations, f"(assert (not {_unwrap_assert(conclusion_smt)}))"]
    )
    ctx = z3.Context()
    try:
        parsed = z3.parse_smt2_string(script, ctx=ctx)
    except z3.Z3Exception:
        return None
    if not parsed:
        return None
    solver = z3.Solver(ctx=ctx)
    solver.set("timeout", timeout_ms)
    solver.add(parsed[0])
    status = solver.check()
    if status == z3.unsat:
        return True
    if status == z3.sat:
        return False
    return None


def _assumption_triage(
    solver: Any,
    candidates: list[dict[str, Any]],
    candidate_exprs: list[Any],
    conc_expr: Any,
    already_valid: bool,
) -> list[dict[str, Any]]:
    """Four-state triage of candidate assumptions.

    The guard comes first: an assumption that contradicts the stated premises
    makes them unsatisfiable, and unsatisfiable premises "prove" anything.
    Such an assumption is never a repair, and must never be reported as one.
    """
    triage: list[dict[str, Any]] = []
    for idx, (cand, expr) in enumerate(zip(candidates, candidate_exprs)):
        cid = str(cand.get("id") or f"candidate_{idx + 1}")

        # 1. CONTRADICTS_PREMISES -- the guard
        solver.push()
        solver.add(expr)
        conflict = solver.check()
        solver.pop()
        if conflict == z3.unsat:
            triage.append(
                {
                    "id": cid,
                    "state": "CONTRADICTS_PREMISES",
                    "note": "adding it makes the premises unsatisfiable, so it would 'prove' anything",
                }
            )
            continue

        # 4. UNNECESSARY -- the argument already holds without it
        if already_valid:
            triage.append(
                {
                    "id": cid,
                    "state": "UNNECESSARY",
                    "note": "the conclusion already follows without it",
                }
            )
            continue

        # 2 / 3. SUFFICIENT or INSUFFICIENT_ALONE
        solver.push()
        solver.add(expr)
        solver.add(z3.Not(conc_expr))
        with_cand = solver.check()
        countermodel = _serialize_model(solver.model()) if with_cand == z3.sat else None
        solver.pop()
        if with_cand == z3.unsat:
            triage.append(
                {
                    "id": cid,
                    "state": "SUFFICIENT",
                    "note": "adding it makes the conclusion follow",
                }
            )
        elif with_cand == z3.sat:
            entry = {
                "id": cid,
                "state": "INSUFFICIENT_ALONE",
                "note": "adding it is not enough on its own",
            }
            if countermodel:
                entry["countermodel"] = countermodel
            triage.append(entry)
        else:
            triage.append(
                {
                    "id": cid,
                    "state": "UNKNOWN",
                    "note": "the solver could not decide",
                }
            )
    return triage


def _is_concrete_value(text: str) -> bool:
    """Is this SMT-LIB text a concrete literal rather than a model value?"""
    if text in ("true", "false"):
        return True
    if text.startswith("(- "):  # negative numeral
        return True
    if text.startswith("(/ "):  # rational literal, e.g. (/ 1 2)
        return True
    if text.startswith("#"):  # bit-vector literal, e.g. #x0a or #b1010
        return True
    if text.startswith('"'):  # string literal
        return True
    try:
        float(text)
        return True
    except ValueError:
        return False


def _countermodel_assertions(model: Any) -> tuple[list[str], bool]:
    """SMT-LIB2 assertions pinning a countermodel, plus whether it was fully pinned.

    Constants are pinned directly.  A function is pinned with the model's own
    interpretation -- the finite list of cases where it differs from its
    default, wrapped in an ite -- which is faithful for functions over
    infinite sorts too, where enumerating a universe is impossible.

    Model values (z3's internal witness names for uninterpreted sorts) are
    re-declared as fresh constants of the right sort and kept pairwise
    distinct, so the pinned world really is the countermodel.  Anything that
    cannot be pinned faithfully makes the countermodel only partially pinned,
    and cross-reading attribution then declines to guess.

    Declarations come before assertions, as SMT-LIB2 requires.
    """
    decls: list[str] = []
    asserts: list[str] = []
    witnesses: dict[str, list[str]] = {}
    fully = True

    def value_text(expr: Any) -> str:
        """SMT-LIB text for a value, collecting model values as witnesses."""
        text = expr.sexpr()
        if _is_concrete_value(text):
            return text
        sort_name = expr.sort().name()
        tokens = witnesses.setdefault(sort_name, [])
        if text not in tokens:
            tokens.append(text)
        return text

    for decl in model.decls():
        name = decl.name()
        if name.startswith("__track_") or name.startswith("__nt_"):
            continue
        if decl.arity() == 0:
            try:
                value = model[decl]
            except Exception:
                fully = False
                continue
            asserts.append(f"(assert (= {name} {value_text(value)}))")
            continue
        try:
            entries = model[decl].as_list()
        except Exception:
            entries = []
        if not entries:
            fully = False
            continue
        # z3's FuncInterp.as_list() is [entry_0, ..., default], where each
        # entry is [arg_1, ..., arg_n, value].
        default = entries[-1]
        cases: list[tuple[list[Any], Any]] = []
        for entry in entries[:-1]:
            args = list(entry[:-1])
            val = entry[-1]
            if args:
                cases.append((args, val))
        if default is None:
            fully = False
            continue
        binders: list[str] = []
        binder_decl: list[str] = []
        for k in range(decl.arity()):
            var = f"__cm_{k}"
            binders.append(var)
            binder_decl.append(f"({var} {decl.domain(k).name()})")
        body = value_text(default)
        for args, val in reversed(cases):
            conds = [
                f"(= {var} {value_text(arg)})" for var, arg in zip(binders, args)
            ]
            cond = conds[0] if len(conds) == 1 else "(and %s)" % " ".join(conds)
            body = f"(ite {cond} {value_text(val)} {body})"
        asserts.append(
            f"(assert (forall ({' '.join(binder_decl)}) "
            f"(= ({name} {' '.join(binders)}) {body})))"
        )

    for sort_name, tokens in witnesses.items():
        for token in tokens:
            decls.append(f"(declare-const {token} {sort_name})")
        if len(tokens) > 1:
            asserts.append("(assert (distinct %s))" % " ".join(tokens))

    return decls + asserts, fully


def _premise_excluded_by_countermodel(
    declarations: str, countermodel_assertions: list[str], premise_smt: str
) -> bool | None:
    """Is this premise impossible in the other reading's countermodel?

    A fresh context per check: the countermodel is expressed as text, so the
    two readings never have to share symbols.
    """
    script = "\n".join(
        [
            declarations,
            *countermodel_assertions,
            f"(assert {_unwrap_assert(premise_smt)})",
        ]
    )
    ctx = z3.Context()
    try:
        parsed = z3.parse_smt2_string(script, ctx=ctx)
    except z3.Z3Exception:
        return None
    if not parsed:
        return None
    solver = z3.Solver(ctx=ctx)
    solver.set("timeout", 2000)
    solver.add(*parsed)
    status = solver.check()
    if status == z3.unsat:
        return True
    if status == z3.sat:
        return False
    return None


def audit_claim(payload: dict[str, Any]) -> dict[str, Any]:
    """Audit a single formalization of premises, optional conclusion, and probes."""
    declarations = (payload.get("declarations") or "").strip()
    premises = payload.get("premises") or []
    candidates = payload.get("candidate_assumptions") or []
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

    for cand in candidates:
        assert_blocks.append(f"(assert {_unwrap_assert(cand['smt'])})")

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
    n_cand = len(candidates)
    expected_len = n_p + n_c + n_pr + len(nt_asserts) + n_cand

    if len(parsed) != expected_len:
        return {
            "status": "INPUT_ERROR",
            "error": f"Expected {expected_len} assertions after parsing, got {len(parsed)}. Ensure each premise/probe is a single boolean expression.",
        }

    premise_exprs = [parsed[i] for i in range(n_p)]
    conc_expr = parsed[n_p] if has_conc else None
    probe_exprs = [parsed[n_p + n_c + i] for i in range(n_pr)]
    nt_exprs = [parsed[n_p + n_c + n_pr + i] for i in range(len(nt_asserts))]
    candidate_exprs = [
        parsed[n_p + n_c + n_pr + len(nt_asserts) + i] for i in range(n_cand)
    ]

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

    # Guardrail 2: is the conclusion entailed by the declarations alone?
    # Only asked once the premises are known to be satisfiable, and only
    # reported when the solver actually decided.
    trivial_conclusion = False
    if has_conc:
        _trivial = _conclusion_alone_is_valid(
            declarations, conclusion["smt"], timeout_ms
        )
        trivial_conclusion = _trivial is True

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
    already_valid = entail_status == z3.unsat

    if entail_status == z3.unsat:
        used_premises = [
            track_to_id[str(t)] for t in solver.unsat_core() if str(t) in track_to_id
        ]
        solver.pop()
        triage = _assumption_triage(
            solver, candidates, candidate_exprs, conc_expr, already_valid
        )
        if trivial_conclusion:
            result.update(
                {
                    "status": "TRIVIAL_CONCLUSION",
                    "message": "The conclusion follows from the declarations alone; the premises did no work.",
                }
            )
        else:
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
        if triage:
            result["assumption_triage"] = triage
        return result

    if entail_status == z3.sat:
        raw_model = solver.model()
        countermodel = _serialize_model(raw_model)
        cm_assertions, cm_fully_pinned = _countermodel_assertions(raw_model)
        solver.pop()
        triage = _assumption_triage(
            solver, candidates, candidate_exprs, conc_expr, already_valid
        )
        result.update(
            {
                "status": "INVALID_COUNTEREXAMPLE",
                "countermodel": countermodel,
            }
        )
        if triage:
            result["assumption_triage"] = triage
        if cm_fully_pinned and cm_assertions:
            result["countermodel_assertions"] = cm_assertions
            result["countermodel_fully_pinned"] = True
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

    # Pairwise attribution: which premise of the surviving reading rules out
    # the other reading's counterexample?
    pairs: list[dict[str, Any]] = []
    for i in range(len(interpretations)):
        for j in range(len(interpretations)):
            if i == j:
                continue
            a = interpretations[i]
            b = interpretations[j]
            oa = outcomes[i]
            ob = outcomes[j]
            ids_a = {str(p.get("id")): p for p in (a.get("premises") or [])}
            ids_b = {str(p.get("id")): p for p in (b.get("premises") or [])}
            added_in_b = sorted(set(ids_b) - set(ids_a))
            modified_in_b = sorted(
                pid
                for pid in set(ids_a) & set(ids_b)
                if ids_a[pid].get("smt") != ids_b[pid].get("smt")
            )
            ruling_premise = None
            ruling_note = None
            if (
                oa.get("status") == "INVALID_COUNTEREXAMPLE"
                and ob.get("status") in ("VALID", "TRIVIAL_CONCLUSION")
                and oa.get("countermodel_assertions")
            ):
                for p in (b.get("premises") or []):
                    excluded = _premise_excluded_by_countermodel(
                        b.get("declarations") or "",
                        oa["countermodel_assertions"],
                        p.get("smt") or "",
                    )
                    if excluded:
                        ruling_premise = str(p.get("id"))
                        ruling_note = (
                            "The counterexample to %s is ruled out by %s specifically via "
                            "premise %s (that premise is false in the counterexample)."
                            % (oa.get("label"), ob.get("label"), ruling_premise)
                        )
                        break
            pairs.append(
                {
                    "a": oa.get("label"),
                    "b": ob.get("label"),
                    "a_status": oa.get("status"),
                    "b_status": ob.get("status"),
                    "added_in_b": added_in_b,
                    "modified_in_b": modified_in_b,
                    "ruling_premise": ruling_premise,
                    "ruling_note": ruling_note,
                }
            )

    return {
        "mode": "compare",
        "divergence_detected": len(statuses) > 1,
        "distinct_statuses": sorted(statuses),
        "results": outcomes,
        "pairs": pairs,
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

    # Test 4: TRIVIAL_CONCLUSION -- the conclusion follows from the declarations
    # alone, so the premises did no work.
    t4 = audit_claim(
        {
            "declarations": "(declare-sort S 0) (declare-fun A (S) Bool) (declare-const x S)",
            "premises": [{"id": "p1_obs", "smt": "(A x)"}],
            "conclusion": {
                "id": "c_reflexive",
                "smt": "(forall ((s S)) (=> (A s) (A s)))",
            },
        }
    )

    # Test 5: four-state assumption triage
    t5_invalid = audit_claim(
        {
            "declarations": "(declare-const flag Bool) (declare-const other Bool)",
            "premises": [{"id": "p1_rule", "smt": "(or (= flag true) (= other true))"}],
            "conclusion": {"id": "c_flag", "smt": "(= flag true)"},
            "candidate_assumptions": [
                {"id": "a_sufficient", "smt": "(= flag true)"},
                {"id": "a_insufficient", "smt": "(= other true)"},
                {"id": "a_contradicts", "smt": "(and (= flag false) (= other false))"},
            ],
        }
    )
    t5_valid = audit_claim(
        {
            "declarations": "(declare-const flag Bool) (declare-const other Bool)",
            "premises": [{"id": "p1_rule", "smt": "(= flag true)"}],
            "conclusion": {"id": "c_flag", "smt": "(= flag true)"},
            "candidate_assumptions": [{"id": "a_extra", "smt": "(= other true)"}],
        }
    )
    t5_states = {
        c["state"] for c in (t5_invalid.get("assumption_triage") or [])
    }
    t5_valid_states = {
        c["state"] for c in (t5_valid.get("assumption_triage") or [])
    }

    # Test 6: countermodel-anchored cross-reading attribution
    t6 = compare_interpretations(
        {
            "interpretations": [
                {
                    "label": "flag_implies_other",
                    "declarations": "(declare-const flag Bool) (declare-const other Bool)",
                    "premises": [{"id": "p1_rule", "smt": "(= flag true)"}],
                    "conclusion": {"id": "c_other", "smt": "(= other true)"},
                },
                {
                    "label": "other_is_itself",
                    "declarations": "(declare-const flag Bool) (declare-const other Bool)",
                    "premises": [{"id": "p2_rule", "smt": "(= other true)"}],
                    "conclusion": {"id": "c_other", "smt": "(= other true)"},
                },
            ]
        }
    )
    t6_ruling = [
        p.get("ruling_premise")
        for p in (t6.get("pairs") or [])
        if p.get("ruling_premise")
    ]

    # Test 6b: the same attribution over an uninterpreted sort, where the
    # countermodel contains a model value that has to be re-declared.
    t6b = compare_interpretations(
        {
            "interpretations": [
                {
                    "label": "x_is_A",
                    "declarations": "(declare-sort S 0) (declare-fun A (S) Bool) (declare-const x S)",
                    "premises": [{"id": "p1_obs", "smt": "(A x)"}],
                    "conclusion": {"id": "c_not_A_x", "smt": "(not (A x))"},
                },
                {
                    "label": "x_is_not_A",
                    "declarations": "(declare-sort S 0) (declare-fun A (S) Bool) (declare-const x S)",
                    "premises": [{"id": "p2_obs", "smt": "(not (A x))"}],
                    "conclusion": {"id": "c_not_A_x", "smt": "(not (A x))"},
                },
            ]
        }
    )
    t6b_ruling = [
        p.get("ruling_premise")
        for p in (t6b.get("pairs") or [])
        if p.get("ruling_premise")
    ]

    passed = (
        t1["status"] == "INCONSISTENT_PREMISES"
        and set(t1["unsat_core"]) == {"p1_all_A_are_B", "p2_x_is_A", "p3_x_not_B"}
        and t2["status"] == "INVALID_COUNTEREXAMPLE"
        and t2["probes"]["exists_Y"] == "ENTAILED"
        and t2["probes"]["exists_X_not_Y"] == "CONTINGENT"
        and t3["divergence_detected"] is True
        and t4["status"] == "TRIVIAL_CONCLUSION"
        and "SUFFICIENT" in t5_states
        and "INSUFFICIENT_ALONE" in t5_states
        and "CONTRADICTS_PREMISES" in t5_states
        and "UNNECESSARY" in t5_valid_states
        and "p2_rule" in t6_ruling
        and "p2_obs" in t6b_ruling
    )

    return {
        "self_test_passed": passed,
        "test_1_vacuity_guard": t1,
        "test_2_counterexample_and_probes": t2,
        "test_3_divergence_tripwire": t3,
        "test_4_trivial_conclusion": t4,
        "test_5_assumption_triage": {"invalid_reading": t5_invalid, "valid_reading": t5_valid},
        "test_6_countermodel_attribution": t6,
        "test_6b_countermodel_attribution_uninterpreted_sort": t6b,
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
