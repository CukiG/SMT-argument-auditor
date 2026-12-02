"""Grounding, auditing and instance rendering.

Turns a JSON spec describing competing formalisations of one natural-language
claim into:

  * a per-reading verdict, named for what was actually shown:
    no_counterexample / invalid / no_model / universe_too_small / trivial
  * a concrete instance for every negative result (the part a human can audit)
  * a cross-reading divergence analysis with discriminating instances
  * assumption triage: which candidate assumptions are load-bearing
  * the questions that the result raises for the user
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from .core import Solver, SpecError


class VarPool:
    """Shared counter so several encoders can be merged into one formula."""

    def __init__(self):
        self.n = 0

    def new(self):
        self.n += 1
        return self.n


class Encoder:
    """Compiles the JSON formula AST into CNF clauses over ground atoms."""

    def __init__(self, pool, sorts, predicates, constants):
        self.pool = pool
        self.sorts = sorts
        self.predicates = predicates
        self.constants = constants
        self.clauses = []
        self.atom_label = {}
        self.atom_info = {}
        self.atom_vars = {}

    def new_var(self):
        return self.pool.new()

    def add(self, lits):
        self.clauses.append(list(lits))

    def compile(self, node, env):
        k = node.get("k")
        if k == "bool":
            v = self.new_var()
            self.add([v] if node.get("v", True) else [-v])
            return v
        if k == "atom":
            pred = node.get("pred")
            sig = self.predicates.get(pred)
            if sig is None:
                raise SpecError("unknown predicate: %s" % pred)
            args = [self.term(t, env) for t in node.get("args", [])]
            if len(sig) != len(args):
                raise SpecError(
                    "predicate %s expects %d argument(s), got %d"
                    % (pred, len(sig), len(args))
                )
            for s, a in zip(sig, args):
                if a[0] == "elem" and a[1] not in self.sorts.get(s, []):
                    raise SpecError("element %s is not in sort %s" % (a[1], s))
            key = (pred,) + tuple(a[1] for a in args)
            if key in self.atom_vars:
                return self.atom_vars[key]
            v = self.new_var()
            self.atom_vars[key] = v
            self.atom_label[v] = "%s(%s)" % (pred, ", ".join(a[1] for a in args))
            self.atom_info[v] = {"pred": pred, "args": [a[1] for a in args]}
            return v
        if k == "eq":
            a = self.term(node["a"], env)
            b = self.term(node["b"], env)
            if a[0] == b[0] == "elem" or a[0] == b[0] == "const":
                v = self.new_var()
                self.add([v] if a[1] == b[1] else [-v])
                return v
            key = ("==",) + tuple(sorted([a[1], b[1]]))
            if key in self.atom_vars:
                return self.atom_vars[key]
            v = self.new_var()
            self.atom_vars[key] = v
            self.atom_label[v] = "%s = %s" % (a[1], b[1])
            self.atom_info[v] = {"pred": "==", "args": [a[1], b[1]]}
            return v
        if k == "not":
            c = self.compile(node["f"], env)
            v = self.new_var()
            self.add([-v, -c])
            self.add([v, c])
            return v
        if k == "and":
            vs = [self.compile(f, env) for f in node.get("fs", [])]
            v = self.new_var()
            for x in vs:
                self.add([-v, x])
            self.add([-x for x in vs] + [v])
            return v
        if k == "or":
            vs = [self.compile(f, env) for f in node.get("fs", [])]
            v = self.new_var()
            for x in vs:
                self.add([-x, v])
            self.add([-v] + vs)
            return v
        if k == "implies":
            return self.compile(
                {"k": "or", "fs": [{"k": "not", "f": node["a"]}, node["b"]]}, env
            )
        if k == "iff":
            a = self.compile(node["a"], env)
            b = self.compile(node["b"], env)
            v = self.new_var()
            self.add([-v, -a, b])
            self.add([-v, a, -b])
            self.add([v, -a, -b])
            self.add([v, a, b])
            return v
        if k in ("all", "exists"):
            sort = node.get("sort")
            var = node.get("var", "x")
            els = self.sorts.get(sort)
            if els is None:
                raise SpecError("unknown sort: %s" % sort)
            if not els:
                raise SpecError("sort %s has no elements" % sort)
            parts = []
            for e in els:
                env2 = dict(env)
                env2[var] = e
                parts.append(self.compile(node["f"], env2))
            if k == "all":
                v = self.new_var()
                for x in parts:
                    self.add([-v, x])
                self.add([-x for x in parts] + [v])
                return v
            v = self.new_var()
            for x in parts:
                self.add([-x, v])
            self.add([-v] + parts)
            return v
        raise SpecError("unsupported formula node: %s" % k)

    def term(self, node, env):
        k = node.get("k")
        if k == "var":
            name = node.get("name")
            if name not in env:
                raise SpecError("unbound variable: %s" % name)
            return ("elem", env[name])
        if k == "const":
            name = node.get("name")
            if name not in self.constants:
                raise SpecError("unknown constant: %s" % name)
            return ("const", name)
        raise SpecError("unsupported term node: %s" % k)


# ------------------------------------------------------------------ helpers


def normalize_sorts(raw):
    """Accept {"sys": ["s1","s2"]} or {"sys": {"size": 3}} -> element lists."""
    out = {}
    for name, val in (raw or {}).items():
        if isinstance(val, dict):
            els = val.get("elements")
            if not els:
                n = int(val.get("size", 2))
                els = ["%s%d" % (name, i + 1) for i in range(n)]
            out[name] = list(els)
        elif isinstance(val, list):
            out[name] = list(val)
        else:
            out[name] = ["%s%d" % (name, i + 1) for i in range(int(val))]
    return out


def _minimize(encs, clauses, model, nvars):
    """Greedily force ground atoms false to get a readable, minimal instance."""
    forced = []
    cur = dict(model)
    for enc in encs:
        for v in sorted(enc.atom_info.keys()):
            if v not in cur or not cur[v]:
                continue
            st, m2 = Solver(clauses, nvars).solve(extra_clauses=forced + [[-v]])
            if st == "sat":
                forced.append([-v])
                cur = m2
    return cur


def _instance_lines(spec, encs, model):
    """Render a model as a world description a human can judge directly."""
    labels = {}
    for enc in encs:
        for v, info in enc.atom_info.items():
            if v not in model:
                continue
            key = (info["pred"], tuple(info["args"]))
            labels[key] = labels.get(key, False) or bool(model[v])
    lines = []
    for sort, els in spec.get("sorts", {}).items():
        for e in els:
            props = sorted(
                p for (p, a), val in labels.items() if val and len(a) == 1 and a[0] == e
            )
            rels = sorted(
                "%s(%s)" % (p, ", ".join(a))
                for (p, a), val in labels.items()
                if val and len(a) > 1 and e in a
            )
            body = ", ".join(props + rels)
            lines.append("%s: %s" % (e, body if body else "(no properties)"))
    return lines


def eval_formula(node, interp, env=None, sorts=None):
    """Evaluate a formula AST under an interpretation.

    interp maps a predicate to the set of facts holding of it (a set of
    elements for unary predicates, a set of tuples for binary ones).
    """
    env = env or {}
    sorts = sorts or {}
    k = node.get("k")
    if k == "bool":
        return bool(node.get("v", True))
    if k == "atom":
        args = [_eval_term(t, interp, env) for t in node.get("args", [])]
        facts = interp.get(node["pred"], ())
        if len(args) == 1:
            return args[0] in facts
        return tuple(args) in facts
    if k == "not":
        return not eval_formula(node["f"], interp, env, sorts)
    if k == "and":
        return all(eval_formula(f, interp, env, sorts) for f in node.get("fs", []))
    if k == "or":
        return any(eval_formula(f, interp, env, sorts) for f in node.get("fs", []))
    if k == "implies":
        return (not eval_formula(node["a"], interp, env, sorts)) or eval_formula(
            node["b"], interp, env, sorts
        )
    if k == "iff":
        return eval_formula(node["a"], interp, env, sorts) == eval_formula(
            node["b"], interp, env, sorts
        )
    if k == "eq":
        return _eval_term(node["a"], interp, env) == _eval_term(node["b"], interp, env)
    if k in ("all", "exists"):
        sort = node.get("sort")
        var = node.get("var", "x")
        els = sorts.get(sort, [])
        parts = []
        for e in els:
            env2 = dict(env)
            env2[var] = e
            parts.append(eval_formula(node["f"], interp, env2, sorts))
        return all(parts) if k == "all" else any(parts)
    raise SpecError("unsupported formula node: %s" % k)


def _eval_term(node, interp, env):
    if node.get("k") == "var":
        return env.get(node.get("name"))
    return node.get("name")


def interp_from_model(enc, model):
    """Turn a satisfying assignment into an interpretation."""
    interp = {}
    for v, info in enc.atom_info.items():
        if not model.get(v):
            continue
        args = info["args"]
        if len(args) == 1:
            interp.setdefault(info["pred"], set()).add(args[0])
        else:
            interp.setdefault(info["pred"], set()).add(tuple(args))
    return interp


def witness_elements(conclusion, interp, sorts):
    """The elements for which the conclusion does not hold (the counterexample)."""
    node = conclusion.get("formula") or {}
    if node.get("k") != "all":
        return []
    var = node.get("var", "x")
    out = []
    for e in sorts.get(node.get("sort"), []):
        if not eval_formula(node["f"], interp, {var: e}, sorts):
            out.append(e)
    return out


def _flat(groups):
    out = []
    for g in groups:
        out.extend(g["clauses"])
    return out


VERDICT_LABEL = {
    # A bounded result is not a proof. These labels say exactly what was shown.
    "no_counterexample": "NO COUNTEREXAMPLE in models of size <= k "
    "(a bounded result, NOT a proof over unbounded domains)",
    "invalid": "INVALID: a model of the premises where the conclusion fails "
    "(a witness refutes the claim outright)",
    "no_model": "NO MODEL of size k: these premises cannot be satisfied in the "
    "declared universe (either contradictory, or they need an infinite domain)",
    "universe_too_small": "UNIVERSE TOO SMALL: no model of size k, but a model "
    "exists at size k+1 -- re-run with a larger universe",
    "trivial": "TRIVIAL in this universe: the conclusion holds even without the premises",
    "unsupported": "UNSUPPORTED: this reading could not be grounded",
    "unknown": "NOTHING TO CHECK",
}


# -------------------------------------------------------------------- audit


def _grow_sorts(sorts, extra):
    """A universe 'extra' elements larger than the given one (per sort)."""
    out = {}
    for name, els in sorts.items():
        out[name] = list(els) + [
            "%s%d" % (name, len(els) + i + 1) for i in range(extra)
        ]
    return out


def _premises_satisfiable(spec, reading, sorts):
    """Are this reading's premises jointly satisfiable in the given universe?"""
    pool = VarPool()
    enc = Encoder(
        pool, sorts, spec.get("predicates") or {}, spec.get("constants") or {}
    )
    for p in reading.get("premises") or []:
        pv = enc.compile(p.get("formula") or {}, {})
        enc.add([pv])
    status, _ = Solver(enc.clauses, pool.n).solve()
    return status == "sat"


def _size_declared(value):
    """True if a sort was declared by size (so it can be grown for a probe)."""
    if isinstance(value, int):
        return True
    if isinstance(value, dict):
        return "size" in value and not value.get("elements")
    return False


def _complete_model(enc, model, clauses, nvars):
    """Give every undecided ground atom a value, so the countermodel is total.

    A DPLL model leaves atoms the solver never needed to decide.  Absent from
    the model, they are free -- but a free atom read as 'false' is a choice,
    not a fact.  So fix them explicitly (all false first: that is the
    minimal, most informative completion) and keep only a completion the
    solver confirms is still satisfiable.
    """
    undecided = [v for v in sorted(enc.atom_info.keys()) if v not in model]
    if not undecided:
        return model
    st, m2 = Solver(clauses, nvars).solve(extra_clauses=[[-v] for v in undecided])
    if st == "sat":
        return m2
    return model


def _interp_from_json(countermodel, predicates):
    """Rebuild an interpretation from the JSON-friendly countermodel record."""
    interp = {}
    for pred, facts in countermodel.items():
        arity = len(predicates.get(pred, []))
        if arity == 1:
            interp[pred] = set(facts)
        elif arity == 2:
            interp[pred] = set(tuple(f) for f in facts)
    return interp


def _predicates_used(node, acc=None):
    """Every predicate name appearing in a formula AST."""
    if acc is None:
        acc = set()
    k = node.get("k")
    if k == "atom":
        acc.add(node.get("pred"))
    elif k in ("and", "or"):
        for f in node.get("fs", []):
            _predicates_used(f, acc)
    elif k == "not":
        _predicates_used(node["f"], acc)
    elif k in ("implies", "iff"):
        _predicates_used(node["a"], acc)
        _predicates_used(node["b"], acc)
    elif k in ("all", "exists"):
        _predicates_used(node["f"], acc)
    return acc


def audit(spec, minimize=True):
    """Audit competing formalisations of one natural-language claim."""
    raw_sorts = spec.get("sorts") or {}
    sorts = normalize_sorts(raw_sorts)
    spec = dict(spec)
    spec["sorts"] = sorts
    predicates = spec.get("predicates") or {}
    constants = spec.get("constants") or {}
    pool = VarPool()
    growable = bool(raw_sorts) and all(_size_declared(v) for v in raw_sorts.values())
    base_size = max((len(els) for els in sorts.values()), default=0)
    results = []
    encodings = []
    prem_by = []
    pos_by = []
    neg_by = []
    groups_by = []

    # one encoder for all readings, so rival readings share ground atoms
    enc = Encoder(pool, sorts, predicates, constants)
    for r in spec.get("readings") or []:
        rec = {
            "name": r.get("name", "R?"),
            "text": r.get("text", ""),
            "notes": r.get("notes", ""),
            "assumptions_added": r.get("assumptions_added") or [],
            "premise_texts": [
                {"id": p.get("id", "p?"), "text": p.get("text", "")}
                for p in (r.get("premises") or [])
            ],
            "verdict": "unknown",
            "verdict_label": VERDICT_LABEL["unknown"],
            "consistent": None,
            "counterexample": False,
            "instance": [],
            "witness": [],
            "universe_note": "",
            "min_universe": None,
            "bound_k": base_size,
            "countermodel": {},
            "model": {},
            "min_sufficient": [],
            "redundant": [],
            "inconsistent_core": [],
            "tautology": False,
            "candidates": [],
            "error": None,
        }
        groups = []
        cands = []
        try:
            for p in r.get("premises") or []:
                start = len(enc.clauses)
                pv = enc.compile(p.get("formula") or {}, {})
                enc.add([pv])  # assert the premise, not merely define it
                groups.append(
                    {
                        "id": p.get("id", "p?"),
                        "text": p.get("text", ""),
                        "formula": p.get("formula") or {},
                        "clauses": list(enc.clauses[start:]),
                    }
                )
            for a in r.get("candidate_assumptions") or []:
                start = len(enc.clauses)
                av = enc.compile(a.get("formula") or {}, {})
                enc.add([av])  # asserting the candidate assumption
                cands.append(
                    {
                        "id": a.get("id", "a?"),
                        "text": a.get("text", ""),
                        "clauses": list(enc.clauses[start:]),
                    }
                )
            concl = r.get("conclusion") or {}
            c_start = len(enc.clauses)
            cv = enc.compile(concl.get("formula") or {}, {})
            pos_clauses = list(enc.clauses[c_start:]) + [[cv]]
            neg_start = len(enc.clauses)
            nv = enc.compile({"k": "not", "f": concl.get("formula") or {}}, {})
            neg_clauses = list(enc.clauses[neg_start:]) + [[nv]]
            prem_clauses = _flat(groups)

            # (1) consistency: are the formalized premises jointly satisfiable?
            st_c, _ = Solver(prem_clauses, pool.n).solve()
            rec["consistent"] = st_c == "sat"
            if st_c == "unsat":
                # No model of size k. That is NOT the same as "contradictory":
                # a strict partial order with no maximum is unsatisfiable over
                # every finite domain yet perfectly consistent over the naturals.
                # Probe larger universes before drawing any conclusion.
                rec["verdict"] = "no_model"
                rec["universe_note"] = ""
                rec["min_universe"] = None
                if growable:
                    # Bounded probe: each failed attempt has to PROVE
                    # unsatisfiability, which is the expensive direction.
                    for extra in (1, 2):
                        bigger = _grow_sorts(sorts, extra)
                        if _premises_satisfiable(spec, r, bigger):
                            rec["verdict"] = "universe_too_small"
                            rec["min_universe"] = base_size + extra
                            rec["universe_note"] = (
                                "no model with %d elements per sort, but a model "
                                "first appears with %d -- the declared universe is "
                                "too small to decide this reading"
                                % (base_size, base_size + extra)
                            )
                            break
                    else:
                        rec["universe_note"] = (
                            "no model exists with up to %d elements per sort: the "
                            "premises are either contradictory, or they need an "
                            "infinite domain" % (base_size + 2)
                        )
                else:
                    rec["universe_note"] = (
                        "no model of the declared universe (the sorts were given "
                        "as explicit element lists, so they cannot be grown for a "
                        "larger-universe probe)"
                    )
                if rec["verdict"] == "no_model":
                    keep = list(range(len(groups)))
                    i = 0
                    while i < len(keep):
                        trial = [j for j in keep if j != keep[i]]
                        st, _ = Solver(
                            _flat([groups[j] for j in trial]), pool.n
                        ).solve()
                        if st == "unsat":
                            keep = trial
                        else:
                            i += 1
                    rec["inconsistent_core"] = [groups[j]["id"] for j in keep]

            # (2) validity: premises together with the negated conclusion
            st_v, model = Solver(prem_clauses + neg_clauses, pool.n).solve()
            if st_v == "sat":
                rec["verdict"] = "invalid"
                rec["counterexample"] = True
                if minimize:
                    model = _minimize([enc], prem_clauses + neg_clauses, model, pool.n)
                rec["instance"] = _instance_lines(spec, [enc], model)
                model = _complete_model(enc, model, prem_clauses + neg_clauses, pool.n)
                interp = interp_from_model(enc, model)
                rec["witness"] = witness_elements(concl, interp, sorts)
                rec["countermodel"] = {
                    p: sorted(
                        [list(f) if isinstance(f, tuple) else f for f in facts]
                    )
                    for p, facts in interp.items()
                }
                rec["model"] = {
                    enc.atom_label.get(v, "v%d" % v): val for v, val in model.items()
                }
            elif rec["verdict"] not in ("no_model", "universe_too_small"):
                rec["verdict"] = "no_counterexample"

            # (3) vacuity: does the conclusion hold with no premises at all?
            st_t, _ = Solver(neg_clauses, pool.n).solve()
            rec["tautology"] = st_t == "unsat"
            if rec["tautology"] and rec["verdict"] == "no_counterexample":
                rec["verdict"] = "trivial"

            # (4) which premises actually do the work?
            #     (only meaningful when the premises do entail the conclusion)
            if rec["verdict"] in ("no_counterexample", "trivial"):
                keep = list(range(len(groups)))
                i = 0
                while i < len(keep):
                    trial = [j for j in keep if j != keep[i]]
                    st, _ = Solver(
                        _flat([groups[j] for j in trial]) + neg_clauses, pool.n
                    ).solve()
                    if st == "unsat":
                        keep = trial
                    else:
                        i += 1
                rec["min_sufficient"] = [groups[j]["id"] for j in keep]
                rec["redundant"] = [
                    groups[j]["id"] for j in range(len(groups)) if j not in keep
                ]

            # (5) assumption triage: which candidate assumptions are load-bearing.
            #     Four states, and the guard comes first: an assumption that
            #     CONTRADICTS the premises would "prove" anything, so it must
            #     never be reported as a fix.
            for cand in cands:
                st_conflict, _ = Solver(
                    prem_clauses + cand["clauses"], pool.n
                ).solve()
                if st_conflict == "unsat":
                    rec["candidates"].append(
                        {
                            "id": cand["id"],
                            "text": cand["text"],
                            "state": "contradicts_premises",
                            "label": "CONTRADICTS_PREMISES: adding it makes the "
                            "premises unsatisfiable, so it would 'prove' anything",
                        }
                    )
                    continue
                st, _ = Solver(
                    prem_clauses + cand["clauses"] + neg_clauses, pool.n
                ).solve()
                if st == "unsat":
                    state = "sufficient"
                    label = "SUFFICIENT: adding it makes the conclusion follow"
                elif rec["verdict"] in ("no_counterexample", "trivial"):
                    state = "unnecessary"
                    label = "UNNECESSARY: the conclusion already follows without it"
                else:
                    state = "insufficient_alone"
                    label = "INSUFFICIENT_ALONE: adding it is not enough on its own"
                rec["candidates"].append(
                    {"id": cand["id"], "text": cand["text"], "state": state, "label": label}
                )
        except SpecError as exc:
            rec["verdict"] = "unsupported"
            rec["error"] = str(exc)
        rec["verdict_label"] = VERDICT_LABEL.get(rec["verdict"], rec["verdict"])
        results.append(rec)
        encodings.append(enc)
        groups_by.append(groups)
        prem_by.append(_flat(groups))
        pos_by.append(pos_clauses)
        neg_by.append(neg_clauses)

    # cross-reading divergence
    pairs = []
    pair_indices = []
    for i in range(len(results)):
        for j in range(i + 1, len(results)):
            pair_indices.append((i, j))
            vi = results[i]["verdict"]
            vj = results[j]["verdict"]
            combined = prem_by[i] + pos_by[i] + prem_by[j] + neg_by[j]
            st, model = Solver(combined, pool.n).solve()
            if st == "sat":
                if minimize:
                    model = _minimize(
                        [enc], combined, model, pool.n
                    )
                pairs.append(
                    {
                        "a": results[i]["name"],
                        "b": results[j]["name"],
                        "status": "discriminates",
                        "detail": "there is a world where %s's conclusion holds and %s's does not"
                        % (results[i]["name"], results[j]["name"]),
                        "instance": _instance_lines(spec, [enc], model),
                        "gaps": [],
                    }
                )
                continue
            combined2 = prem_by[j] + pos_by[j] + prem_by[i] + neg_by[i]
            st2, model2 = Solver(combined2, pool.n).solve()
            if st2 == "sat":
                if minimize:
                    model2 = _minimize(
                        [enc], combined2, model2, pool.n
                    )
                pairs.append(
                    {
                        "a": results[j]["name"],
                        "b": results[i]["name"],
                        "status": "discriminates",
                        "detail": "there is a world where %s's conclusion holds and %s's does not"
                        % (results[j]["name"], results[i]["name"]),
                        "instance": _instance_lines(spec, [enc], model2),
                        "gaps": [],
                    }
                )
            else:
                # no separating world: look for the premise that fills the gap
                gaps = []
                for src_idx, dst_idx in ((i, j), (j, i)):
                    if results[dst_idx]["verdict"] != "invalid":
                        continue
                    for g in groups_by[src_idx]:
                        st3, _ = Solver(
                            prem_by[dst_idx] + g["clauses"] + neg_by[dst_idx], pool.n
                        ).solve()
                        if st3 == "unsat":
                            gaps.append(
                                {
                                    "reading": results[dst_idx]["name"],
                                    "premise": g["id"],
                                    "text": g["text"],
                                    "from": results[src_idx]["name"],
                                }
                            )
                if gaps:
                    status = "gap"
                    detail = "; ".join(
                        "adding '%s' (%s) to %s makes its conclusion follow"
                        % (g["premise"], g["text"], g["reading"])
                        for g in gaps
                    )
                elif vi == vj:
                    status = "same_verdict"
                    detail = (
                        "the two readings agree on the verdict over this fragment: "
                        "the wording differs, the content does not"
                    )
                else:
                    status = "incompatible"
                    detail = (
                        "no world separates them: the two premise sets together force "
                        "the conclusion, so the readings differ in wording, not in what "
                        "they permit"
                    )
                pairs.append(
                    {
                        "a": results[i]["name"],
                        "b": results[j]["name"],
                        "status": status,
                        "detail": detail,
                        "instance": [],
                        "gaps": gaps,
                    }
                )

    # enrich each pair: the structural premise diff, and attribution of the
    # gap to a concrete premise via the other reading's countermodel
    for pair, (i, j) in zip(pairs, pair_indices):
        ids_a = {g["id"] for g in groups_by[i]}
        ids_b = {g["id"] for g in groups_by[j]}
        pair["added_in_b"] = sorted(ids_b - ids_a)
        pair["removed_in_b"] = sorted(ids_a - ids_b)
        note = ""
        for a_idx, b_idx in ((i, j), (j, i)):
            ra = results[a_idx]
            rb = results[b_idx]
            if ra["verdict"] != "invalid" or not ra.get("countermodel"):
                continue
            if rb["verdict"] not in ("no_counterexample", "trivial"):
                continue
            interp = _interp_from_json(ra["countermodel"], predicates)
            culprits = []
            for g in groups_by[b_idx]:
                used = _predicates_used(g.get("formula") or {})
                # every predicate must be one the spec declares; the completed
                # countermodel gives the undeclared ones no meaning at all
                if not used.issubset(set(predicates.keys())):
                    continue
                if not eval_formula(g.get("formula") or {}, interp, {}, sorts):
                    culprits.append(g["id"])
            if culprits:
                note = (
                    "the counterexample %s breaks %s, and %s rules it out "
                    "specifically via premise %s (false in the counterexample)"
                    % (
                        ", ".join(ra.get("witness") or []) or "above",
                        ra["name"],
                        rb["name"],
                        ", ".join(culprits),
                    )
                )
                break
        pair["countermodel_note"] = note

    holds = any(r["verdict"] in ("no_counterexample", "trivial") for r in results)
    fails = any(r["verdict"] == "invalid" for r in results)
    degenerate = any(r["verdict"] == "no_model" for r in results)
    too_small = any(r["verdict"] == "universe_too_small" for r in results)
    unsupported = any(r["verdict"] == "unsupported" for r in results)
    if holds and fails:
        overall = "underspecified"
        headline = "UNDERPECIFIED: the reading, not the logic, decides the answer."
    elif unsupported and not (holds or fails):
        overall = "unsupported"
        headline = "UNSUPPORTED: the formalisation could not be grounded."
    elif holds:
        overall = "no_counterexample"
        headline = (
            "NO COUNTEREXAMPLE in any model of the declared universe -- a bounded "
            "result, not a proof."
        )
    elif fails:
        overall = "counterexample"
        headline = "COUNTEREXAMPLE: the claim fails (a witness refutes it)."
    elif too_small:
        overall = "universe_too_small"
        headline = (
            "UNDECIDED: the declared universe is too small for these premises. "
            "Re-run with a larger one."
        )
    elif degenerate:
        overall = "no_model"
        headline = (
            "NO MODEL: the premises cannot be satisfied in the declared universe "
            "-- contradictory, or they need an infinite domain."
        )
    else:
        overall = "unknown"
        headline = "NOTHING TO CHECK."

    questions = _questions(results, pairs, overall)
    return {
        "title": spec.get("title", "Argument audit"),
        "overall": overall,
        "headline": headline,
        "reads": results,
        "pairs": pairs,
        "questions": questions,
        "caveat": (
            "The universe is the one you declared (k = %d elements per sort). "
            "'No counterexample' means no witness among models of that size -- "
            "it is NOT a proof over unbounded domains, and a statement that "
            "happens to hold in every small model can still fail on a larger "
            "one." % base_size
        ),
        "bound_k": base_size,
        "scope": {
            "checked": [
                "whether each reading's conclusion has a counterexample in the declared universe",
                "joint satisfiability of each reading's premises in the declared universe, plus a probe for a larger universe (no model at size k may mean 'needs a bigger universe', not 'contradictory')",
                "whether the conclusion holds in every model of size <= k even without the premises (the trivial case)",
                "which premises carry the conclusion, and which do no work",
                "which candidate assumptions are load-bearing",
                "whether rival readings agree on the verdict",
            ],
            "not_checked": [
                "whether the claim holds beyond the declared universe -- bounded model finding cannot show this",
                "the empirical truth of the premises",
                "defeasible or inductive inference",
                "whether the formalisation matches what you meant (that is your job, aided by the instances above)",
            ],
        },
    }


def _questions(results, pairs, overall):
    qs = []
    for rec in results:
        if rec["verdict"] == "invalid" and rec["instance"]:
            qs.append(
                {
                    "id": rec["name"],
                    "q": "Under %s this is still possible: %s. Did you mean to exclude it?"
                    % (rec["name"], "; ".join(rec["instance"])),
                    "kind": "counterexample",
                    "instance": rec["instance"],
                }
            )
        if rec["verdict"] == "no_model":
            qs.append(
                {
                    "id": rec["name"],
                    "q": "No model of these premises exists in the declared universe "
                    "(%s). Are they contradictory, or do they need a larger or "
                    "infinite domain? The minimal conflicting premises are %s."
                    % (rec.get("universe_note", ""), ", ".join(rec["inconsistent_core"])),
                    "kind": "no_model",
                    "instance": [],
                }
            )
        if rec["verdict"] == "universe_too_small":
            qs.append(
                {
                    "id": rec["name"],
                    "q": "The declared universe is too small to decide this reading: %s. "
                    "Re-run with at least %s elements per sort."
                    % (rec.get("universe_note", ""), rec.get("min_universe")),
                    "kind": "universe_too_small",
                    "instance": [],
                }
            )
        if rec["verdict"] == "trivial":
            qs.append(
                {
                    "id": rec["name"],
                    "q": "The conclusion holds in every model of this universe even without "
                    "the premises, so the check carries no information. Did you mean "
                    "something stronger?",
                    "kind": "vacuous_check",
                    "instance": [],
                }
            )
        if rec["redundant"]:
            texts = {p["id"]: p["text"] for p in rec["premise_texts"]}
            qs.append(
                {
                    "id": rec["name"],
                    "q": "Your conclusion already follows from %s alone; %s do no work. "
                    "Which of them did you have in mind?"
                    % (
                        ", ".join(rec["min_sufficient"]) or "nothing",
                        ", ".join(rec["redundant"]),
                    ),
                    "kind": "redundant_premises",
                    "instance": [],
                }
            )
        for cand in rec["candidates"]:
            if cand.get("state") == "sufficient":
                qs.append(
                    {
                        "id": rec["name"],
                        "q": "This only holds if you also assume: %s" % cand["text"],
                        "kind": "hidden_premise",
                        "instance": [],
                    }
                )
        if rec["assumptions_added"]:
            qs.append(
                {
                    "id": rec["name"],
                    "q": "The formalisation added premise(s) you did not state: %s. Do you endorse them?"
                    % "; ".join(rec["assumptions_added"]),
                    "kind": "added_premises",
                    "instance": [],
                }
            )
    for pair in pairs:
        if pair.get("countermodel_note"):
            qs.append(
                {
                    "id": "%s/%s" % (pair["a"], pair["b"]),
                    "q": pair["countermodel_note"][0].upper() + pair["countermodel_note"][1:] + ".",
                    "kind": "countermodel_anchored",
                    "instance": [],
                }
            )
        if pair["status"] == "gap":
            for g in pair.get("gaps", []):
                qs.append(
                    {
                        "id": "%s/%s" % (pair["a"], pair["b"]),
                        "q": "%s only holds if you also assume '%s' (%s)."
                        % (g["reading"], g["premise"], g["text"]),
                        "kind": "cross_reading_gap",
                        "instance": [],
                    }
                )
        elif pair["status"] == "discriminates":
            qs.append(
                {
                    "id": "%s/%s" % (pair["a"], pair["b"]),
                    "q": "%s and %s disagree, and this case separates them: %s. Which did you mean?"
                    % (pair["a"], pair["b"], "; ".join(pair["instance"])),
                    "kind": "reading_divergence",
                    "instance": pair["instance"],
                }
            )
        elif pair["status"] == "incompatible":
            qs.append(
                {
                    "id": "%s/%s" % (pair["a"], pair["b"]),
                    "q": "%s and %s cannot both be right. Which premise settles it?"
                    % (pair["a"], pair["b"]),
                    "kind": "reading_incompatibility",
                    "instance": [],
                }
            )
    return qs
