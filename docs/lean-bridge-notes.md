# The Lean side of the trust story

A short, sourced companion to `SKILL.md`. It covers what an assistant must
check before saying "I verified this in Lean", and why the SMT bridge is not
the free lunch it looks like.

## Two properties, not one

The usual claim is that a proof checker breaks the correlation between an
LLM's blind spots and the check itself, because the referee shares none of
the model's priors. That is **one** property. A second, independent property
is the **trusted computing base**: how much code has to be trusted for the
verdict to mean anything.

They come apart, and conflating them produces wrong conclusions in both
directions -- it makes a big solver look less trustworthy than it is on the
correlation axis, and it makes "the kernel is tiny" look like a guarantee
about the whole pipeline.

| tool | correlated with the model's blind spots? | trusted for **soundness** | trusted for **completeness** |
|---|---|---|---|
| Z3 / cvc5 called directly | no | the solver, its libraries and your glue code -- the answer *is* the answer | the solver |
| lean-auto with an SMT solver | no | the solver's output is trusted, so the solver belongs in the soundness column; Lean only covers what it checks itself | solver + how much Lean automation can add |
| lean-smt, closed cleanly (no holes, clean `#print axioms`) | no | **the Lean kernel and the imported libraries only** | cvc5 and the replay code -- whether a proof is found at all |
| lean-smt, with a hole left | no | nothing yet: it fails closed (a subgoal, or `sorryAx` if you paper over it) | -- |
| a Lean proof by hand | no | the Lean kernel and your imports | -- |

Three consequences worth stating plainly:

1. **Uncorrelated is not the same as checked.** A solver you trust for its
   answer is still an uncorrelated referee; it simply has a much larger
   trusted base than Lean's kernel. The "external referee" claim survives
   every row of that table. What changes between rows is only the size of
   the base you are trusting.
2. **Soundness and completeness have different owners.** When lean-smt
   closes a goal with no holes, cvc5 and the replay code affect only
   *completeness*: the preprocessing is proof-producing and kernel-checked,
   and the replayed proof term is checked by the kernel, so a bug in cvc5 or
   in the replay code is *rejected* at kernel-check time rather than
   silently believed. The soundness of the whole pipeline rests on the Lean
   kernel and your imports. By contrast, lean-auto's SMT path takes the
   solver's word, so there the solver sits in the soundness column.
3. **Failing closed is a property of the bridge, not of the solver.** When
   lean-smt cannot replay a step it leaves a subgoal rather than accepting
   the solver's word. A hole that you fill with `sorry` surfaces in
   `#print axioms` as `sorryAx` -- so the bridge fails closed, and the
   axiom audit catches a closure that failed to stay closed.

## The axiom audit: what a verified proof actually rests on

Two failure modes stay invisible in a tactic transcript:

- `sorryAx` -- the goal was closed with the `sorry` placeholder, so nothing
  was proved;
- a custom axiom -- the statement was *assumed* rather than derived.

Both are visible in one command:

```bash
python3 -m auditor.cli axiom-check "'Foo' depends on axioms: [propext, Classical.choice, Quot.sound]"
```

which classifies the axiom set as `standard`, `self_contained`,
`contains_sorry` or `custom_axioms`, and notes whether the proof depends on
`Classical.choice` (i.e. whether it is constructive). For reference, Lean
exposes `sorryAx` through `#print axioms`; see the
[tactic reference](https://lean-lang.org/doc/reference/latest/Tactic-Proofs/Tactic-Reference/).

## Checklist before claiming "I verified this in Lean"

1. The goal is closed with a real proof term, not `sorry` -- check
   `#print axioms` for `sorryAx`.
2. The proof introduces no custom axioms -- expect only `propext`,
   `Classical.choice`, `Quot.sound`.
3. The solver output was *replayed*, not trusted -- see the table above.
4. The statement proved is the statement intended -- back-translate, then check
   the back-translation against concrete instances rather than against the
   original prose.
5. The trust base is small and inspectable -- the Lean kernel plus whatever
   was imported.

`python3 -m auditor.cli checklist` prints the same five steps.

## Sources

- lean-auto: Yicheng Qian, Joshua Clune, Clark Barrett, Jeremy Avigad,
  *"Lean-auto: An Interface between Lean 4 and Automated Theorem Provers"* --
  [arXiv:2505.14929](https://arxiv.org/abs/2505.14929). Currently supports
  proof reconstruction for native provers; for Z3 and CVC5 it marks a problem
  solved while warning that it trusts the ATP's output.
- lean-smt: Abdalrhman Mohamed, Tomaz Mascarenhas, Harun Khan, Haniel
  Barbosa, Andrew Reynolds, Yicheng Qian, Cesare Tinelli, Clark Barrett,
  *"lean-smt: An SMT tactic for discharging proof goals in Lean"* --
  [arXiv:2505.15796](https://arxiv.org/html/2505.15796v1),
  [github.com/ufmg-smite/lean-smt](https://github.com/ufmg-smite/lean-smt).
  Reconstructs cvc5's CPC proofs into Lean proof terms; steps that cannot be
  reconstructed are returned as subgoals.

## The auditability gradient

The ordering principle this repository's reporting layer is built on:

> a concrete **instance** -> a formal **statement** -> a proof **term**

A user can judge "there is a refund over 100 that was approved" against their
intent in about a second. They cannot judge `forall x. P(x) -> Q(x)` against
intent, and they cannot judge a proof term at all. Wolfram Alpha's failure
mode was not that its answer was wrong but that its audit line ("input
interpretation") was possible-but-never-forced -- an audit nobody can perform
is decoration. So: show instances, never proof terms, and attach every
question to a concrete case.

## Bounded results are not proofs

The stdlib engine in `auditor/` is a finite-domain model finder. Two
consequences, both now enforced in its verdict names:

1. **No counterexample is not validity.** `UNSAT(premises and not conclusion)`
   over a k-element universe shows the claim holds in every model of size
   <= k. A statement can hold in every small model and still fail on a
   larger one. So the verdict is "no counterexample ... (a bounded result,
   NOT a proof over unbounded domains)", never "valid".
2. **No model is not contradiction.** Premises with no model of size k may
   still be perfectly consistent -- a strict partial order with no maximum is
   unsatisfiable over every finite domain and satisfiable over the naturals.
   So the engine probes k+1 and k+2 before saying anything, and separates
   "no model of size k" (nothing found up to k+2) from "universe too small"
   (a model first appears at k+1).

Both traps are implemented as examples:
`examples/infinite_domain.json` and `examples/universe_too_small.json`.
