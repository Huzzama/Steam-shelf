import math
import struct

import pytest
from PIL import Image, ImageDraw

from shelf import discart as d


def test_geometry_round_trip():
    geo = d.CdGeometry.for_capacity(359_849)
    for f in (0, 10_000, 5_000_000, 30_000_000):
        r, a = geo.radius(f), geo.angle(f)
        assert abs(geo.frame_at(r, a % (2 * math.pi)) - f) < 2          # same spot, same frame


def test_capacity_fills_the_disc():
    geo = d.CdGeometry.for_capacity(359_849)
    assert geo.radius(359_849 * d.FRAMES_PER_SECTOR) == pytest.approx(58.0, abs=1e-6)
    assert 1.15 < geo.velocity_ms < 1.25


def test_plan_leaves_room_for_the_lead_out():
    lay = d.plan(2_400_000, 359_849)
    assert lay.data_sectors == 1172 and lay.audio_start == 1172 + d.PREGAP_SECTORS
    assert lay.audio_start + lay.audio_sectors + d.LEADOUT_MARGIN == 359_849
    with pytest.raises(ValueError):
        d.plan(2_400_000, 2_000)


def _small():
    lay = d.Layout(data_sectors=10, audio_start=160, audio_sectors=300)
    return d.CdGeometry(), lay


def test_tones_follow_the_picture():
    geo, lay = _small()
    white = d.prepare(Image.new("L", (100, 100), 255), px=200)
    black = d.prepare(Image.new("L", (100, 100), 0), px=200)
    assert set(d.tones(white, geo, lay)) == {1}
    assert set(d.tones(black, geo, lay)) == {0}


def test_half_disc_draws_half():
    geo, lay = d.CdGeometry.for_capacity(359_849), d.plan(2_400_000, 359_849)
    lay = d.Layout(lay.data_sectors, lay.audio_start, 2_000)              # a few seconds is enough
    im = Image.new("L", (400, 400), 255)
    ImageDraw.Draw(im).rectangle([0, 0, 199, 399], fill=0)                # left half dark
    t = d.tones(d.prepare(im, px=400, dither=False), geo, lay)
    share = sum(t) / len(t)
    assert 0.4 < share < 0.6


def test_wav_header_and_bytes(tmp_path):
    out = tmp_path / "a.wav"
    n = d.write_wav(out, bytes([0, 1, 1, 0]), dark=0x11, light=0xEE)
    raw = out.read_bytes()
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WAVE" and n == 4 * 24
    assert struct.unpack("<HHI", raw[20:28]) == (1, 2, 44100)
    body = raw[44:]
    assert body == b"\x11" * 24 + b"\xee" * 48 + b"\x11" * 24


def test_wav_precompensation_gives_one_tone_per_frame_on_disc(tmp_path):
    """With per-byte delays, byte j of disc frame n comes from input frame n - delay[j].
    Placing bytes early must give every disc frame a single tone."""
    delays = [(j * 4) % 109 for j in range(24)]
    t = bytes([0] * 300 + [1] * 300 + [0] * 300)
    out = tmp_path / "p.wav"
    d.write_wav(out, t, dark=0x00, light=0xFF, delays=delays, chunk_frames=97)
    body = out.read_bytes()[44:]
    frames = [body[i * 24:(i + 1) * 24] for i in range(len(t))]
    for n in range(max(delays), len(t)):
        disc = bytes(frames[n - delays[j]][j] for j in range(24))
        assert len(set(disc)) == 1 and disc[0] == (0xFF if t[n] else 0x00)


def test_toc(tmp_path):
    toc = tmp_path / "disc.toc"
    d.write_toc(toc, tmp_path / "data.iso", tmp_path / "art.wav")
    s = toc.read_text()
    assert s.index("TRACK MODE1") < s.index("TRACK AUDIO") and 'DATAFILE "data.iso"' in s
    assert "PREGAP 00:02:00" in s and 'FILE "art.wav" 0' in s


def test_capacity_parsing():
    assert d.parse_capacity("ATIP start of lead in:  -11634 (97:26/66)\nATIP start of lead out: 359846 (79:59/71)") == 359846
    assert d.parse_capacity("Total Capacity      : 79:59:74 (359849 blocks, 705/807 MB)") == 359849
    assert d.parse_capacity("Remaining Capacity  : 79:59:74") == (79 * 60 + 59) * 75 + 74
    assert d.parse_capacity("nothing here") is None


def test_burn_command(tmp_path):
    cmd = d.burn_command(tmp_path / "disc.toc", "/dev/sr0", speed=8)
    assert cmd[:2] == ["cdrdao", "write"] and "--eject" in cmd and cmd[-1] == "disc.toc"
    assert cmd[cmd.index("--speed") + 1] == "8"


def test_build_and_preview(tmp_path):
    iso = tmp_path / "game.iso"
    iso.write_bytes(b"\0" * 2048 * 20)
    lay_cap = 160 + 20 + 3_000 + d.LEADOUT_MARGIN
    res = d.build(iso, d.prepare(Image.new("L", (50, 50), 0), px=200), tmp_path / "out", lay_cap)
    assert res.wav.stat().st_size == 44 + res.layout.audio_frames * 24
    assert res.preview.is_file() and res.toc.is_file() and res.iso.read_bytes() == iso.read_bytes()


def test_tone_test_bands(tmp_path):
    geo, lay = _small()
    bands = d.tone_test_wav(tmp_path / "t.wav", geo, lay, candidates=(0x00, 0xFF))
    assert [b for *_, b in bands] == [0x00, 0xFF] and bands[0][1] == bands[1][0]
    body = (tmp_path / "t.wav").read_bytes()[44:]
    assert body[0] == 0 and body[-1] == 0xFF and len(body) == lay.audio_frames * 24


def test_calibration_art_is_square_1bit():
    im = d.calibration_art(px=400)
    assert im.mode == "1" and im.size == (400, 400)
