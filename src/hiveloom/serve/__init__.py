"""Harnesses as a backend API.

- ``simple.py``: :class:`HarnessServer`, the HTTP server behind ``hiveloom serve``.
- ``engine.py``: capacity, queueing and sessions; how a request becomes a run.
- ``stores.py``: what the server keeps (sessions, files, data) in one folder.
- ``openapi.py`` and ``webhooks.py``: the typed contract and signed callbacks.
- ``router.py``: the project's own address, which picks a harness.
- ``ask.py``: the same request from this process, without a server.
"""

from hiveloom.serve.ask import ask
from hiveloom.serve.engine import RunRecord
from hiveloom.serve.simple import HarnessServer, serve_forever

__all__ = ["HarnessServer", "RunRecord", "ask", "serve_forever"]
