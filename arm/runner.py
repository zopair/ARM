"""The harness entry points and their stable import surface.

The implementation is split by responsibility: task and log I/O in
:mod:`arm.task_inputs`, route helpers and handlers in
:mod:`arm.runner_routes`, the run state machine in :mod:`arm.run_state`,
default collaborators in :mod:`arm.runner_environment`, and orchestration in
:mod:`arm.runner_entry`. This module keeps the original `arm.runner` import
path and names working as a facade.
"""

from __future__ import annotations

from arm.runner_entry import (DEFAULT_ROOT, TaskFailed, log_lines, read_log, routes_by_task,
                              run_all, run_task)
from arm.run_state import _Run
from arm.runner_routes import (BELOW, COMPLETE, MAX_ROUTE_CHANGES, ROUTE_ORDER, ROUTE_PLANS,
                               SPLIT_PIECES, RouteHandlers, _gate_record, _model_of, _pieces,
                               _read, _sample, _write_candidate, gates_mod, sandbox)

__all__ = [
    "BELOW",
    "COMPLETE",
    "DEFAULT_ROOT",
    "MAX_ROUTE_CHANGES",
    "ROUTE_ORDER",
    "ROUTE_PLANS",
    "RouteHandlers",
    "SPLIT_PIECES",
    "TaskFailed",
    "_Run",
    "_gate_record",
    "_model_of",
    "_pieces",
    "_read",
    "_sample",
    "_write_candidate",
    "gates_mod",
    "log_lines",
    "read_log",
    "routes_by_task",
    "run_all",
    "run_task",
    "sandbox",
]
