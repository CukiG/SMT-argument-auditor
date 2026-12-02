#!/usr/bin/env python3
"""Optional FastMCP server exposing audit_smt and compare_interpretations."""

from typing import Any
from fastmcp import FastMCP
from audit_smt import audit_claim, compare_interpretations

mcp = FastMCP("SMT Argument Auditor")


@mcp.tool()
def audit_smt(
    declarations: str,
    premises: list[dict[str, str]],
    conclusion: dict[str, str] | None = None,
    probes: list[dict[str, str]] | None = None,
    timeout_ms: int = 5000,
) -> dict[str, Any]:
    """
    Verify logical consistency and entailment via Z3 with automatic non-vacuity
    checks, unsat cores, concrete countermodels, and extensional scenario probes.
    """
    return audit_claim(
        {
            "declarations": declarations,
            "premises": premises,
            "conclusion": conclusion,
            "probes": probes or [],
            "timeout_ms": timeout_ms,
        }
    )


@mcp.tool()
def compare_smt_interpretations(
    interpretations: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Test 2+ competing SMT-LIB2 formalizations of the same natural-language claim
    and report whether ambiguity causes a load-bearing divergence in verdict.
    """
    return compare_interpretations({"interpretations": interpretations})


if __name__ == "__main__":
    # Use mcp.run(transport="streamable-http", port=8000) for remote/web clients
    mcp.run()
