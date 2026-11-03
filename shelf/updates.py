"""Settings → About → Check for updates: GitHub's latest release vs. config.VERSION."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

import config
from shelf import net

REPO = "Huzzama/Steam-Shelf"
RELEASES_URL = f"https://github.com/{REPO}/releases"


def parse_version(v: str) -> tuple:
    """'v1.2.0-beta.1' → ((1, 2, 0), 'beta.1'); a pre-release sorts below the plain version."""
    v = (v or "").strip().lstrip("vV")
    core, _, pre = v.partition("-")
    nums = tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.]", core) if x != "")
    return (nums + (0, 0, 0))[:max(3, len(nums))], pre


def compare_versions(a: str, b: str) -> int:
    """1 if a is newer than b, -1 if older, 0 if the same."""
    na, pa = parse_version(a)
    nb, pb = parse_version(b)
    width = max(len(na), len(nb))
    na, nb = na + (0,) * (width - len(na)), nb + (0,) * (width - len(nb))
    if na != nb:
        return 1 if na > nb else -1
    if pa == pb:
        return 0
    if not pa:
        return 1
    if not pb:
        return -1
    return 1 if pa > pb else -1


def _asset_for_this_os(assets: list) -> str | None:
    import sys
    want = ".appimage" if sys.platform.startswith("linux") else ".exe" if sys.platform == "win32" else None
    for a in assets or []:
        name = str(a.get("name", "")).lower()
        if want and name.endswith(want):
            return a.get("browser_download_url")
    return None


def check_latest(current: str = config.VERSION, *, timeout: float = 8.0, opener=None) -> dict:
    """
    {"latest", "available", "url", "download", "error"}; never raises.
    opener(url) -> bytes replaces the network call in tests.
    """
    url = f"https://api.github.com/repos/{REPO}/releases/latest"
    try:
        if opener is not None:
            raw = opener(url)
        else:
            req = urllib.request.Request(url, headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"SteamShelf/{current}",
            })
            with net.urlopen(req, timeout) as r:
                raw = r.read(1024 * 1024)
        data = json.loads(raw)
        latest = str(data.get("tag_name", "")).strip().lstrip("vV")
        if not latest:
            return {"latest": current, "available": False, "url": RELEASES_URL, "download": None, "error": None}
        return {
            "latest":    latest,
            "available": compare_versions(latest, current) > 0,
            "url":       data.get("html_url") or RELEASES_URL,
            "download":  _asset_for_this_os(data.get("assets") or []),
            "error":     None,
        }
    except urllib.error.HTTPError as e:
        if e.code == 404:          # nothing released yet
            return {"latest": current, "available": False, "url": RELEASES_URL, "download": None, "error": None}
        return {"latest": None, "available": False, "url": RELEASES_URL, "download": None, "error": f"HTTP {e.code}"}
    except Exception as e:                      # noqa: BLE001 — offline, DNS, TLS…
        return {"latest": None, "available": False, "url": RELEASES_URL, "download": None, "error": str(e)}
