import json

from ui import palette_presets as pp


def test_every_preset_reads_well():
    for pid, name, acc, bg in pp.PRESETS:
        t = pp.derive(acc, bg)
        assert pp.contrast(t["text"], t["bg"]) >= 7, name
        assert pp.contrast(t["text_dim"], t["bg"]) >= 3, name
        assert pp.contrast(t["accent"], t["bg"]) >= 3, name
        assert pp.contrast(t["on_accent"], t["accent"]) >= 3, name
        assert all(pp.valid_hex(v) for v in t.values()), name


def test_saved_choice_is_shared_and_applied(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    C = {"bg": "#000000", "accent": "#60a5fa", "only_here": "#123456"}
    assert pp.apply_saved(C) is False and C["accent"] == "#60a5fa"          # classic: untouched
    pp.save("rose", "#F43F5E", "#1a0f12")
    assert json.loads(pp.config_file().read_text())["accent"] == "#f43f5e"
    assert pp.apply_saved(C) is True
    assert C["bg"] == "#1a0f12" and C["only_here"] == "#123456"
    pp.config_file().write_text("{broken")
    assert pp.load() == {"preset": pp.CLASSIC}
