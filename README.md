# smt-argument-auditor

An Agent Skill (`SKILL.md`) + Z3 SMT backend that gives LLMs an uncorrelated formal referee for plain-language reasoning, contradiction detection, countermodels, and extensional scenario probing.

## What it does

- **Non-vacuous entailment audits** — checks `SAT(Premises)` before `UNSAT(Premises ∧ ¬Conclusion)`, so mutually contradictory premises can never "prove" an absurd conclusion.
- **Minimal unsat core** — identifies exactly which premises carry the proof, and which are unused.
- **Concrete countermodels** — when an argument is invalid, extracts a concrete satisfying assignment that refutes it.
- **Non-triviality probes** — flags uninterpreted sorts that the premises silently collapse to a one-element universe.
- **Extensional scenario probes** — `ENTAILED` / `REFUTED` / `CONTINGENT` verdicts on user-supplied edge cases, instead of paraphrasing encodings back in English.
- **Divergence detection** — audits 2+ competing formalizations of the same ambiguous claim and reports whether the ambiguity is load-bearing.
- **Trivial-conclusion detection** — flags a conclusion that follows from the declarations alone, so the premises did no work and the check carries no information.
- **Four-state assumption triage** — classifies candidate hidden premises as sufficient, unnecessary, insufficient alone, or (the important guard) contradicting the stated premises.
- **Countermodel-anchored attribution** — when one reading has a counterexample and another rules it out, names the premise that does the ruling.

## Repository layout

```text
smt-argument-auditor/
├── SKILL.md               # Agent Skills entry point (name, description, protocol)
├── README.md
├── requirements.txt
├── docs/
│   └── formal-verificators.md  # Origin conversation that led to this skill
└── scripts/
    ├── audit_smt.py       # Z3 engine (JSON on stdin -> JSON verdict)
    └── mcp_server.py      # Optional FastMCP wrapper
```

## Quick test

Requires Python 3.10+ (the standalone `audit_smt.py` engine also works on 3.8+).

```bash
pip install -r requirements.txt
python3 scripts/audit_smt.py --self-test
```

Expected: `"self_test_passed": true`.

## Usage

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

Use `"mode": "compare"` with an `"interpretations"` array to check competing readings of the same claim for load-bearing divergence. See `SKILL.md` for the full protocol and SMT-LIB2 authoring rules.

## Optional MCP server

```bash
pip install z3-solver fastmcp
python3 scripts/mcp_server.py
```

Point any MCP client (stdio transport) at the script:

```json
{
  "mcpServers": {
    "smt-auditor": {
      "command": "python3",
      "args": ["/ABS/PATH/TO/smt-argument-auditor/scripts/mcp_server.py"]
    }
  }
}
```

This exposes the `audit_smt` and `compare_smt_interpretations` tools.

## Installing as a skill

Drop this folder into your agent's skills directory, e.g.:

- Claude Code: `.claude/skills/smt-argument-auditor/`
- Codex CLI: `.codex/skills/smt-argument-auditor/`

Or package it as a `.zip` with `SKILL.md` at the archive root and upload it to apps that accept uploaded skills.

## Origin

This skill grew out of a multi-model conversation between the Nicholas Family (aka Cuki) and Claude Sonnet 5.5, ChatGPT, Gemini 4 Hydrogen, GLM-5.3, and Mavis (MiniMax-M3.1-Flash, aka MCode) on formal verification, autoformalization, and what SMT solvers can and cannot audit in plain-language reasoning. The full log is preserved in [`docs/formal-verificators.md`](docs/formal-verificators.md); the four core protocols in `SKILL.md` — lazy divergence checks, non-vacuity enforcement, extensional audit, and knowing when to exit — trace directly to that discussion.


## Zero-dependency fallback and a reporting layer

```scripts/audit_smt.py``` is the primary engine, and Z3 over SMT-LIB2 is the stronger tool whenever it is installed. Two gaps remain, and `auditor/` closes them without adding a dependency:

**It runs with nothing installed.** `auditor/` is stdlib-only: a Tseitin CNF encoder plus a small DPLL over a finite domain, with no `z3-solver` and no `fastmcp`. That matters in locked-down environments (no PyPI access, minimal containers, edge runtimes), where the Z3 path cannot run at all.

**It decides what the user is shown.** An SMT verdict says *that* a claim fails. It does not say what to put in front of a person. The reporting layer is built on the *auditability gradient* -- a concrete instance is judgeable in a second, a formal statement is judgeable with effort, a proof term is not judgeable at all -- so instances come first and proof terms never appear.

```bash
cd auditor
python3 -m auditor.cli audit examples/hidden_premise.json
python3 tests/test_auditor.py      # 20 tests, incl. a brute-force cross-check
```

What it adds on top of the Z3 script:

| addition | what it does |
|---|---|
| premise-ledger reporting | states each premise in the user's own words, lists the assumptions the formalisation had to add, and marks redundant premises |
| minimum sufficient premise set | the premises that actually carry the conclusion, so "this holds because of p2" is visible rather than inferred |
| assumption triage | tests candidate hidden premises in four states: sufficient, unnecessary, insufficient alone, and **CONTRADICTS_PREMISES** -- the guard that stops an invalid argument from being "fixed" by smuggling in a contradiction |
| countermodel-anchored diff | when one reading has a counterexample and another rules it out, names the premise that does the ruling: "the counterexample system3 breaks R2, and R1 rules it out specifically via premise p2" |
| `bound_k` in every payload | the exact ceiling that was checked, so a downstream model cannot read a bounded result as a proof |
| cross-reading gap attribution | when rival readings disagree, names the premise one reading has and the other lacks |
| witness extraction | the element that breaks the conclusion, called out by name |
| bounded verdict names | never "valid" or "contradictory": "no counterexample in models of size <= k" and "no model of size k" say exactly what was shown |
| universe probe | when the premises have no model of size k, the engine probes k+1 and k+2 and separates "your universe is too small" from "these premises need an infinite domain" |
| `trivial` verdict | the conclusion holds even without the premises, so the check carries no information |
| Lean axiom audit | `sorryAx` and custom axioms -- the two ways a "verified in Lean" claim misleads |
| a test suite | 20 tests, including a cross-check of the whole pipeline against exhaustive model enumeration |

The two engines overlap deliberately. Use `scripts/audit_smt.py` for arithmetic, quantifiers, and anything beyond a finite propositional domain; use `auditor/` when installation is impossible, or when the deliverable is the report rather than the verdict.

See [`docs/lean-bridge-notes.md`](docs/lean-bridge-notes.md) for the trust analysis of the Lean 4 SMT bridges and the checklist for claiming "I verified this in Lean".
