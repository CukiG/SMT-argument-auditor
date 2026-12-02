---
name: smt-argument-auditor
description: Audits natural-language claims, policy rules, and deductive arguments using an external Z3 SMT solver. Use when evaluating whether a conclusion follows from premises, checking rules for hidden contradictions, generating counterexamples, or resolving quantifier/scope ambiguities before answering.
---

# SMT Argument Auditor

Use `scripts/audit_smt.py` (or the `audit_smt` / `compare_smt_interpretations` MCP tools) as an uncorrelated formal referee for plain-language reasoning. Never claim an argument is "formally verified" unless the solver script actually ran and returned a non-vacuous verdict.

## Core Protocol

### 1. Run Lazy Divergence Checks First (Avoid Friction)
When a user's claim has 2–3 plausible readings (e.g., strict universal vs. exception-tolerant, inclusive vs. exclusive "or", narrow vs. wide quantifier scope):
- Encode the competing readings and pass them to `compare_interpretations`.
- **If all plausible interpretations yield the same verdict**, do not interrupt the user with formal pedantry—answer normally, optionally noting the check passed.
- **If interpretations diverge** (e.g., Reading A is `VALID` and Reading B returns `INVALID_COUNTEREXAMPLE`), stop and ask one surgical question using the concrete counterexample.

### 2. Never Trust Bare `UNSAT` (Non-Vacuity Is Mandatory)
`audit_smt.py` automatically checks `SAT(Premises)` before checking `UNSAT(Premises ∧ ¬Conclusion)`.
- If status is `INCONSISTENT_PREMISES`, report the exact conflicting premise IDs from `unsat_core`. Do **not** evaluate the conclusion—contradictory premises prove anything vacuously.
- If `forced_singleton_sorts` is non-empty, warn the user that the premises collapse an entity sort to a 1-element universe, which can make universal claims trivially true.

### 2b. A Conclusion That Needs No Premises (@@BT@@TRIVIAL_CONCLUSION@@BT@@)
Before reporting success, check whether the conclusion follows from the declarations alone -- `declarations` plus `(assert (not conclusion))`, with no premises in scope. If that is `UNSAT`, the status is `TRIVIAL_CONCLUSION@@BT@@: the premises did no work, so the check says nothing about the argument. Report that, not "verified".

### 2c. Candidate Assumptions Get a Four-State Triage
When you offer candidate hidden premises (`candidate_assumptions`), each one is classified:
- `CONTRADICTS_PREMISES` -- `Premises and a_i` is unsatisfiable. **The guard, and the most important state**: such an assumption would "prove" anything, so it must never be presented as a repair.
- `SUFFICIENT` -- adding it makes the conclusion follow.
- `INSUFFICIENT_ALONE` -- adding it is not enough on its own; the updated countermodel comes back with it.
- `UNNECESSARY` -- the argument already holds without it.

### 3. Audit Translations Extensionally, Not by Paraphrase
Do not merely paraphrase the SMT encoding back to the user in English (the same model blind spots corrupt both directions).
- Supply 2–3 concrete `probes` (edge-case scenarios) in the solver payload.
- Present the solver's `ENTAILED` / `REFUTED` / `CONTINGENT` verdicts on those concrete scenarios:
  > *"Under this formalization, Scenario A is forced true and Scenario B is ruled out. Does that match what you meant?"*

### 4. Know When to Exit
Everyday empirical, vague, or aesthetic claims do not compile cleanly. If formalization requires distorting the user's meaning, state which part was formalized (e.g., structural consistency) and explicitly flag empirical or normative premises as outside the solver's scope.

## How to Invoke the Script

Pipe JSON to stdin:
```bash
python3 scripts/audit_smt.py << 'EOF'
{
  "mode": "audit",
  "declarations": "(declare-sort System 0) (declare-fun X (System) Bool) (declare-fun Y (System) Bool) (declare-const s1 System)",
  "premises": [
    {"id": "p1_universal", "smt": "(forall ((s System)) (=> (X s) (Y s)))"},
    {"id": "p2_obs", "smt": "(X s1)"}
  ],
  "conclusion": {"id": "c1", "smt": "(Y s1)"},
  "probes": [
    {"id": "probe_no_X_has_Y", "smt": "(exists ((s System)) (and (not (X s)) (Y s)))"}
  ]
}
EOF
```
For divergence checking across competing readings, use "mode": "compare" with an "interpretations" array (each item containing label, declarations, premises, optional conclusion, and optional probes).

Compare mode also returns a `pairs` array. For a pair where one reading has a counterexample and the other holds, it reports `added_in_b`, `modified_in_b`, and -- when the counterexample can be pinned -- `ruling_premise`: the premise of the surviving reading that rules that counterexample out. Use it to close the loop in one sentence: "the counterexample breaks Reading A, and Reading B rules it out specifically via premise p2."

## SMT-LIB2 Authoring Rules
- Put all (declare-sort ...), (declare-const ...), (declare-fun ...), and (define-fun ...) statements in declarations. Never put (assert ...) inside declarations.
- Give every premise a short, human-readable id (e.g., p1_rule, p2_exception) so unsat_core outputs map straight back to prose.
- If the tool returns SYNTAX_ERROR, fix the SMT-LIB2 expression and rerun before answering.


## 5. Report by the auditability gradient, not by verdict

`auditor/` adds the reporting layer. Its rule: **instance, then formal statement, then proof term** -- in that order, and never show a proof term.

- Lead with the concrete case: the element that breaks the conclusion, rendered as a small world the user can judge.
- Then the premise ledger: each premise in the user's own words, the assumptions the formalisation had to add, and the minimum sufficient premise set.
- Then the verdict table, then the questions -- each question attached to its instance.

If the readings disagree, the headline is "the reading decides the answer", not "invalid". One question with a concrete case attached beats three abstract objections.

When reporting a candidate premise, use the four-state vocabulary:
@@BT@@SUFFICIENT@@BT@@, @@BT@@UNNECESSARY@@BT@@, @@BT@@INSUFFICIENT_ALONE@@BT@@, and
@@BT@@CONTRADICTS_PREMISES@@BT@@ -- the last one matters most, because an assumption
that contradicts the stated premises would "prove" anything, and must never
be presented as a fix.

When one reading yields a counterexample and another rules it out, report the
premise that does the ruling ("the counterexample system3 breaks R2, and R1
rules it out specifically via premise p2"). Always carry @@BT@@bound_k@@BT@@ -- the
universe size that was actually checked.

Four extra checks the reporting layer makes:

1. **Vacuity** -- the premises may contradict each other, and contradictory premises prove anything.
2. **Triviality** -- the conclusion may hold regardless of the premises, in which case the check carries no information.
3. **Premise minimality** -- which premises do the work and which are decoration.
4. **Gap attribution** -- when two readings disagree, which premise one has and the other lacks.

### Verdict vocabulary across the two backends

`scripts/audit_smt.py` (Z3) and `auditor/` (bounded, stdlib) do not share a
vocabulary, and the difference matters: the stdlib engine never says
"valid", because a finite-domain result is not a proof.

| `auditor/` verdict | meaning | nearest `audit_smt.py` verdict |
|---|---|---|
| `no_counterexample` | no witness among models of size <= k | `VALID` -- but bounded |
| `invalid` | a model of the premises where the conclusion fails | `INVALID_COUNTEREXAMPLE` |
| `no_model` | no model of the premises at size k (probed to k+2) | `INCONSISTENT_PREMISES` |
| `universe_too_small` | a model first appears at k+1 | (no equivalent) |
| `trivial` | holds even without the premises | (no equivalent) |

When reporting a result from `auditor/`, say "no counterexample in this
universe", never "valid". If Z3 is installed and the claim is numeric or
quantified, prefer `scripts/audit_smt.py`: it reasons over an unbounded
domain and can prove, not only refute.

## 6. Lean claims

Before saying "I checked this in Lean", run the axiom audit on the output of `#print axioms`:

```bash
python3 -m auditor.cli axiom-check "'Foo' depends on axioms: [propext, sorryAx]"
```

`sorryAx` means the goal was never proved; a custom axiom means the statement was assumed. Either one makes "verified in Lean" false. `python3 -m auditor.cli checklist` prints the full five-step trust checklist, and `docs/lean-bridge-notes.md` explains why the SMT bridge itself introduces a new trusted artifact.
