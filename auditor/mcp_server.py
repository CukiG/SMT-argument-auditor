"""Zero-dependency MCP (Model Context Protocol) stdio server.

Speaks JSON-RPC 2.0 over newline-delimited JSON on stdin/stdout, which is
what the MCP stdio transport expects.  No SDK required, so it starts anywhere
a Python 3 interpreter exists -- including a Lambda or a container with no
package manager access.

  python3 -m auditor.mcp_server            # stdio
  python3 -m auditor.mcp_server --dump-tools   # tool schemas for wiring
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

from . import lean
from . import report as report_mod
from .engine import audit

SERVER_NAME = "smt-argument-auditor"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2024-11-05"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES_DIR = os.path.join(ROOT, "examples")

FORMULA_DESCRIPTION = (
    "Formula AST (JSON). Nodes: "
    '{"k":"atom","pred":P,"args":[terms]} | '
    '{"k":"all","sort":S,"var":v,"f":F} | '
    '{"k":"exists","sort":S,"var":v,"f":F} | '
    '{"k":"and","fs":[F]} | {"k":"or","fs":[F]} | '
    '{"k":"not","f":F} | {"k":"implies","a":F,"b":F} | '
    '{"k":"iff","a":F,"b":F} | {"k":"eq","a":term,"b":term} | '
    '{"k":"bool","v":true}. '
    'Terms: {"k":"var","name":v} (bound by a quantifier) or {"k":"const","name":c}.'
)

PREMISE_SCHEMA = {
    "type": "object",
    "description": "A premise, in the words of the user and as formalized.",
    "properties": {
        "id": {"type": "string", "description": "short id, e.g. p1"},
        "text": {"type": "string", "description": "the premise as the user stated it"},
        "formula": {"type": "object", "description": FORMULA_DESCRIPTION},
    },
    "required": ["text", "formula"],
}

READING_SCHEMA = {
    "type": "object",
    "description": "One reading of the claim: the same prose, formalized differently.",
    "properties": {
        "name": {"type": "string", "description": "reading label, e.g. R1"},
        "text": {"type": "string", "description": "how this reading interprets the claim"},
        "premises": {"type": "array", "items": PREMISE_SCHEMA},
        "conclusion": {
            "type": "object",
            "description": "the claim under test",
            "properties": {
                "id": {"type": "string"},
                "text": {"type": "string"},
                "formula": {"type": "object", "description": FORMULA_DESCRIPTION},
            },
            "required": ["text", "formula"],
        },
        "assumptions_added": {
            "type": "array",
            "items": {"type": "string"},
            "description": "premises the formalization had to add that the user never stated",
        },
        "candidate_assumptions": {
            "type": "array",
            "items": PREMISE_SCHEMA,
            "description": "premises worth testing, to see which one actually carries the argument",
        },
    },
    "required": ["name", "premises", "conclusion"],
}

TOOLS = [
    {
        "name": "audit_argument",
        "description": (
            "Audit competing formalizations of a natural-language claim against a finite "
            "domain. Reports per-reading validity, counterexamples as concrete instances, "
            "vacuous (self-contradictory) premise sets, which premises actually do the "
            "work, whether rival readings disagree, and the premise that fills the gap. "
            "Use it to turn a vague argument into a checkable one before agreeing or "
            "disagreeing with the user."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "what the claim is about"},
                "sorts": {
                    "type": "object",
                    "description": "finite domains, e.g. {\"system\": {\"size\": 3}}",
                    "additionalProperties": {
                        "type": "object",
                        "properties": {
                            "size": {"type": "integer"},
                            "elements": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
                "predicates": {
                    "type": "object",
                    "description": "unary/binary predicates, e.g. {\"certified\": [\"system\"]}",
                    "additionalProperties": {"type": "array", "items": {"type": "string"}},
                },
                "constants": {
                    "type": "object",
                    "description": "named constants, e.g. {\"default\": \"system\"}",
                    "additionalProperties": {"type": "string"},
                },
                "readings": {"type": "array", "items": READING_SCHEMA},
                "format": {"type": "string", "enum": ["markdown", "json"], "default": "markdown"},
            },
            "required": ["readings"],
        },
    },
    {
        "name": "audit_lean_axioms",
        "description": (
            "Classify what a Lean proof actually depends on, from the output of "
            "'#print axioms'. Detects sorryAx (the goal was never proved) and custom "
            "axioms (the statement was assumed). Run this before telling a user that "
            "something was 'verified in Lean'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output": {
                    "type": "string",
                    "description": "the raw text printed by '#print axioms MyTheorem'",
                }
            },
            "required": ["output"],
        },
    },
    {
        "name": "lean_trust_checklist",
        "description": (
            "The ordered checks an assistant should run before claiming a Lean proof "
            "verifies anything: sorry-freedom, axiom hygiene, replay-versus-trust for "
            "SMT bridges, statement fidelity, and trust-base size."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_examples",
        "description": "List the bundled example specs (policy chain, hidden premise, vacuous premises).",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _text_result(text: str) -> Dict:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _error_result(text: str) -> Dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _call_tool(name: str, args: Dict) -> Dict:
    if name == "audit_argument":
        spec = {
            "title": args.get("title", "Argument audit"),
            "sorts": args.get("sorts", {}),
            "predicates": args.get("predicates", {}),
            "constants": args.get("constants", {}),
            "readings": args.get("readings", []),
        }
        try:
            result = audit(spec)
        except Exception as exc:  # keep the server alive on a bad spec
            return _error_result("could not audit this spec: %s" % exc)
        if args.get("format") == "json":
            return _text_result(json.dumps(result, indent=2, ensure_ascii=False))
        return _text_result(report_mod.render(result))
    if name == "audit_lean_axioms":
        return _text_result(
            json.dumps(lean.audit_axioms(args.get("output", "")), indent=2)
        )
    if name == "lean_trust_checklist":
        items = lean.trust_checklist()
        lines = []
        for item in items:
            lines.append("%d. %s\n   how: %s" % (item["step"], item["check"], item["how"]))
        return _text_result("\n".join(lines))
    if name == "list_examples":
        if not os.path.isdir(EXAMPLES_DIR):
            return _text_result("no examples bundled")
        names = sorted(n for n in os.listdir(EXAMPLES_DIR) if n.endswith(".json"))
        return _text_result("\n".join(names))
    return _error_result("unknown tool: %s" % name)


def handle(msg: Dict) -> Optional[Dict]:
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}
    if method is None:
        return None
    if method == "initialize":
        proto = params.get("protocolVersion")
        use = proto if proto in PROTOCOL_VERSIONS else DEFAULT_PROTOCOL
        result = {
            "protocolVersion": use,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "Use audit_argument to check an argument the user is unsure about: give it "
                "two or more rival readings of the same prose, and it returns concrete "
                "instances that show what each reading permits. Use audit_lean_axioms "
                "before claiming a Lean proof verifies anything."
            ),
        }
    elif method in ("notifications/initialized", "notifications/cancelled"):
        return None
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": _call_tool(name, args),
        }
    elif method == "resources/list":
        result = {"resources": []}
    elif method == "prompts/list":
        result = {"prompts": []}
    else:
        if mid is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "error": {"code": -32601, "message": "method not found: %s" % method},
        }
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="auditor-mcp")
    parser.add_argument("--dump-tools", action="store_true", help="print tool schemas and exit")
    args = parser.parse_args(argv)
    if args.dump_tools:
        sys.stdout.write(json.dumps(TOOLS, indent=2) + "\n")
        return 0
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            sys.stderr.write("skipping non-JSON line\n")
            continue
        try:
            reply = handle(msg)
        except Exception as exc:
            reply = {
                "jsonrpc": "2.0",
                "id": msg.get("id"),
                "error": {"code": -32603, "message": "internal error: %s" % exc},
            }
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
