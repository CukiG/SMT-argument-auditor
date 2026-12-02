"""Builds the bundled example specs.

  python3 examples/build_examples.py

Each example encodes one failure mode the auditor is supposed to catch.
"""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def V(name):
    return {"k": "var", "name": name}


def P(pred, *args):
    return {"k": "atom", "pred": pred, "args": list(args)}


def ALL(sort, body, var="x"):
    return {"k": "all", "sort": sort, "var": var, "f": body}


def EX(sort, body, var="x"):
    return {"k": "exists", "sort": sort, "var": var, "f": body}


def IMP(a, b):
    return {"k": "implies", "a": a, "b": b}


def NOT(f):
    return {"k": "not", "f": f}


CERT = lambda v: P("certified", V(v))
AUD = lambda v: P("audited", V(v))
LOG = lambda v: P("logged", V(v))
REV = lambda v: P("reviewed", V(v))
XP = lambda v: P("X", V(v))
YP = lambda v: P("Y", V(v))
REG = lambda v: P("registered", V(v))
CERT_SUP = lambda v: P("certified", V(v))


def example_policy_chain():
    return {
        "title": "Certification chain: certified -> audited -> logged",
        "sorts": {"system": {"size": 3}},
        "predicates": {
            "certified": ["system"],
            "audited": ["system"],
            "logged": ["system"],
            "reviewed": ["system"],
        },
        "readings": [
            {
                "name": "R1",
                "text": "Literal reading: every certified system is audited, and every audited system is logged.",
                "premises": [
                    {
                        "id": "p1",
                        "text": "Every certified system is audited.",
                        "formula": ALL("system", IMP(CERT("x"), AUD("x"))),
                    },
                    {
                        "id": "p2",
                        "text": "Every audited system is logged.",
                        "formula": ALL("system", IMP(AUD("x"), LOG("x"))),
                    },
                ],
                "conclusion": {
                    "id": "c1",
                    "text": "Every certified system is logged.",
                    "formula": ALL("system", IMP(CERT("x"), LOG("x"))),
                },
            },
            {
                "name": "R2",
                "text": "The reading where the audit trail is a review record, not a log entry.",
                "premises": [
                    {
                        "id": "p1",
                        "text": "Every certified system is audited.",
                        "formula": ALL("system", IMP(CERT("x"), AUD("x"))),
                    },
                    {
                        "id": "p2",
                        "text": "Every audited system is reviewed.",
                        "formula": ALL("system", IMP(AUD("x"), REV("x"))),
                    },
                ],
                "conclusion": {
                    "id": "c1",
                    "text": "Every certified system is logged.",
                    "formula": ALL("system", IMP(CERT("x"), LOG("x"))),
                },
            },
        ],
    }


def example_hidden_premise():
    return {
        "title": "Every system with property X also has property Y",
        "sorts": {"system": {"size": 3}},
        "predicates": {"X": ["system"], "Y": ["system"], "registered": ["system"]},
        "readings": [
            {
                "name": "R1-as-stated",
                "text": "As stated: X-systems are in the catalogue, and the conclusion is that X-systems have Y.",
                "premises": [
                    {
                        "id": "p1",
                        "text": "Every system with property X is registered in the catalogue.",
                        "formula": ALL("system", IMP(XP("x"), REG("x"))),
                    }
                ],
                "conclusion": {
                    "id": "c1",
                    "text": "Every system with property X also has property Y.",
                    "formula": ALL("system", IMP(XP("x"), YP("x"))),
                },
                "candidate_assumptions": [
                    {
                        "id": "a1",
                        "text": "Every registered system has property Y.",
                        "formula": ALL("system", IMP(REG("x"), YP("x"))),
                    }
                ],
                "assumptions_added": [
                    "'catalogue' is exhaustive for X-systems, and 'property' is applied consistently"
                ],
            },
            {
                "name": "R2-with-recovered-premise",
                "text": "The reading that restores the premise the argument actually needed.",
                "premises": [
                    {
                        "id": "p1",
                        "text": "Every system with property X is registered in the catalogue.",
                        "formula": ALL("system", IMP(XP("x"), REG("x"))),
                    },
                    {
                        "id": "p2",
                        "text": "Every registered system has property Y.",
                        "formula": ALL("system", IMP(REG("x"), YP("x"))),
                    },
                ],
                "conclusion": {
                    "id": "c1",
                    "text": "Every system with property X also has property Y.",
                    "formula": ALL("system", IMP(XP("x"), YP("x"))),
                },
            },
        ],
    }


def example_vacuous():
    return {
        "title": "Supplier certification: a premise set that contradicts itself",
        "sorts": {"supplier": {"size": 2}},
        "predicates": {"certified": ["supplier"]},
        "readings": [
            {
                "name": "R1",
                "text": "All suppliers are certified, and at least one supplier is not certified.",
                "premises": [
                    {
                        "id": "p1",
                        "text": "Every supplier is certified.",
                        "formula": ALL("supplier", CERT_SUP("x")),
                    },
                    {
                        "id": "p2",
                        "text": "Some supplier is not certified.",
                        "formula": EX("supplier", NOT(CERT_SUP("x"))),
                    },
                ],
                "conclusion": {
                    "id": "c1",
                    "text": "Every supplier is certified.",
                    "formula": ALL("supplier", CERT_SUP("x")),
                },
            }
        ],
    }




def example_infinite_domain():
    """A strict partial order with no maximum: consistent, but not finite.

    Unsatisfiable over EVERY finite domain, satisfiable over the naturals.
    A bounded solver that reports 'your premises contradict each other' here
    is wrong; the honest verdict is 'no finite model'.
    """
    R = lambda x, y: {"k": "atom", "pred": "lt",
                      "args": [{"k": "var", "name": x}, {"k": "var", "name": y}]}
    NE = lambda x, y: {"k": "not", "f": {"k": "eq",
                                        "a": {"k": "var", "name": x},
                                        "b": {"k": "var", "name": y}}}
    succ = {"k": "exists", "sort": "node", "var": "y",
            "f": {"k": "and", "fs": [R("x", "y"), NE("x", "y")]}}
    transitive = {
        "k": "all", "sort": "node", "var": "z",
        "f": {"k": "all", "sort": "node", "var": "y",
              "f": {"k": "implies",
                    "a": {"k": "and", "fs": [R("x", "y"), R("y", "z")]},
                    "b": R("x", "z")}},
    }
    return {
        "title": "A strict partial order with no maximum (needs an infinite domain)",
        "sorts": {"node": {"size": 3}},
        "predicates": {"lt": ["node", "node"]},
        "readings": [
            {
                "name": "R1",
                "text": "Every element has a greater element, and the order is strict and transitive.",
                "premises": [
                    {
                        "id": "p1",
                        "text": "Every element has a distinct successor.",
                        "formula": {"k": "all", "sort": "node", "var": "x", "f": succ},
                    },
                    {
                        "id": "p2",
                        "text": "The order is irreflexive.",
                        "formula": {"k": "all", "sort": "node", "var": "x",
                                    "f": {"k": "not", "f": R("x", "x")}},
                    },
                    {
                        "id": "p3",
                        "text": "The order is transitive.",
                        "formula": {"k": "all", "sort": "node", "var": "x", "f": transitive},
                    },
                ],
                "conclusion": {
                    "id": "c1",
                    "text": "Every element has a greater element.",
                    "formula": {"k": "all", "sort": "node", "var": "x",
                                "f": {"k": "exists", "sort": "node", "var": "y",
                                      "f": R("x", "y")}},
                },
            }
        ],
    }


def example_universe_too_small():
    """The premises need three elements; the spec declared two."""
    NE = lambda x, y: {"k": "not", "f": {"k": "eq",
                                        "a": {"k": "var", "name": x},
                                        "b": {"k": "var", "name": y}}}
    return {
        "title": "The declared universe is too small to decide this reading",
        "sorts": {"s": {"size": 2}},
        "predicates": {"P": ["s"]},
        "readings": [
            {
                "name": "R1",
                "text": "Three distinct actors are involved, but the spec declared two.",
                "premises": [
                    {
                        "id": "p1",
                        "text": "There are at least three distinct actors.",
                        "formula": {
                            "k": "exists", "sort": "s", "var": "x",
                            "f": {"k": "exists", "sort": "s", "var": "y",
                                  "f": {"k": "exists", "sort": "s", "var": "z",
                                        "f": {"k": "and",
                                              "fs": [NE("x", "y"), NE("y", "z"), NE("x", "z")]}}},
                        },
                    }
                ],
                "conclusion": {
                    "id": "c1",
                    "text": "Every actor is covered.",
                    "formula": {"k": "all", "sort": "s", "var": "x",
                                "f": {"k": "atom", "pred": "P", "args": [{"k": "var", "name": "x"}]}},
                },
            }
        ],
    }


EXAMPLES = {
    "policy_chain.json": example_policy_chain,
    "hidden_premise.json": example_hidden_premise,
    "vacuous_premises.json": example_vacuous,
    "infinite_domain.json": example_infinite_domain,
    "universe_too_small.json": example_universe_too_small,
}


def main():
    for name, fn in EXAMPLES.items():
        path = os.path.join(HERE, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(fn(), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print("wrote %s" % path)


if __name__ == "__main__":
    main()
