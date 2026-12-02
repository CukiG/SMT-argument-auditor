"""Lean-side trust audit: what does a "verified" proof actually depend on?

A Lean proof is only as trustworthy as its axiom set, and two failure modes
stay invisible in a tactic transcript:

  * sorryAx -- the goal was closed with the "sorry" placeholder, so nothing
    was actually proved;
  * a custom axiom -- the statement was *assumed* rather than derived.

Both are visible in one command: "#print axioms MyTheorem".

This matters for assistants, because "I checked it in Lean" is only meaningful
if the assistant also checked what the proof rests on.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

STANDARD_AXIOMS = ("propext", "Classical.choice", "Quot.sound")


def parse_axioms(output: str) -> List[str]:
    """Extract the axiom names from "#print axioms" output.

    Handles the shapes Lean actually prints, e.g.
      "'Foo' depends on axioms: [propext, Classical.choice]"
      "Foo does not depend on any axioms"
    """
    if not output:
        return []
    text = output.strip()
    if "does not depend on any axioms" in text:
        return []
    m = re.search(r"\[([^\]]*)\]", text)
    if not m:
        return []
    return [a.strip() for a in m.group(1).split(",") if a.strip()]


def audit_axioms(output: str) -> Dict:
    """Classify the axiom set of a Lean theorem."""
    axioms = parse_axioms(output)
    sorry = [a for a in axioms if a.lower().startswith("sorry")]
    standard = [a for a in axioms if a in STANDARD_AXIOMS]
    custom = [
        a
        for a in axioms
        if a not in STANDARD_AXIOMS and not a.lower().startswith("sorry")
    ]
    if sorry:
        verdict = "contains_sorry"
        detail = (
            "The proof depends on %s: the goal was closed with the sorry placeholder. "
            "Nothing was proved." % ", ".join(sorry)
        )
    elif custom:
        verdict = "custom_axioms"
        detail = (
            "The proof depends on axiom(s) you introduced yourself (%s). The statement "
            "was assumed, not derived." % ", ".join(custom)
        )
    elif not axioms:
        verdict = "self_contained"
        detail = "The proof depends on no axioms at all."
    else:
        verdict = "standard"
        detail = "The proof depends only on the standard axioms (%s)." % ", ".join(
            standard
        )
    if verdict == "standard" and "Classical.choice" in axioms:
        detail += (
            " Note: Classical.choice means the proof is not constructive -- it uses the "
            "law of excluded middle, which matters when decidability is the point."
        )
    return {
        "axioms": axioms,
        "verdict": verdict,
        "detail": detail,
        "constructive": "Classical.choice" not in axioms,
        "advice": {
            "contains_sorry": "Do not report this as verified. The goal was never proved.",
            "custom_axioms": "Report the assumption explicitly, and say which parts are proven.",
            "self_contained": "Safe to report as verified.",
            "standard": "Safe to report as verified, noting that it uses classical logic.",
        }[verdict],
    }


def trust_checklist() -> List[Dict]:
    """The checks an assistant should run before saying 'I verified this in Lean'."""
    return [
        {
            "step": 1,
            "check": "the goal is closed with a real proof term, not 'sorry'",
            "how": "grep the elaborated term for sorryAx; #print axioms exposes it",
        },
        {
            "step": 2,
            "check": "the proof introduces no custom axioms",
            "how": "#print axioms TheTheorem -- expect only propext, Classical.choice, Quot.sound",
        },
        {
            "step": 3,
            "check": "the solver output was replayed, not trusted",
            "how": "for SMT bridges: are the reconstructed steps proof terms, or is solver "
            "output taken on faith? lean-smt reconstructs cvc5 proofs and leaves un-replayable "
            "steps as subgoals; lean-auto currently trusts SMT solver output and warns about it",
        },
        {
            "step": 4,
            "check": "the statement being proved is the statement you meant",
            "how": "back-translate, then check the back-translation against concrete instances",
        },
        {
            "step": 5,
            "check": "the trust base is small and inspectable",
            "how": "Lean kernel plus imported libraries; check nothing heavy or untrusted is imported",
        },
    ]
