"""
HTTPS for every outbound call (PimpMySteam, SteamGridDB, Steam's CDN).

A frozen build carries its own OpenSSL, which looks for the CA bundle where the
*build* machine kept it (an AppImage built on Ubuntu looks in /usr/lib/ssl —
Arch, Fedora, Steam Deck have no such folder): every https call then fails with
"certificate verify failed" and the app reports itself offline. certifi ships
the bundle inside the app, so verification works everywhere.
"""
from __future__ import annotations

import ssl
import urllib.request

_ctx: ssl.SSLContext | None = None


def ssl_context() -> ssl.SSLContext:
    global _ctx
    if _ctx is None:
        try:
            import certifi
            _ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:                      # noqa: BLE001 — no certifi: the system store
            _ctx = ssl.create_default_context()
    return _ctx


def urlopen(req, timeout: float):
    """urllib.request.urlopen with the bundle above."""
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())   # noqa: S310
