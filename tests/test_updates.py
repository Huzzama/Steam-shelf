"""Settings → About → Check for updates."""
import json

from shelf import updates


def test_compare_versions():
    assert updates.compare_versions("1.1.0", "1.0.0") == 1
    assert updates.compare_versions("v1.0.0", "1.0.0") == 0
    assert updates.compare_versions("1.0.0", "1.0.10") == -1
    assert updates.compare_versions("1.1.0-beta.1", "1.1.0") == -1
    assert updates.compare_versions("0.9.0", "1.0.0") == -1


def test_check_latest_with_fake_github(monkeypatch):
    monkeypatch.setattr("sys.platform", "linux")
    rel = {"tag_name": "v1.1.0", "html_url": "https://github.com/Huzzama/Steam-Shelf/releases/tag/v1.1.0",
           "assets": [{"name": "SteamShelf-1.1.0-setup.exe", "browser_download_url": "https://dl/setup.exe"},
                      {"name": "SteamShelf-1.1.0-x86_64.AppImage", "browser_download_url": "https://dl/app.AppImage"}]}
    r = updates.check_latest("1.0.0", opener=lambda url: json.dumps(rel).encode())
    assert r["available"] and r["latest"] == "1.1.0" and r["download"] == "https://dl/app.AppImage" and not r["error"]
    assert not updates.check_latest("1.1.0", opener=lambda url: json.dumps(rel).encode())["available"]
    assert not updates.check_latest("2.0.0", opener=lambda url: json.dumps(rel).encode())["available"]

    def boom(url):
        raise OSError("no network")
    r = updates.check_latest("1.0.0", opener=boom)
    assert r["error"] == "no network" and not r["available"]


def test_ssl_context_uses_certifi():
    from shelf import net
    ctx = net.ssl_context()
    assert ctx.verify_mode.name == "CERT_REQUIRED"
    assert ctx is net.ssl_context()
