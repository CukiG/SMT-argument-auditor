# The Lean side of the trust story

A short, sourced companion to `SKILL.md`. It covers what an assistant must
check before saying "I verified this in Lean", and why the SMT bridge is not
the free lunch it looks like.

## The bridge is where trust is added, not removed

The usual claim is that a proof checker breaks the correlation between an
LLM's blind spots and the check itself, because the referee shares none of
the model's priors. That holds at the *kernel* level. The two real Lean 4
SMT bridges sit somewhere in the middle, and they differ in an instructive
way:

- **lean-smt** (Gabriel ✦) reconstructs cvc5's CPC proofs into native Lean
  proof terms. Steps that cannot be reconstructed are surfaced as subgoals
  for the user to discharge, so the reconstruction is sound but incomplete.
  ([arXiv:2505.15796](https://arxiv.org/html/2505.15796v1),
  [github.com/ufmg-smite/lean-smt](https://github.com/ufmg-smite/lean-smt))
- **lean-auto** (Gabriel Ebner) currently supports proof reconstruction for
  *native provers* only. For Z3 and CVC5 it "will mark the problem as solved
  in Lean 4, but will generate a warning to indicate that Lean-auto trusts
  the ATPs' output".
  ([arXiv:2505.14929](https://arxiv.org/abs/2505.14929))

So the honest formulation is: **the solver output is a new trusted artifact
introduced by the bridge**, and whether it is checked or trusted depends on
the bridge. "We used Lean" is not by itself a trust statement; "we used Lean
and the proof was replayed into kernel-checked terms" is.

## The axiom audit: what a verified proof actually rests on

Two failure modes stay invisible in a tactic transcript:

- `sorryAx` — the goal was closed with the `sorry` placeholder, so nothing
  was proved;
- a custom axiom — the statement was *assumed* rather than derived.

Both are visible in one command:

```bash
python3 -m auditor.cli axiom-check "'Foo' depends on axioms: [propext, Classical.choice, Quot.sound]"
```

which classifies the axiom set as `standard`, `self_contained`,
`contains_sorry` or `custom_axioms`, and notes whether the proof depends on
`Classical.choice` (i.e. whether it is constructive). For reference, Lean
exposes `sorryAx` through `#print axioms`; see the
[tactic reference](https://lean-lang.org/doc/reference/latest/Tactic-Proofs/Tactic-Reference/).

## Checklist before claiming "I checked this in Lean"

1. The goal is closed with a real proof term, not `sorry` — check
   `#print axioms` for `sorryAx`.
2. The proof introduces no custom axioms — expect only `propext`,
   `Classical.choice`, `Quot.sound`.
3. The solver output was *replayed*, not trusted — see the bridge notes above.
4. The statement proved is the statement intended — back-translate, then check
   the back-translation against concrete instances rather than against the
   original prose.
5. The trust base is small and inspectable — the Lean kernel plus whatever
   was imported.

`python3 -m auditor.cli checklist` prints the same five steps.

## The auditability gradient

The ordering principle this repository's reporting layer is built on:

> a concrete **instance** → a formal **statement** → a proof **term**

A user can judge "there is a refund over 100 that was approved" against their
intent in about a second. They cannot judge `∀x. P(x) → Q(x)` against
intent, and they cannot judge a proof term at all. Wolfram Alpha's failure
mode was not that its answer was wrong but that its audit line ("input
interpretation") was possible-but-never-forced — an audit nobody can perform
is decoration. So: show instances, never proof terms, and attach every
question to a concrete case.
