import pytest
from PIL import Image, ImageDraw

from shelf import discart, discart_dvd as dvd


def test_presets_follow_the_feedback():
    """Table 3: every odd preset is the even one before it shifted once."""
    odd = dvd.PRESETS[1::2]
    for x, y in zip(odd, odd[1:]):
        assert dvd._step(x) == y


def test_scramble_sequence_starts_with_the_preset():
    s = dvd.scramble_bytes(0x0001)
    assert len(s) == 2048 and s[0] == 0x01
    assert dvd.scramble_bytes(0x5500)[0] == 0x00
    assert len({dvd.scramble_bytes(p)[:64] for p in dvd.PRESETS}) == 16


def test_preset_changes_every_16_sectors():
    assert dvd.preset_for(0) == 0 and dvd.preset_for(15) == 0
    assert dvd.preset_for(16) == 1 and dvd.preset_for(255) == 15 and dvd.preset_for(256) == 0


def test_byte_to_sync_frame_map():
    sf = dvd.SF_OF_BYTE
    assert sf[0] == 0                       # byte 0 = data frame byte 12, row 0 col 12
    assert sf[91 - 12] == 1                 # col 91: second half of row 0
    assert sf[172 - 12] == 2                # row 1 starts
    assert sf[2047] == 23                   # last byte: row 11, col 167
    assert sorted(set(sf)) == list(range(24))


def test_sector_carries_the_tones_after_scrambling():
    tones = [0xA5 if j % 3 else 0x92 for j in range(26)]
    for lsn in (0, 17, 1234):
        raw = dvd.sector_bytes(lsn, tones)
        disc = dvd.unscramble_check(lsn, raw)
        assert all(disc[k] == tones[dvd.SF_OF_BYTE[k]] for k in range(2048))
        assert raw != disc                  # it really was scrambled


def test_plan_is_ecc_aligned():
    lay = dvd.plan(2_400_256, dvd.DVD_R_SECTORS)
    assert lay.data_sectors % 16 == 0 and lay.art_sectors % 16 == 0
    assert lay.total <= dvd.DVD_R_SECTORS - dvd.LEADOUT_MARGIN
    with pytest.raises(ValueError):
        dvd.plan(2_400_256, 5_000)


def test_geometry_fills_the_disc():
    geo = dvd.DvdGeometry.for_capacity(dvd.DVD_R_SECTORS)
    assert 130 < geo.bit_nm < 136
    assert geo.radius(dvd.DVD_R_SECTORS * dvd.SYNC_FRAMES) == pytest.approx(58.0, abs=1e-6)
    f = 1_000_000
    assert abs(geo.frame_at(geo.radius(f), geo.angle(f) % 6.283185307179586) - f) < 2


def test_image_and_preview(tmp_path):
    iso = tmp_path / "g.iso"
    iso.write_bytes(b"\x07" * 2048 * 20)
    cap = 32 + 20_000 + dvd.LEADOUT_MARGIN
    im = Image.new("L", (300, 300), 255)
    ImageDraw.Draw(im).rectangle([0, 0, 149, 299], fill=0)
    res = dvd.build(iso, discart.prepare(im, px=300, dither=False), tmp_path / "out", cap)
    data = res.image.read_bytes()
    assert len(data) == res.layout.total * 2048 and data[:2048 * 20] == iso.read_bytes()
    assert data[2048 * 20:2048 * 32] == b"\0" * 2048 * 12          # padding to the ECC block
    lsn = res.layout.art_start
    disc = dvd.unscramble_check(lsn, data[lsn * 2048:(lsn + 1) * 2048])
    assert set(disc) <= {dvd.DEFAULT_DARK, dvd.DEFAULT_LIGHT}
    assert res.preview.is_file()


def test_tone_test_bands(tmp_path):
    iso = tmp_path / "g.iso"
    iso.write_bytes(b"\0" * 2048 * 16)
    lay = dvd.plan(iso.stat().st_size, 16 + 32_000 + dvd.LEADOUT_MARGIN)
    geo = dvd.DvdGeometry()
    bands = dvd.tone_test_image(tmp_path / "t.iso", iso, geo, lay, candidates=(0x11, 0xEE))
    assert [b for *_, b in bands] == [0x11, 0xEE]
    data = (tmp_path / "t.iso").read_bytes()
    last = lay.total - 1
    assert set(dvd.unscramble_check(last, data[last * 2048:(last + 1) * 2048])) == {0xEE}


def test_media_parsing():
    xo = ("Drive current: -outdev '/dev/sr0'\nMedia current: DVD-R sequential recording\n"
          "Media product: CMC MAG. AM3 , CMC Magnetics Corporation\n"
          "Media status : is blank\nMedia space  : 2298496s\n")
    m = dvd.parse_media(xo)
    assert m.is_dvd and m.blank and m.sectors == 2298496 and not m.is_cd
    assert m.product.startswith("CMC MAG. AM3")
    cdm = dvd.parse_media("Media current: CD-R\nMedia status : is blank\nMedia space  : 359847s\n")
    assert cdm.is_cd and cdm.sectors == 359847
    assert dvd.parse_media("Free Blocks:       2295104*2KB\n").sectors == 2295104


def test_burn_command(tmp_path):
    cmd = dvd.burn_command(tmp_path / "disc.iso", "/dev/sr0", speed=4)
    assert cmd[0] == "xorrecord" and "-dao" in cmd and "speed=4" in cmd and cmd[-1].endswith("disc.iso")
    assert "-dao" not in dvd.burn_command(tmp_path / "disc.iso", kind="DVD+R")


def test_max_radius_stops_early():
    geo = dvd.DvdGeometry.for_capacity(dvd.DVD_R_SECTORS)
    full = dvd.plan(2_400_256, dvd.DVD_R_SECTORS, geo)
    short = dvd.plan(2_400_256, dvd.DVD_R_SECTORS, geo, max_mm=54.0)
    assert short.art_sectors < full.art_sectors and short.art_sectors % 16 == 0
    end = (short.art_start + short.art_sectors) * dvd.SYNC_FRAMES
    assert 53.9 < geo.radius(end) <= 54.0
