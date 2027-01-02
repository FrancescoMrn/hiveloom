# The hiveloom workbench

A local web app to build, run, debug and improve
[hiveloom](https://github.com/FrancescoMrn/hiveloom) harnesses.

```sh
uv add hiveloom          # the framework your harnesses run on
npx hiveloom-workbench   # opens on http://127.0.0.1:8770
```

Take the
[tour](https://github.com/FrancescoMrn/hiveloom/blob/main/docs/workbench.md) for
what it does. The rest of this page is for people working on it.

## How it is built

One npm package carries three parts:

- `web/`: the compiled interface;
- `server.py` and `copilot/`: the Python API and the copilot's harness;
- `bin/cli.mjs`: the launcher. It finds the Python that has hiveloom, starts the
  API on a private local port, and serves the interface in front of it.

The API is Python because it uses hiveloom's own modules to validate, run and
trust harnesses. The `hiveloom` wheel never contains the workbench, so a deployment
does not carry a web interface.

Rules to keep:

- A run of a target harness is always that harness's own journaled run. The copilot
  never mixes its reasoning into it.
- The copilot may draft a change. Applying it is a separate action by the user, and
  code changes stay unapproved unless selected.
- Names of builtins come from the live catalog, never from a copy in the UI.
- `server.py` imports hiveloom through the module paths of 1.3 and 1.4, because the
  launcher accepts hiveloom 2.0.0 and later.

## Run it from a checkout

Needs Node 22 or later:

```sh
devtools/ui/dev.sh               # ui on 5173, api on 8770, both reload
devtools/ui/dev.sh --showcase    # with seeded runs, forks, an eval and a research program
```

- The first launch installs the npm dependencies.
- `--host 0.0.0.0` opens it to other machines. `HIVELOOM_UI_PORT` and
  `HIVELOOM_UI_API_PORT` move the ports.
- A checkout keeps its state in `devtools/ui/.hiveloom/`, never in `~/.hiveloom`.
- `--showcase` runs the three demos on a real model through OpenRouter, so it needs
  `OPENROUTER_API_KEY` and costs a few cents. `--reset` seeds again.

## Test it

```sh
uv run pytest -q tests/workbench/test_devtools_ui.py
uv run ruff check devtools/ui/server.py devtools/ui/copilot/tools/workbench.py
npm run typecheck --prefix devtools/ui
npm test --prefix devtools/ui
uv run hiveloom validate devtools/ui/copilot --json
```

## Build the package

```sh
scripts/build_workbench.sh            # typecheck, test, bundle, pack
scripts/build_workbench.sh --check    # also install the tarball and launch it
```

Use the script rather than `npm pack`. It compiles first, so the package never ships
an old interface, and it checks that no source or `vite.config.ts` got in:
`server.py` treats that file as the sign of a checkout and would write its database
into `node_modules`.
