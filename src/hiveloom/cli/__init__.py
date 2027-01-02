"""The ``hiveloom`` CLI — designed to be driven by an agent.

Design contract (build spec section 6):

* Every command supports ``--json`` with a stable output shape.
* Every mutating command validates the full spec after applying and rolls back
  on error, so a harness dir is never left invalid.
* Exit codes: 0 ok, 1 verify failed, 2 guardrail halt, 3 spec/validation error,
  4 runtime error.

The same machine-readable and exit-code contracts apply across exploration,
construction, execution, evolution, packaging, and serving commands.

Each module holds one group of commands and registers them on import;
``_app`` holds the Typer apps and what every command shares.
"""

from hiveloom.cli._app import app

# Import order is the order commands appear in `hiveloom --help`.
# isort: off
from hiveloom.cli import (  # noqa: F401
    explore,
    build,
    run,
    ask,
    traces,
    evidence,
    evals,
    create,
    evolve,
    memory,
    ship,
    research,
    autopilot,
)
# isort: on

__all__ = ["app"]
