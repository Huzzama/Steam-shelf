import io
import math

import pytest

from shelf import discart_dvd as dvd
from shelf import discart_job as job


def test_turns_and_with_ab_round_trip():
    g = dvd.DvdGeometry.for_capacity(dvd.DVD_R_SECTORS)
    a, b = job.ab_of(g)
    g2 = job.with_ab(g, a, b)
    for s in (0, 1e6, 5e7):
        assert job.turns(g2, s) == pytest.approx(job.turns(g, s), rel=1e-12)
        assert job.turns(g, s) == pytest.approx((g.radius(s) - g.r0_mm) / (g.pitch_um / 1000), rel=1e-9)


def test_solve_two_rates_recovers_the_true_spiral():
    true = dvd.DvdGeometry(r0_mm=24.13, pitch_um=0.752, bit_nm=132.4)
    guess = dvd.DvdGeometry.for_capacity(dvd.DVD_R_SECTORS)
    s1, s2 = 8e6, 45e6
    k1 = job.rate(true, s1) / job.rate(guess, s1)
    k2 = job.rate(true, s2) / job.rate(guess, s2)
    got = job.solve_two_rates(guess, s1, k1, s2, k2)
    for s in (0, 1e7, 3e7, 5.9e7):
        assert abs(job.turns(got, s) - job.turns(true, s)) < 1e-6


def _plan():
    return job.make_plan("dvd", 2_400_256, dvd.DVD_R_SECTORS, max_mm=54.0)


def test_sweep_layout():
    plan = _plan()
    for stage in (job.STAGE_SWEEP_A, job.STAGE_SWEEP_B, job.STAGE_SWEEP_C):
        sw = job.plan_sweep(plan, stage)
        for z in (0, 1):
            bands = sw.zone(z)
            assert len(bands) % 2 == 1 and len(bands) >= 3
            assert bands[len(bands) // 2].k == pytest.approx(1.0)
            assert all(x.u_from < x.u_to <= y.u_from + 1 for x, y in zip(bands, bands[1:]))
        assert plan.first_unit <= sw.bands[0].u_from and sw.bands[-1].u_to <= plan.first_unit + plan.units
    a = job.plan_sweep(plan, job.STAGE_SWEEP_A)
    assert 0.0008 < a.step < 0.0016 and len(a.zone(0)) > 30


def test_sweep_ring_with_matching_k_is_four_slices():
    """On a disc that runs exactly like the plan, the k=1 ring repeats 4 slices per turn."""
    plan = job.make_plan("dvd", 2_400_256, 40_000)
    sw = job.plan_sweep(plan, job.STAGE_SWEEP_A)
    t = job.sweep_tones(plan, sw)
    mid = sw.zone(0)[len(sw.zone(0)) // 2]
    u = int(mid.u_mid)
    per_turn = 1 / job.rate(plan.geo, u)
    seg = t[u - plan.first_unit:u - plan.first_unit + int(per_turn)]
    changes = sum(1 for x, y in zip(seg, seg[1:]) if x != y)
    assert 3 <= changes <= 5


def test_solve_sweep_with_center_rings_changes_nothing():
    plan = _plan()
    sw = job.plan_sweep(plan, job.STAGE_SWEEP_B)
    ci = len(sw.zone(0)) // 2 + 1
    co = len(sw.zone(1)) // 2 + 1
    got = job.solve_sweep(plan, sw, ci, co)
    for s in (plan.first_unit, plan.first_unit + plan.units):
        assert abs(job.turns(got, s) - job.turns(plan.geo, s)) < 0.5


def test_spoke_points_straight_when_geometry_is_right():
    g = dvd.DvdGeometry.for_capacity(dvd.DVD_R_SECTORS)
    pts = job.spoke_points(g, g, 1.0, 1_000_000, 40_000_000)
    assert len(pts) > 100
    assert all(abs(((a - 1.0 + math.pi) % (2 * math.pi)) - math.pi) < 1e-6 for _, a in pts)
    bent = job.spoke_points(g, job.adjust(g, 1e-5, 0), 1.0, 1_000_000, 40_000_000)
    assert max(abs(((a - 1.0 + math.pi) % (2 * math.pi)) - math.pi) for _, a in bent) > 0.1


def test_write_values_dvd_and_cd(tmp_path):
    iso = tmp_path / "g.iso"
    iso.write_bytes(b"\0" * 2048 * 20)
    p = job.make_plan("dvd", iso.stat().st_size, 32 + 12_000 + dvd.LEADOUT_MARGIN)
    vals, bands = job.tone_test_values(p, (0x11, 0xEE))
    img = job.write_values(p, tmp_path / "d", iso, vals)
    data = img.read_bytes()
    last = p.raw.total - 1
    assert set(dvd.unscramble_check(last, data[last * 2048:(last + 1) * 2048])) == {0xEE}
    assert bands[0][2] == 0x11
    pc = job.make_plan("cd", iso.stat().st_size, 160 + 20 + 2000 + 300)
    toc = job.write_values(pc, tmp_path / "c", iso, job.to_values(bytes([0, 1]) * (pc.units // 2), 0x0D, 0xAA))
    assert toc.name == "disc.toc" and (tmp_path / "c" / "art.wav").stat().st_size == 44 + pc.units * 24


def test_cd_plan_max_mm():
    full = job.make_plan("cd", 2_400_000, 359_849)
    short = job.make_plan("cd", 2_400_000, 359_849, max_mm=50.0)
    assert short.groups < full.groups and short.r_last == pytest.approx(50.0, abs=0.01)


def test_profiles_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "PROFILES", tmp_path / "profiles.json")
    d = job.Drive("/dev/sr0", "dvd", "DVD-R sequential recording", True, 2298496, "CMC MAG. AM3 , CMC Magnetics")
    assert d.key == "dvd:cmc_mag._am3"
    p = job.load_profile(d)
    assert (p.dark, p.light, p.stage) == (dvd.DEFAULT_DARK, dvd.DEFAULT_LIGHT, job.STAGE_NONE)
    p.dark, p.light, p.stage, p.max_mm = 126, 108, job.STAGE_TONES, 54.0
    p.geometry = job.default_geo("dvd", 2298496).to_dict()
    job.save_profile(p, "tones")
    q = job.load_profile(d)
    assert (q.dark, q.light, q.stage, q.max_mm) == (126, 108, job.STAGE_TONES, 54.0) and q.history
    assert q.geo(2298496) == job.default_geo("dvd", 2298496)


def test_burn_progress_and_problem():
    assert job.burn_progress("xorriso : UPDATE : 3976 of 4486 MB written (fifo 99%)") == pytest.approx(3976 / 4486)
    assert job.burn_progress("nothing") is None
    log = "x\nlibburn : FATAL : SCSI error on write(2036080,16): [3 0C 00] Medium error. Write error.\n"
    assert "[3 0C 00]" in job.burn_problem(log)


def test_prepare_levels_and_four_tone_values():
    from PIL import Image
    from shelf import discart
    grad = Image.linear_gradient("L").rotate(90).resize((400, 400))
    lv = discart.prepare_levels(grad, 4, px=400)
    assert lv.mode == "L" and set(lv.tobytes()) == {0, 1, 2, 3}
    vals = job.to_values(bytes([0, 1, 2, 3, 3]), [0x7E, 0x55, 0x92, 0x6C])
    assert vals == bytes([0x7E, 0x55, 0x92, 0x6C, 0x6C])
    assert job.to_values(bytes([0, 1]), 0x11, 0xEE) == bytes([0x11, 0xEE])


def test_trace_reads_levels():
    from PIL import Image
    from shelf import discart
    plan = job.make_plan("dvd", 2_400_256, 30_000)
    for v in (0, 2, 3):
        t = job.picture_tones(Image.new("L", (300, 300), v), plan)
        assert set(t) == {v}
    t1 = job.picture_tones(Image.new("1", (300, 300), 1), plan)
    assert set(t1) == {1}


def test_adopt_disc_from_another_pc(tmp_path, monkeypatch):
    import config
    from shelf import collection
    from shelf.disc import DiscTag
    monkeypatch.setattr(config, "SHELF_FILE", tmp_path / "shelf.json")
    tag = DiscTag(store="steam", game_id="1262350", title="SIGNALIS")
    assert collection.adopt(tag) is True
    assert collection.find(tag.disc_id).burned
    assert collection.adopt(tag) is False


def test_picture_session_on_an_open_disc(tmp_path):
    from shelf.disc import DiscTag, read_tag_from_image
    tag = DiscTag(store="steam", game_id="1262350", title="SIGNALIS")
    start = 1504                                       # where the game's session left the disc open
    vol = job.session_volume(tag, b"\xff\xd8\xff" + b"j" * 1000, None, start)
    cap = start + 64 + 12_000 + dvd.LEADOUT_MARGIN
    plan = job.make_plan("dvd", len(vol), cap, None, None, start_lsn=start)
    assert plan.data_sectors >= start + len(vol) // 2048 and plan.data_sectors % 16 == 0
    vals = job.to_values(bytes([1]) * plan.units, 0x7E, 0x6C)
    out = job.write_values(plan, tmp_path, vol, vals, start_lsn=start)
    data = out.read_bytes()
    assert out.name == "session.bin" and len(data) == (plan.raw.total - start) * 2048
    assert data[:len(vol)] == vol                         # the disc's files come first
    lsn = plan.raw.art_start
    sec = data[(lsn - start) * 2048:(lsn - start + 1) * 2048]
    assert set(dvd.unscramble_check(lsn, sec)) == {0x6C}    # scrambled for its real place on the disc
    disc = bytearray(start * 2048) + data                    # what a multisession reader sees
    disc[16 * 2048:19 * 2048] = data[16 * 2048:19 * 2048]
    assert read_tag_from_image(io.BytesIO(bytes(disc)))[0].disc_id == tag.disc_id
    cmd = job.burn_command("dvd", out, job.Drive("/dev/sr0", "dvd", "DVD-R", False, cap, ""), 4, append=True)
    assert "-dao" not in cmd and "-multi" not in cmd and cmd[-1].endswith("session.bin")
    with pytest.raises(ValueError):
        job.make_plan("cd", len(vol), 359849, None, None, start_lsn=start)


def test_msinfo_parsing(monkeypatch):
    class R:
        stdout = "xorriso : NOTE : ...\n0,13456\n"
        stderr = ""
    monkeypatch.setattr(job.subprocess, "run", lambda *a, **k: R())
    assert job._next_writable("/dev/sr0") == 13456
