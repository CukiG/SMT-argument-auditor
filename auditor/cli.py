"""Command line interface.

  python3 -m auditor.cli audit examples/hidden_premise.json
  python3 -m auditor.cli audit spec.json --format json
  python3 -m auditor.cli examples
  python3 -m auditor.cli axiom-check "'Foo' depends on axioms: [propext]"
  python3 -m auditor.cli checklist
  python3 -m auditor.cli serve          # MCP stdio server
"""

import argparse
import json
import os
import sys

from . import lean
from . import report as report_mod
from .engine import audit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES_DIR = os.path.join(ROOT, "examples")


def cmd_audit(args):
    with open(args.spec, "r", encoding="utf-8") as fh:
        spec = json.load(fh)
    result = audit(spec, minimize=not args.no_minimize)
    if args.format == "json":
        sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(report_mod.render(result))
    return 0


def cmd_examples(args):
    if not os.path.isdir(EXAMPLES_DIR):
        sys.stderr.write("no examples directory found\n")
        return 1
    for name in sorted(os.listdir(EXAMPLES_DIR)):
        if name.endswith(".json"):
            sys.stdout.write(os.path.join(EXAMPLES_DIR, name) + "\n")
    return 0


def cmd_axiom_check(args):
    res = lean.audit_axioms(args.output)
    if args.format == "json":
        sys.stdout.write(json.dumps(res, indent=2) + "\n")
    else:
        sys.stdout.write(
            "%s\n%s\n%s\n" % (res["verdict"], res["detail"], res["advice"])
        )
    return 0


def cmd_checklist(args):
    for item in lean.trust_checklist():
        sys.stdout.write(
            "%d. %s\n   how: %s\n" % (item["step"], item["check"], item["how"])
        )
    return 0


def cmd_serve(args):
    from .mcp_server import main as serve_main

    return serve_main()


def main(argv=None):
    p = argparse.ArgumentParser(prog="auditor", description="SMT-style argument auditor")
    sub = p.add_subparsers(dest="cmd")

    a = sub.add_parser("audit", help="audit a JSON spec")
    a.add_argument("spec")
    a.add_argument("--format", choices=["markdown", "json"], default="markdown")
    a.add_argument(
        "--no-minimize", action="store_true", help="do not minimise the counterexample"
    )
    a.set_defaults(func=cmd_audit)

    e = sub.add_parser("examples", help="list bundled example specs")
    e.set_defaults(func=cmd_examples)

    x = sub.add_parser("axiom-check", help="classify the axioms a Lean theorem depends on")
    x.add_argument("output", help="the text printed by '#print axioms Foo'")
    x.add_argument("--format", choices=["text", "json"], default="text")
    x.set_defaults(func=cmd_axiom_check)

    c = sub.add_parser("checklist", help="the Lean trust checklist")
    c.set_defaults(func=cmd_checklist)

    s = sub.add_parser("serve", help="run the MCP stdio server")
    s.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    if not getattr(args, "func", None):
        p.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
