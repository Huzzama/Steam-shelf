import math

import pytest

from shelf import discart_dvd as dvd
from shelf import discart_job as job
from shelf import discart_presets as presets


def test_table_matches_closed_form_for_constant_pitch():
    t = presets.TableGeometry("dvd", 24.0, 58.0, 2_295_104 * 26, 133.3e-6 * 38688 / 26)
    p_mm = (math.pi * (58 ** 2 - 24 ** 2)) / (2_295_104 * 38688 * 133.3e-6)
    c = dvd.DvdGeometry(r0_mm=24.0, pitch_um=p_mm * 1000, bit_nm=133.3)
    for u in (0, 1e6, 2e7, 5.9e7):
        assert t.radius(u) == pytest.approx(c.radius(u), abs=1e-6)
        assert abs(t.turns(u) - c.turns(u)) < 0.01
    assert t.radius(2_295_104 * 26) == pytest.approx(58.0, abs=1e-6)
    assert t.pitch_um == pytest.approx(p_mm * 1000, rel=1e-6)


def test_ritek_preset_pitch_and_inverses():
    p = presets.by_id("ritek-dvd-r-e")
    g = p.geometry()
    assert 0.744 < g.pitch_um < 0.747
    for u in (5e6, 3e7):
        assert g.unit_at_radius(g.radius(u)) == pytest.approx(u, rel=1e-7)
        assert g.unit_at_turns(g.turns(u)) == pytest.approx(u, rel=1e-7)
        r, a = g.radius(u), g.angle(u) % (2 * math.pi)
        assert abs(g.frame_at(r, a) - u) < 5


def test_round_trip_through_profile_dict():
    g = presets.by_id("verbatim-dvd-r-azo").geometry()
    g2 = job.geo_from_dict("dvd", g.to_dict(), 2297888)
    assert g2.turns(1e7) == pytest.approx(g.turns(1e7))
    adj = job.adjust(g, 2e-5, -1e-4)
    a2 = job.geo_from_dict("dvd", adj.to_dict(), 2297888)
    assert a2.turns(3e7) == pytest.approx(adj.turns(3e7)) and a2.turns(3e7) != pytest.approx(g.turns(3e7))
    assert adj.unit_at_turns(adj.turns(3e7)) == pytest.approx(3e7, rel=1e-6)


def test_suggest_picks_ritek_dvd_r():
    s = presets.suggest("dvd", "DVD-R sequential recording", "RITEKF1 , Ritek Corp", 2298496)
    assert s.id == "ritek-dvd-r-e"
    s = presets.suggest("dvd", "DVD+R", "RITEK R04 , Ritek Corp", 2295104)
    assert s.id == "ritek-dvd+r-e"
    assert presets.suggest("dvd", "DVD-R", "UNKNOWN", 1234).id == "dvd-standard"
    assert presets.suggest("cd", "CD-R", "", 359849).media == "cd"


def test_pictures_and_sweeps_with_a_preset():
    from PIL import Image
    g = presets.by_id("ritek-dvd-r-e").geometry()
    plan = job.make_plan("dvd", 2_400_256, 2298496, g, 54.0)
    assert plan.r_last == pytest.approx(54.0, abs=0.01)
    small = job.make_plan("dvd", 2_400_256, 40_000, g)
    assert set(job.picture_tones(Image.new("L", (300, 300), 1), small)) == {1}
    sw = job.plan_sweep(plan, job.STAGE_SWEEP_C)
    new = job.solve_sweep(plan, sw, len(sw.zone(0)) // 2 + 1, len(sw.zone(1)) // 2 + 1)
    for u in (plan.first_unit + 1e6, plan.first_unit + plan.units * 0.9):
        assert abs(new.turns(u) - g.turns(u)) < 2.0
    pts = job.spoke_points(g, g, 0.5, plan.first_unit, plan.first_unit + plan.units)
    assert pts and all(abs(((a - 0.5 + math.pi) % (2 * math.pi)) - math.pi) < 1e-5 for _, a in pts)
