# Security policy

## Supported versions

Security fixes are applied to the latest 2.x release.

## Reporting a vulnerability

Please do not open a public issue for a suspected vulnerability. Report it
privately to the maintainers through the repository's security advisory or the
private contact listed by the project owner. Include a clear reproduction,
affected version, and impact assessment.

## Harness trust model

A harness can contain executable Python hooks and extensions. hiveloom trust
gates foreign harness directories before their code loads; review a harness and
use `hiveloom trust <dir>` deliberately. Keep API keys in `.env` or your
deployment secret store, never in a harness spec or source file.

## HTTP server (`hiveloom serve`)

`hiveloom serve` speaks plain HTTP and is meant to be called by your own
backend, not by a browser or directly from the internet. Set `HIVELOOM_API_KEY`
to require a key, and put a TLS-terminating proxy or gateway in front of it when
it must be reachable from another machine. Run inputs are always literal text,
never file paths. The key opens every harness of the server; without one, only
requests that come from a web page are refused.

Sessions, uploaded files, data collections and journals are stored unencrypted
under each harness's `.hiveloom/` (or `--state-dir`), readable by their owner
only. `DELETE /v1/harnesses/{slug}/sessions/{id}` erases a conversation together
with the journals, Hive rows and harvested cases it produced.
