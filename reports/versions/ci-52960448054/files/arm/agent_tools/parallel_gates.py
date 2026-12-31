"""Run the promotion gates concurrently in one fail-closed batch.

The three promotion gates (ruff, bandit and the isolated functional test) inspect
the same candidate file and do not depend on one another. Running them as
subprocesses one after another makes a build pay the sum of their startup and
run time even though none needs another's output. This tool runs them in worker
threads while preserving :func:`arm.gates.run_gates`'s result shape, gate order
and fail-closed rules: every gate still runs, any failure fails the batch, and an
exception from one gate becomes a failed gate instead of cancelling the others.

When a caller or test replaces ``arm.gates.run_gates`` with a double, this tool
delegates to that replacement so the host's override stays authoritative.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from arm import gates as gates_mod, sandbox

_ORIGINAL_RUN_GATES = gates_mod.run_gates


def _call_gate(name, gate, tool_path):
    """Run one lint or security gate; an exception is a failed verdict."""
    try:
        verdict = gate(tool_path)
    except Exception as exc:  # a broken gate must fail closed, not cancel the batch
        detail = f"{type(exc).__name__}: {exc}"
        return gates_mod.Gate(name, False, detail, f"{name} gate raised")
    if not isinstance(verdict, gates_mod.Gate):
        detail = f"gate returned {type(verdict).__name__}, not Gate"
        return gates_mod.Gate(name, False, detail, f"{name} gate returned an invalid verdict")
    return verdict


def _call_test(*, tool_path, entry, params, input_text, expected_text, timeout, exact, chunks):
    """Run the isolated test gate; an exception becomes a failed gate and result."""
    try:
        gate, result = gates_mod.test_gate(
            tool_path=tool_path, entry=entry, params=params, input_text=input_text,
            expected_text=expected_text, timeout=timeout, exact=exact, chunks=chunks,
        )
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        return (gates_mod.Gate("test", False, detail, "test gate raised"),
                sandbox.TestResult(False, detail, "none"))
    if not isinstance(gate, gates_mod.Gate):
        detail = f"test gate returned {type(gate).__name__}, not Gate"
        gate = gates_mod.Gate("test", False, detail, "test gate returned an invalid verdict")
    if result is None:
        result = sandbox.TestResult(
            bool(gate.passed), gate.detail or gate.output or "no test result", "none"
        )
    return gate, result


def run_gates(*, tool_path, entry, params, input_text, expected_text, timeout=20,
              tools=None, exact=True, chunks=None):
    """Run ruff, bandit and the isolated test together and report one verdict."""
    if gates_mod.run_gates is not _ORIGINAL_RUN_GATES:
        return gates_mod.run_gates(
            tool_path=tool_path, entry=entry, params=params,
            input_text=input_text, expected_text=expected_text,
            timeout=timeout, tools=tools, exact=exact, chunks=chunks,
        )
    overrides = dict(tools or {})
    required = tuple(gates_mod.REQUIRED_GATES)
    with ThreadPoolExecutor(max_workers=max(1, len(required))) as pool:
        pending = {}
        for name in required:
            if name == "ruff":
                pending[name] = pool.submit(
                    _call_gate, name, overrides.get("ruff", gates_mod.ruff_gate), tool_path
                )
            elif name == "bandit":
                pending[name] = pool.submit(
                    _call_gate, name, overrides.get("bandit", gates_mod.bandit_gate), tool_path
                )
            else:
                pending[name] = pool.submit(
                    _call_test, tool_path=tool_path, entry=entry, params=params,
                    input_text=input_text, expected_text=expected_text,
                    timeout=timeout, exact=exact, chunks=chunks,
                )
        results = []
        test_result = None
        for name in required:
            outcome = pending[name].result()
            if isinstance(outcome, tuple):
                gate, test_result = outcome
            else:
                gate = outcome
            results.append(gate)
    failed = [gate.name for gate in results if not gate.passed]
    output = "\n".join(
        f"== {gate.name} ({gate.detail}) ==\n{gate.output.strip()}"
        for gate in results if not gate.passed and gate.output.strip()
    )
    return {
        "passed": not failed,
        "failed": failed,
        "gates": [gate.to_dict() for gate in results],
        "output": output[:gates_mod.OUTPUT_LIMIT * 2],
        "test": test_result,
    }
