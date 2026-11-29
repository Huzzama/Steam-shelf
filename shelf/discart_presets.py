"""
Measured disc presets and the spiral model that goes with them.

The numbers below were measured and shared by the Disc Image Studio community
(https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio, built-in-disc-presets.json; the
contributor is named where they gave one). They are physical measurements of real discs,
used here with credit. The model is the one their documentation describes (DISC_PRESETS.md,
DVD_ENGINE.md); the code is ours:

* The track length is fixed by the disc: sectors × 38 688 channel bits × 133.3 nm (DVD), or
  sectors × 98 frames × 1200/7350 mm (CD at 1200 mm/s).
* The drawn spiral runs from the inner radius (sector 0 of the data/program area) to the
  outer radius. Its pitch is p(x) = p0·(1 + c1·x + c2·x² + c3·x³), x = (r − r_in)/(r_out − r_in);
  p0 follows from the length. All zero coefficients: a constant pitch.

TableGeometry turns that into what discart needs (radius and turns for a unit), and
AdjustedGeometry adds the fine correction measured from a photo of the spokes disc.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import asdict, dataclass, field
from typing import Optional

DVD_SECTOR_BITS = 38688
DVD_SYNC_FRAMES = 26
CD_FRAMES = 98

# (id, media, label, total sectors, r_in, r_out, c1, c2, c3, match words, credit)
_RAW = [
    ("dvd-standard", "dvd", "DVD (textbook values)", 2295104, 24.0, 58.0, 0, 0, 0, (), ""),
    ("ritek-dvd-r-e", "dvd", "Ritek DVD-R (E series)", 2298496, 24.063109184084034, 58.23373375457525,
     -3.2229430281730407e-06, 1.0507210681810583e-05, -8.562064227346657e-06, ("RITEK", "-R"), "bczhc"),
    ("ritek-dvd+r-e", "dvd", "Ritek DVD+R (E series)", 2295104, 24.048201325754512, 58.02648816120639,
     4.448895078187968e-05, -0.00010130233076827166, 6.625808735161595e-05, ("RITEK", "+R"), "EternalEve"),
    ("ritek-dvd+rw-4x", "dvd", "Ritek Excellent X DVD+RW 4×", 2295104, 23.94175055849737, 58.14381800018976,
     2.527588772812498e-05, -6.043471664833591e-06, -8.489947530016172e-08, ("RITEK", "+RW"), "FanJZSS"),
    ("verbatim-dvd-r-azo", "dvd", "Verbatim DVD-R AZO (43533 / 43523)", 2297888, 23.991460627731737,
     57.964893657925366, -3.9256854319227684e-05, 6.964795915429256e-05, -4.670918950137523e-05,
     ("MCC 03RG20",), "H4CNPE"),
    ("verbatim-dvd+r-azo", "dvd", "Verbatim DVD+R AZO (43498)", 2295104, 23.954070288547207, 57.981456053451275,
     -1.1055153059816393e-05, -1.7233535436312236e-06, 5.55123860136712e-06, ("MCC 004",), "Disappear9"),
    ("verbatim-dvd+rw", "dvd", "Verbatim DVD+RW (94520 / 95043)", 2295104, 23.980218014466367, 57.992242964473164,
     -1.1634886202119528e-05, -3.3979833896105916e-07, 4.091381687648905e-06, ("MKM A02",), ""),
    ("verbatim-dvd-rw", "dvd", "Verbatim DVD-RW (43284 / 43285)", 2297888, 23.987195309256087, 57.96147511900821,
     -6.895292187853084e-05, 0.00011961924687769748, -7.110501507157955e-05, ("MCC 01RW4X",), ""),
    ("philips-dvd+r", "dvd", "Philips DVD+R", 2295104, 24.157723798864616, 57.8810391592571,
     -0.00015487792452410765, 0.0001962455822194293, -8.668360288829188e-05, ("PHILIPS",), "DBPolp"),
    ("cd-80", "cd", "CD-R 80 min (textbook values)", 359849, 24.5, 56.8, 0, 0, 0, (), ""),
    ("ritek-cd-aqua", "cd", "Ritek medical aqua CD-R", 359845, 24.911275, 57.931155, 0, 0, 0, ("RITEK",), ""),
    ("verbatim-cd-r-azo", "cd", "Verbatim CD-R AZO (43438)", 359848, 24.837775, 58.020875, 0, 0, 0, ("VERBATIM",), ""),
    ("verbatim-cd-rw", "cd", "Verbatim CD-RW (43480)", 359849, 24.848239635686063, 58.04108441549514,
     -6.950098231109995e-06, -1.7729155165195826e-05, 1.630320478970918e-05, ("CD-RW",), ""),
]


@dataclass(frozen=True)
class Preset:
    id: str
    media: str
    label: str
    sectors: int
    r_in: float
    r_out: float
    c1: float
    c2: float
    c3: float
    match: tuple
    credit: str

    def geometry(self) -> "TableGeometry":
        if self.media == "dvd":
            return TableGeometry("dvd", self.r_in, self.r_out, self.sectors * DVD_SYNC_FRAMES,
                                 133.3e-6 * DVD_SECTOR_BITS / DVD_SYNC_FRAMES, self.c1, self.c2, self.c3)
        return TableGeometry("cd", self.r_in, self.r_out, self.sectors * CD_FRAMES, 1200.0 / 7350.0,
                             self.c1, self.c2, self.c3)


PRESETS = [Preset(*r) for r in _RAW]


def for_media(media: str) -> list[Preset]:
    return [p for p in PRESETS if p.media == media]


def by_id(pid: str) -> Optional[Preset]:
    return next((p for p in PRESETS if p.id == pid), None)


def suggest(media: str, kind: str, product: str, sectors: Optional[int]) -> Preset:
    """The preset that most likely matches the disc in the drive."""
    kind_u, prod_u = (kind or "").upper(), (product or "").upper()
    best, score = None, 0
    for p in for_media(media):
        s = 0
        words = [w for w in p.match if not w.startswith(("+", "-"))]
        types = [w for w in p.match if w.startswith(("+", "-"))]
        if words and all(w in prod_u or w in kind_u for w in words):
            s += 2
            if types:
                t = types[0]
                plus = "+" in kind_u
                if (t.startswith("+") == plus) and (("RW" in t) == ("RW" in kind_u)):
                    s += 2
                else:
                    s -= 3
        if sectors and p.sectors == sectors:
            s += 1
        if s > score:
            best, score = p, s
    return best if best and score >= 2 else for_media(media)[0]


# ── the spiral from a preset ───────────────────────────────────────────────────

_GRID = 40001


@dataclass
class TableGeometry:
    """Spiral with a (possibly varying) pitch, from inner/outer radius and the track length.
    Units are DVD sync frames or CD frames, counted from sector 0."""
    media: str
    r_in: float
    r_out: float
    total_units: int
    mm_per_unit: float
    c1: float = 0.0
    c2: float = 0.0
    c3: float = 0.0
    angle0_deg: float = 0.0
    _t: Optional[tuple] = field(default=None, repr=False, compare=False)

    kind = "table"

    # discart's geometry interface
    @property
    def r0_mm(self) -> float:
        return self.r_in

    @property
    def _mm_per_frame(self) -> float:
        return self.mm_per_unit

    @property
    def pitch_um(self) -> float:
        """Mean pitch (what a ring width in turns is measured against)."""
        r, _, n = self._table()
        return (self.r_out - self.r_in) / n[-1] * 1000.0

    def _f(self, r: float) -> float:
        x = (r - self.r_in) / (self.r_out - self.r_in)
        return 1 + self.c1 * x + self.c2 * x * x + self.c3 * x * x * x

    def _table(self):
        if self._t is None:
            h = (self.r_out - self.r_in) / (_GRID - 1)
            rs = [self.r_in + i * h for i in range(_GRID)]
            g = [0.0] * _GRID                       # ∫ 2πr/f dr  (= p0 · length)
            n = [0.0] * _GRID                       # ∫ 1/f dr    (= p0 · turns)
            prev_g, prev_n = 2 * math.pi * rs[0] / self._f(rs[0]), 1 / self._f(rs[0])
            for i in range(1, _GRID):
                cg, cn = 2 * math.pi * rs[i] / self._f(rs[i]), 1 / self._f(rs[i])
                g[i] = g[i - 1] + (prev_g + cg) * h / 2
                n[i] = n[i - 1] + (prev_n + cn) * h / 2
                prev_g, prev_n = cg, cn
            p0 = g[-1] / (self.total_units * self.mm_per_unit)
            length = [x / p0 for x in g]            # mm of track at rs[i]
            turns = [x / p0 for x in n]
            object.__setattr__(self, "_t", (rs, length, turns))
        return self._t

    @staticmethod
    def _interp(xs, ys, x):
        i = bisect_left(xs, x)
        if i <= 0:
            i = 1
        elif i >= len(xs):
            i = len(xs) - 1
        x0, x1 = xs[i - 1], xs[i]
        return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - x0) / (x1 - x0)

    def radius(self, u: float) -> float:
        rs, length, _ = self._table()
        return self._interp(length, rs, u * self.mm_per_unit)

    def turns(self, u: float) -> float:
        rs, length, turns = self._table()
        return self._interp(length, turns, u * self.mm_per_unit)

    def angle(self, u: float) -> float:
        return 2 * math.pi * self.turns(u) + math.radians(self.angle0_deg)

    def unit_at_radius(self, r: float) -> float:
        rs, length, _ = self._table()
        return self._interp(rs, length, r) / self.mm_per_unit

    def unit_at_turns(self, n: float) -> float:
        rs, length, turns = self._table()
        return self._interp(turns, length, n) / self.mm_per_unit

    def frame_at(self, r_mm: float, theta: float) -> float:
        rs, length, turns = self._table()
        n_r = self._interp(rs, turns, r_mm)
        a0 = math.radians(self.angle0_deg)
        d = (theta - a0 - 2 * math.pi * n_r + math.pi) % (2 * math.pi) - math.pi
        return self.unit_at_turns(n_r + d / (2 * math.pi))

    def to_dict(self) -> dict:
        d = {k: v for k, v in asdict(self).items() if k != "_t"}
        d["kind"] = "table"
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "TableGeometry":
        return cls(d["media"], float(d["r_in"]), float(d["r_out"]), int(d["total_units"]), float(d["mm_per_unit"]),
                   float(d.get("c1", 0)), float(d.get("c2", 0)), float(d.get("c3", 0)), float(d.get("angle0_deg", 0)))


@dataclass
class AdjustedGeometry:
    """A geometry with the spokes-photo correction: N'(u) = N(u)·(1 + twist) + bend·N(u)²/N_ref.
    Radius is the base's."""
    base: object
    twist: float = 0.0
    bend: float = 0.0
    n_ref: float = 45000.0

    kind = "adjusted"

    @property
    def r0_mm(self):
        return self.base.r0_mm

    @property
    def pitch_um(self):
        return self.base.pitch_um

    @property
    def _mm_per_frame(self):
        return self.base._mm_per_frame

    @property
    def angle0_deg(self):
        return getattr(self.base, "angle0_deg", 0.0)

    def _adj(self, n: float) -> float:
        return n * (1 + self.twist) + self.bend * n * n / self.n_ref

    def turns(self, u: float) -> float:
        return self._adj(self.base.turns(u))

    def radius(self, u: float) -> float:
        return self.base.radius(u)

    def angle(self, u: float) -> float:
        return 2 * math.pi * self.turns(u) + math.radians(self.angle0_deg)

    def unit_at_radius(self, r: float) -> float:
        return self.base.unit_at_radius(r)

    def unit_at_turns(self, n: float) -> float:
        # invert _adj (monotonic for the small corrections used), then the base
        lo, hi = 0.0, max(1.0, n * 2 + 10)
        for _ in range(80):
            mid = (lo + hi) / 2
            if self._adj(mid) < n:
                lo = mid
            else:
                hi = mid
        return self.base.unit_at_turns((lo + hi) / 2)

    def frame_at(self, r_mm: float, theta: float) -> float:
        u = self.base.unit_at_radius(r_mm)
        n_r = self.turns(u)
        a0 = math.radians(self.angle0_deg)
        d = (theta - a0 - 2 * math.pi * n_r + math.pi) % (2 * math.pi) - math.pi
        return self.unit_at_turns(n_r + d / (2 * math.pi))

    def to_dict(self) -> dict:
        return {"kind": "adjusted", "base": self.base.to_dict(), "twist": self.twist, "bend": self.bend,
                "n_ref": self.n_ref}
