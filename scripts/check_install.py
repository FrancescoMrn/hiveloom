"""Check a freshly installed wheel with the requested runtime extras."""

import json
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import hiveloom

extras = set(sys.argv[1].split(","))
server = bool(extras & {"server", "dev"})
web = server or "ui" in extras
cli = web or "cli" in extras

for name in hiveloom.__all__:
    getattr(hiveloom, name)
assert not {"typer", "mcp", "starlette", "uvicorn", "jwt"} & sys.modules.keys()
for module, expected in {
    "typer": cli,
    "rich": cli,
    "mcp": server,
    "jwt": server,
    "cryptography": server,
    "starlette": web,
    "uvicorn": web,
}.items():
    assert (find_spec(module) is not None) == expected, module


def command(*args, missing=None):
    result = subprocess.run(
        [Path(sys.executable).with_name("hiveloom"), *args],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == (4 if missing else 0), result
    if missing:
        assert "Traceback" not in result.stderr
        message = json.loads(result.stdout)["error"] if "--json" in args else result.stderr
        assert f"hiveloom[{missing}]" in message, result


command("--version", missing=None if cli else "cli")
if not cli:
    command("schema", "--json", missing="cli")
if cli:
    command("keys", "list", "--harness", ".", "--json", missing=None if server else "server")
    if web:
        from typer.testing import CliRunner

        from hiveloom.cli import app

        with patch("shutil.which", return_value=None):
            result = CliRunner().invoke(app, ["ui"])
            assert "npx" in result.output, result
    else:
        command("ui", missing="ui")
        command("mcp", "serve", ".", missing="server")
if server:
    from hiveloom.serve import app, mcp  # noqa: F401
else:
    from hiveloom.tools.registry import ToolError, build_registry

    demo = Path(__file__).resolve().parents[1] / "harnesses/ticket-triage"
    try:
        build_registry(hiveloom.load_spec(demo), demo)
    except ToolError as error:
        assert "hiveloom[server]" in str(error)
    else:
        raise AssertionError("MCP should require the server extra")
