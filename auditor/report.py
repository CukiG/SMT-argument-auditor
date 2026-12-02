"""Markdown rendering of an audit result.

Ordering principle (the auditability gradient): a human can judge a concrete
instance far better than a formal statement, and a formal statement far
better than a proof term.  So the report leads with instances, then the
premise ledger, then the formal-level verdict table.
"""

from __future__ import annotations

from typing import Dict, List

BT = chr(96)


def render(result: Dict) -> str:
    out = []
    out.append("# Audit card: %s" % result["title"])
    out.append("")
    out.append("**%s**" % result["headline"])
    out.append("")
    if result.get("caveat"):
        out.append("> %s" % result["caveat"])
        out.append("")

    out.append("## 1. Audit this first: the concrete case")
    out.append("")
    any_case = False
    for rec in result["reads"]:
        if rec["counterexample"] and rec["instance"]:
            any_case = True
            out.append(
                "**%s -- a world that satisfies the premises and breaks the conclusion.**"
                % rec["name"]
            )
            out.append("")
            for line in rec["instance"]:
                out.append("- %s" % line)
            if rec.get("witness"):
                out.append("")
                out.append(
                    "The element that breaks the conclusion: **%s**."
                    % ", ".join(rec["witness"])
                )
            out.append("")
    for pair in result["pairs"]:
        if pair.get("countermodel_note"):
            any_case = True
            out.append("**%s vs %s -- which premise rules the counterexample out.**" % (pair["a"], pair["b"]))
            out.append("")
            out.append(pair["countermodel_note"][0].upper() + pair["countermodel_note"][1:] + ".")
            out.append("")
        if pair["status"] == "gap":
            any_case = True
            out.append(
                "**%s vs %s -- the missing premise.** %s"
                % (pair["a"], pair["b"], pair["detail"])
            )
            out.append("")
        elif pair["status"] == "discriminates":
            any_case = True
            out.append(
                "**%s vs %s -- the case that separates the two readings.** %s"
                % (pair["a"], pair["b"], pair["detail"])
            )
            out.append("")
            for line in pair["instance"]:
                out.append("- %s" % line)
            out.append("")
    if not any_case:
        out.append("_(no counterexample found in any reading)_")
        out.append("")

    out.append("## 2. Premise ledger")
    out.append("")
    for rec in result["reads"]:
        out.append("### %s -- %s" % (rec["name"], rec["text"] or "no description"))
        out.append("")
        if rec["premise_texts"]:
            out.append("Premises as formalized:")
            for p in rec["premise_texts"]:
                out.append("- " + BT + p["id"] + BT + " " + p["text"])
        else:
            out.append("Premises as formalized: _(none)_")
        out.append("")
        if rec["assumptions_added"]:
            out.append("Assumptions the formalisation had to add (you did not state these):")
            for a in rec["assumptions_added"]:
                out.append("- %s" % a)
            out.append("")
        if rec["min_sufficient"]:
            out.append(
                "Minimum sufficient premises: "
                + ", ".join(BT + i + BT for i in rec["min_sufficient"])
                + " -- everything else does no work."
            )
        elif rec["verdict"] == "invalid":
            out.append(
                "Minimum sufficient premises: _none_ -- no subset of the stated premises "
                "gets you there. A premise is missing."
            )
        if rec["redundant"]:
            out.append(
                "Redundant premises: " + ", ".join(BT + i + BT for i in rec["redundant"]) + "."
            )
        if rec.get("universe_note"):
            out.append("Universe: %s." % rec["universe_note"])
            out.append("")
        for cand in rec["candidates"]:
            out.append(
                "- Candidate assumption "
                + BT
                + cand["id"]
                + BT
                + " ("
                + cand["text"]
                + "): "
                + cand["label"]
            )
        if rec["error"]:
            out.append("- Not grounded: %s" % rec["error"])
        out.append("")

    out.append("## 3. Per-reading results")
    out.append("")
    out.append("| Reading | Premises satisfiable | Holds in all models <= k | Counterexample | Verdict |")
    out.append("|---|---|---|---|---|")
    for rec in result["reads"]:
        cons = "yes" if rec["consistent"] else "no model of size k"
        foll = "yes" if rec["verdict"] in ("no_counterexample", "trivial") else "no"
        if rec["verdict"] in ("no_model", "universe_too_small", "unsupported"):
            foll = "n/a"
        out.append(
            "| %s | %s | %s | %s | %s |"
            % (
                rec["name"],
                cons,
                foll,
                "yes" if rec["counterexample"] else "no",
                rec["verdict_label"],
            )
        )
    out.append("")

    out.append("## 4. What this does and does not check")
    out.append("")
    out.append("Checked:")
    for item in result["scope"]["checked"]:
        out.append("- %s" % item)
    out.append("")
    out.append("Not checked:")
    for item in result["scope"]["not_checked"]:
        out.append("- %s" % item)
    out.append("")

    out.append("## 5. Questions this raises for you")
    out.append("")
    if result["questions"]:
        for i, q in enumerate(result["questions"], 1):
            out.append("%d. %s" % (i, q["q"]))
    else:
        out.append("_nothing: the readings agree and no premise is missing._")
    out.append("")
    return "\n".join(out)
