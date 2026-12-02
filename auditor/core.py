"""Pure-Python finite-domain model finder and argument auditor (stdlib only).

Supported fragment
-----------------
Propositional logic over a finite domain (Alloy-style finite model finding),
first-order quantifiers over declared finite sorts, predicates of arity 1 or 2,
and equality between constants and domain elements.

Pipeline: JSON formula AST -> ground atoms -> Tseitin CNF -> DPLL.

Why no external dependency: the tool has to run inside arbitrary assistant
runtimes (edge functions, MCP servers, chat backends) where installing a
solver package is not always possible.  A finite-domain propositional
fragment covers the conversational cases (policy rules, contracts, conceptual
claims with a handful of predicates).  For arithmetic or quantifier-heavy
fragments, feed the same spec to an external solver instead.

The DPLL here is small but complete for CNF: unit propagation plus branching
with a greedy occurrence heuristic.  That is enough for the tiny instances
this tool produces (tens of ground atoms).
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple


class SpecError(Exception):
    """The specification contains a construct the auditor cannot ground."""


# --------------------------------------------------------------------- CNF


def _clean_clauses(clauses):
    """Drop tautological and empty clauses."""
    out = []
    for cl in clauses:
        seen = set()
        taut = False
        for lit in cl:
            if -lit in seen:
                taut = True
                break
            seen.add(lit)
        if taut:
            continue
        if seen:
            out.append(list(seen))
    return out


class Solver:
    """DPLL over integer literals (1-based vars, sign carries polarity)."""

    def __init__(self, clauses, nvars):
        self.clauses = _clean_clauses(clauses)
        self.nvars = nvars

    def solve(self, extra_clauses=(), assumptions=()):
        """Return ("sat", model) or ("unsat", None)."""
        clauses = list(self.clauses)
        clauses.extend([list(c) for c in extra_clauses])
        for a in assumptions:
            clauses.append([a])
        assign = {}
        trail = []
        model = self._search(clauses, assign, trail)
        if model is None:
            return "unsat", None
        return "sat", dict(model)

    def _search(self, clauses, assign, trail):
        checkpoint = len(trail)
        while True:
            unit = None
            conflict = False
            for cl in clauses:
                unassigned = []
                satisfied = False
                for lit in cl:
                    val = assign.get(abs(lit))
                    if val is None:
                        unassigned.append(lit)
                    elif (val and lit > 0) or ((not val) and lit < 0):
                        satisfied = True
                        break
                if satisfied:
                    continue
                if not unassigned:
                    conflict = True
                    break
                if len(unassigned) == 1 and unit is None:
                    unit = unassigned[0]
            if conflict:
                break
            if unit is None:
                break
            v = abs(unit)
            assign[v] = unit > 0
            trail.append(v)
        if conflict:
            self._undo(trail, assign, checkpoint)
            return None
        if all(self._clause_sat(cl, assign) for cl in clauses):
            return dict(assign)
        best = None
        best_score = -1
        for cl in clauses:
            for lit in cl:
                v = abs(lit)
                if v in assign:
                    continue
                score = 0
                for c2 in clauses:
                    if lit in c2 or -lit in c2:
                        score += 1
                if score > best_score:
                    best_score = score
                    best = v
        if best is None:
            return dict(assign)
        for val in (True, False):
            assign[best] = val
            trail.append(best)
            res = self._search(clauses, assign, trail)
            if res is not None:
                return res
        self._undo(trail, assign, checkpoint)
        return None

    @staticmethod
    def _clause_sat(cl, assign):
        for lit in cl:
            val = assign.get(abs(lit))
            if val is None:
                continue
            if (val and lit > 0) or ((not val) and lit < 0):
                return True
        return False

    @staticmethod
    def _undo(trail, assign, checkpoint):
        while len(trail) > checkpoint:
            assign.pop(trail.pop(), None)
