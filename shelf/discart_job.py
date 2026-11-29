"""
Disc art jobs: everything the Disc art screen (ui/disc_art.py) and the CLI do, for CD and DVD
alike, plus the calibration that finds how the spiral really runs on a brand of discs.

Calibration (our own method)
----------------------------
What a picture needs is the number of turns N(s) the spiral has made after unit s (a DVD
sync frame, a CD frame). With a constant pitch and speed, N(s) = sqrt(a² + b·s) − a, where
a = r0/p and b = (mm per unit)/(π·p). The textbook a and b are off by a few percent on real
discs, and a picture needs N to about 0.1 turn out of ~40 000. So:

1. Tone test: 16 rings of byte values; the person picks the lightest and darkest.
2. Sweeps (3 discs, each ~5× finer): two zones (inner, outer) of narrow rings. Ring j
   is drawn with the turn rate scaled by k_j around the current best guess, as a 4-slice
   pattern. Only rings whose k matches the disc show crisp slices; the rest blur to grey.
   The person clicks the crispest ring of each zone on a photo → two (s, k) → new a, b.
3. Fine: 12 spokes drawn with the result. Leftover error shows as gently curved spokes; the
   person matches an overlay to the photo with two sliders (twist, bend) → final a, b.

Profiles are kept per disc maker ("Media product" from the drive): the same discs keep
their calibration, and a new brand starts from the textbook values.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Sequence

from PIL import Image

import config
from shelf import discart as cd
from shelf import discart_dvd as dvd
from shelf import discart_presets as presets

ProgressFn = Callable[[float], None]
TWO_PI = 2 * math.pi

# stage numbers stored in a profile
STAGE_NONE, STAGE_TONES, STAGE_SWEEP_A, STAGE_SWEEP_B, STAGE_SWEEP_C, STAGE_FINE = range(6)
SWEEP_BAND_MM = {STAGE_SWEEP_A: 0.30, STAGE_SWEEP_B: 0.80, STAGE_SWEEP_C: 2.00}
SEPARATOR_EVERY = 5


# ── geometry in turns: N(s) = sqrt(a² + b s) − a ───────────────────────────────

def ab_of(geo) -> tuple[float, float]:
    """a, b of the constant-pitch spiral closest to geo around its middle (for constant-pitch
    geometries: exact)."""
    if hasattr(geo, "_ab") and not isinstance(geo, (presets.TableGeometry, presets.AdjustedGeometry)):
        return geo._ab()
    p = geo.pitch_um / 1000.0
    return geo.r0_mm / p, geo._mm_per_frame / (math.pi * p)


def turns(geo, s: float) -> float:
    return geo.turns(s)


def rate(geo, s: float) -> float:
    """Turns per unit at unit s."""
    if isinstance(geo, (cd.CdGeometry, dvd.DvdGeometry)):
        a, b = geo._ab()
        return b / (2 * math.sqrt(a * a + b * s))
    h = 2000.0
    return (geo.turns(s + h) - geo.turns(s - h)) / (2 * h)


def _media_of(geo) -> str:
    if isinstance(geo, presets.AdjustedGeometry):
        return _media_of(geo.base)
    if isinstance(geo, presets.TableGeometry):
        return geo.media
    return "dvd" if isinstance(geo, dvd.DvdGeometry) else "cd"


def with_ab(geo, a: float, b: float):
    """A constant-pitch geometry with these a, b, keeping r0 (only N(s) matters for the picture)."""
    p = geo.r0_mm / a                                   # mm
    mm_unit = b * math.pi * p
    if _media_of(geo) == "dvd":
        return dvd.DvdGeometry(r0_mm=geo.r0_mm, pitch_um=p * 1000.0, bit_nm=mm_unit / dvd.SYNC_FRAME_BITS * 1e6)
    return cd.CdGeometry(r0_mm=geo.r0_mm, pitch_um=p * 1000.0, velocity_ms=mm_unit * cd.FRAMES_PER_SECOND / 1000.0)


def solve_two_rates(geo, s1: float, k1: float, s2: float, k2: float):
    """New geometry whose turn rate is k1·rate(s1) at s1 and k2·rate(s2) at s2."""
    r1, r2 = k1 * rate(geo, s1), k2 * rate(geo, s2)
    q1, q2 = r1 * r1, r2 * r2
    if abs(q1 - q2) < 1e-30 or s1 == s2:
        raise ValueError("the two measurements are too close")
    b = 4 * q1 * q2 * (s2 - s1) / (q1 - q2)
    a2 = -(q1 * s1 - q2 * s2) * b / (q1 - q2)
    if b <= 0 or a2 <= 0:
        raise ValueError("these measurements do not fit a spiral; check the picked rings")
    return with_ab(geo, math.sqrt(a2), b)


def adjust(geo, twist: float, bend: float):
    """The spokes-photo correction on top of any geometry."""
    if twist == 0 and bend == 0:
        return geo
    if isinstance(geo, presets.AdjustedGeometry):
        return presets.AdjustedGeometry(geo.base, geo.twist + twist, geo.bend + bend, geo.n_ref)
    return presets.AdjustedGeometry(geo, twist, bend)


def scale_ab(geo, twist: float, bend: float):
    """Fine stage: b scaled by (1+twist), a by (1+bend)."""
    a, b = ab_of(geo)
    return with_ab(geo, a * (1 + bend), b * (1 + twist))


# ── media: what differs between CD and DVD ─────────────────────────────────────

@dataclass(frozen=True)
class Plan:
    media: str                       # "dvd" | "cd"
    geo: object
    data_sectors: int
    first_unit: int                  # unit index of the first drawn unit (from LBA/LSN 0)
    groups: int                      # sectors drawn
    per_group: int                   # units per sector
    raw: object                      # the media's own layout

    @property
    def units(self) -> int:
        return self.groups * self.per_group

    def radius_of_unit(self, u: float) -> float:
        return self.geo.radius(u)

    @property
    def r_first(self) -> float:
        return self.geo.radius(self.first_unit)

    @property
    def r_last(self) -> float:
        return self.geo.radius(self.first_unit + self.units)

    def unit_at_radius(self, r_mm: float) -> float:
        return self.geo.unit_at_radius(r_mm)


def default_geo(media: str, cap: int):
    return dvd.DvdGeometry.for_capacity(cap) if media == "dvd" else cd.CdGeometry.for_capacity(cap)


def preset_geo(drive: "Drive"):
    """The measured preset that best matches the disc in the drive."""
    return presets.suggest(drive.media, drive.kind, drive.product, drive.sectors).geometry()


def geo_from_dict(media: str, d: Optional[dict], cap: int):
    if not d:
        return default_geo(media, cap)
    kind = d.get("kind")
    if kind == "table":
        return presets.TableGeometry.from_dict(d)
    if kind == "adjusted":
        return presets.AdjustedGeometry(geo_from_dict(media, d["base"], cap), float(d.get("twist", 0)),
                                        float(d.get("bend", 0)), float(d.get("n_ref", 45000.0)))
    return dvd.DvdGeometry.from_dict(d) if media == "dvd" else cd.CdGeometry.from_dict(d)


def make_plan(media: str, iso_bytes: int, cap: int, geo=None, max_mm: Optional[float] = None,
              start_lsn: int = 0) -> Plan:
    """start_lsn > 0: a new session on an open disc, starting at that sector (DVD only); the
    session holds the files again (iso_bytes) and then the picture."""
    geo = geo or default_geo(media, cap)
    if media == "dvd":
        lay = dvd.plan(iso_bytes + start_lsn * dvd.SECTOR, cap, geo, max_mm)
        return Plan("dvd", geo, lay.data_sectors, lay.art_start * dvd.SYNC_FRAMES, lay.art_sectors,
                    dvd.SYNC_FRAMES, lay)
    lay = cd.plan(iso_bytes, cap)
    if max_mm:                                           # stop drawing early: shorter audio track
        last = int(geo.unit_at_radius(max_mm) // cd.FRAMES_PER_SECTOR) - lay.audio_start
        if 0 < last < lay.audio_sectors:
            lay = cd.Layout(lay.data_sectors, lay.audio_start, last)
    if start_lsn:
        raise ValueError("pictures can be added to open DVDs only")
    return Plan("cd", geo, lay.data_sectors, lay.audio_start * cd.FRAMES_PER_SECTOR, lay.audio_sectors,
                cd.FRAMES_PER_SECTOR, lay)


def bytes_needed(plan: Plan) -> int:
    if plan.media == "dvd":
        return (plan.data_sectors + plan.groups) * dvd.SECTOR
    return plan.units * cd.FRAME_BYTES + plan.data_sectors * 2048


# ── what to draw ───────────────────────────────────────────────────────────────

def picture_tones(art: Image.Image, plan: Plan, progress: Optional[ProgressFn] = None) -> bytearray:
    return cd.trace(art, plan.geo, plan.first_unit, plan.groups, plan.per_group, progress)


@dataclass(frozen=True)
class Band:
    zone: int                        # 0 inner, 1 outer
    index: int                       # 1-based within the zone
    k: float
    u_from: int                      # units, absolute
    u_to: int

    @property
    def u_mid(self) -> float:
        return (self.u_from + self.u_to) / 2


@dataclass(frozen=True)
class Sweep:
    stage: int
    bands: tuple[Band, ...]
    step: float

    def zone(self, z: int) -> list[Band]:
        return [b for b in self.bands if b.zone == z]


def plan_sweep(plan: Plan, stage: int) -> Sweep:
    """Two zones of rings across the drawn area; ring k values centred on 1 (the current guess)."""
    w = SWEEP_BAND_MM[stage]
    p = plan.geo.pitch_um / 1000.0
    step = 0.5 * p / w                                     # ≤ 1/4 turn of drift across a ring
    r0, r1 = plan.r_first + 0.4, plan.r_last - 0.2
    mid = (r0 + r1) / 2
    bands = []
    for z, (za, zb) in enumerate(((r0, mid - 0.4), (mid + 0.4, r1))):
        n = max(3, int((zb - za) // w))
        if n % 2 == 0:
            n -= 1                                         # odd: one ring sits exactly on k = 1
        for j in range(n):
            ra, rb = za + j * w, za + (j + 1) * w
            k = 1 + (j - (n - 1) / 2) * step
            bands.append(Band(z, j + 1, k, int(plan.unit_at_radius(ra)), int(plan.unit_at_radius(rb))))
    return Sweep(stage, tuple(bands), step)


def sweep_tones(plan: Plan, sweep: Sweep, progress: Optional[ProgressFn] = None) -> bytearray:
    """1 = light. Each ring: 4 slices (light/dark quarters) drawn with its k; a thin dark ring
    every 5 rings and between zones helps counting; everything else light."""
    out = bytearray(b"\x01" * plan.units)
    geo = plan.geo
    first = plan.first_unit
    total = len(sweep.bands)
    for i, band in enumerate(sweep.bands):
        u0, u1 = max(band.u_from, first), min(band.u_to, first + plan.units)
        if u1 <= u0:
            continue
        n0 = geo.turns(u0)
        k = band.k
        # walk in chunks; inside a chunk N is linear enough (sector-sized steps)
        step_u = plan.per_group
        u = u0
        nb = n0
        while u < u1:
            e = min(u1, u + step_u)
            na = nb
            nb = geo.turns(e)
            dn = (nb - na) / (e - u)
            q = (n0 + k * (na - n0)) * 4.0                  # quarter-turns
            dq = k * dn * 4.0
            base = u - first
            for x in range(e - u):
                out[base + x] = (int(q) & 1) ^ 1
                q += dq
            u = e
        if band.index % SEPARATOR_EVERY == 0 or band.index == 1:      # a thin dark ring (~0.1 mm)
            r = plan.geo.radius(band.u_from)
            s0 = max(0, band.u_from - first)
            s1 = max(s0, min(plan.units, int(plan.unit_at_radius(r + 0.1)) - first))
            out[s0:s1] = b"\x00" * (s1 - s0)
        if progress and i % 4 == 0:
            progress(i / total)
    if progress:
        progress(1.0)
    return out


def solve_sweep(plan: Plan, sweep: Sweep, pick_inner: int, pick_outer: int):
    """The person's crispest ring in each zone (1-based) → the corrected geometry."""
    bi = next(b for b in sweep.zone(0) if b.index == pick_inner)
    bo = next(b for b in sweep.zone(1) if b.index == pick_outer)
    return solve_two_rates(plan.geo, bi.u_mid, bi.k, bo.u_mid, bo.k)


def spoke_points(drawn_geo, true_geo, alpha: float, first_unit: int, last_unit: int,
                 rotate: float = 0.0, samples: int = 900) -> list[tuple[float, float]]:
    """Where a spoke drawn at angle alpha (with drawn_geo) shows on a disc that really runs as
    true_geo: (radius mm, angle rad) points from inside out. Radius from drawn_geo (close
    enough to see); angle from true_geo, plus `rotate`."""
    a0 = math.radians(getattr(drawn_geo, "angle0_deg", 0.0))
    n_first, n_last = drawn_geo.turns(first_unit), drawn_geo.turns(last_unit)
    off = (alpha - a0) / TWO_PI
    m0, m1 = math.ceil(n_first - off), math.floor(n_last - off)
    if m1 <= m0:
        return []
    pts = []
    stride = max(1, (m1 - m0) // samples)
    for m in range(m0, m1 + 1, stride):
        s = drawn_geo.unit_at_turns(m + off)             # the unit where the drawn angle hits alpha
        pts.append((drawn_geo.radius(s), (TWO_PI * true_geo.turns(s) + rotate) % TWO_PI))
    return pts


# ── writing the files ──────────────────────────────────────────────────────────

def session_files(tag, cover_jpg: Optional[bytes], icon: Optional[bytes]) -> dict:
    """The disc's files for a new session (no filler: the session is not a tiny volume)."""
    from shelf import disc
    files = disc.disc_files(tag, cover_jpg, icon)
    files.pop(f"{disc.TAG_DIR}/PAD.BIN", None)
    return files


def session_volume(tag, cover_jpg: Optional[bytes], icon: Optional[bytes], start_lsn: int) -> bytes:
    from shelf import disc, iso_writer
    return iso_writer.build(session_files(tag, cover_jpg, icon), disc.volume_label(tag.title), start_lsn)


def _small_iso(out: Path, title: str) -> Path:
    from shelf import disc
    tag = disc.DiscTag(store="steam", game_id="0", title=title, app=f"Steam Shelf {config.VERSION}")
    return disc.build_iso(tag, out / "data.iso")


def write_values(plan: Plan, out_dir: Path, iso, values: bytes,
                 progress: Optional[ProgressFn] = None, start_lsn: int = 0) -> Path:
    """values[i] = the byte for drawn unit i (already dark/light, or a tone-test byte).
    Returns what the burner takes: disc.iso (DVD) or disc.toc (CD). `iso` is a path or the
    bytes of the files' volume. start_lsn > 0: only the new session (files again + picture)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if plan.media == "dvd":
        lay = plan.raw
        image = out_dir / ("session.bin" if start_lsn else "disc.iso")
        head = iso if isinstance(iso, (bytes, bytearray)) else iso.read_bytes()
        head += b"\0" * ((lay.data_sectors - start_lsn) * dvd.SECTOR - len(head))
        uniform: dict = {}
        with open(image, "wb") as fp:
            fp.write(head)
            buf = []
            for sct in range(lay.art_sectors):
                lsn = lay.art_start + sct
                vals = values[sct * dvd.SYNC_FRAMES:(sct + 1) * dvd.SYNC_FRAMES]
                if vals.count(vals[0]) == len(vals):
                    key = (dvd.preset_for(lsn), vals[0])
                    sec = uniform.get(key)
                    if sec is None:
                        sec = uniform[key] = dvd.sector_bytes(lsn, list(vals))
                else:
                    sec = dvd.sector_bytes(lsn, list(vals))
                buf.append(sec)
                if len(buf) == 4096:
                    fp.write(b"".join(buf))
                    buf.clear()
                    if progress:
                        progress(sct / lay.art_sectors)
            fp.write(b"".join(buf))
        if progress:
            progress(1.0)
        return image
    lay = plan.raw
    data = out_dir / "data.iso"
    if iso.resolve() != data.resolve():
        data.write_bytes(iso.read_bytes())
    wav = out_dir / "art.wav"
    n = len(values)
    with open(wav, "wb") as fp:
        fp.write(b"RIFF" + struct.pack("<I", 36 + n * cd.FRAME_BYTES) + b"WAVE")
        fp.write(b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 44100 * 4, 4, 16))
        fp.write(b"data" + struct.pack("<I", n * cd.FRAME_BYTES))
        chunk = 98 * 4096
        for start in range(0, n, chunk):
            col = bytes(values[start:start + chunk])
            buf = bytearray(len(col) * cd.FRAME_BYTES)
            for j in range(cd.FRAME_BYTES):
                buf[j::cd.FRAME_BYTES] = col
            fp.write(buf)
            if progress:
                progress(start / n)
    toc = out_dir / "disc.toc"
    cd.write_toc(toc, data, wav)
    if progress:
        progress(1.0)
    return toc


def to_values(tones: bytes, dark_or_levels, light: Optional[int] = None) -> bytes:
    """Tone levels → disc bytes. to_values(t, dark, light) for 0/1, or to_values(t, [b0, b1, …])
    with b0 the darkest byte."""
    lv = list(dark_or_levels) if light is None else [dark_or_levels, light]
    table = bytes(lv[min(i, len(lv) - 1)] for i in range(256))
    return bytes(tones).translate(table)


def tone_test_values(plan: Plan, candidates: Sequence[int]) -> tuple[bytes, list[tuple[float, float, int]]]:
    """16 rings, one byte value each, from the inside out (sector-aligned)."""
    per = plan.groups // len(candidates)
    out = bytearray()
    bands = []
    for i, v in enumerate(candidates):
        n = per if i < len(candidates) - 1 else plan.groups - per * i
        u0 = plan.first_unit + len(out)
        out += bytes([v]) * (n * plan.per_group)
        bands.append((round(plan.geo.radius(u0), 2), round(plan.geo.radius(plan.first_unit + len(out)), 2), v))
    return bytes(out), bands


def candidates_for(media: str) -> tuple[int, ...]:
    return dvd.TONE_CANDIDATES if media == "dvd" else cd.TONE_CANDIDATES


def default_tones(media: str) -> tuple[int, int]:
    return (dvd.DEFAULT_DARK, dvd.DEFAULT_LIGHT) if media == "dvd" else (cd.DEFAULT_DARK, cd.DEFAULT_LIGHT)


# ── the drive ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Drive:
    device: str                      # /dev/sr0 or "E:"
    media: str                       # "dvd" | "cd" | ""
    kind: str                        # "DVD-R sequential recording", "CD-R", …
    blank: bool
    sectors: Optional[int]
    product: str                     # who made the disc ("CMC MAG. AM3 , CMC Magnetics…")
    problem: str = ""                # why it can't be used, for the screen
    appendable: bool = False         # written but left open: a picture can be added after it
    nwa: Optional[int] = None        # next writable address (sector) of an open disc

    @property
    def rewritable(self) -> bool:
        k = self.kind.upper()
        return "RW" in k or "BD-RE" in k or "RAM" in k

    @property
    def key(self) -> str:
        """Profile key: the disc maker id, else the disc type."""
        base = (self.product.split(",")[0].strip() or self.kind or "unknown").lower()
        return f"{self.media}:{re.sub(r'[^a-z0-9.+-]+', '_', base)}"


def read_drive(device: str) -> Drive:
    if sys.platform == "win32":
        from shelf import imapi
        return imapi.disc_info(device)
    if not shutil.which("xorriso"):
        return Drive(device, "", "", False, None, "", "no_xorriso")
    info = dvd.media_info(device)
    if info is None:
        return Drive(device, "", "", False, None, "", "no_disc")
    up = info.kind.upper()
    media = "dvd" if info.is_dvd else "cd" if info.is_cd else ""
    problem = ""
    if not info.kind or "NOT PRESENT" in up or "IS NOT PRESENT" in info.status.upper():
        problem = "no_disc"
    elif "BD" in up:
        problem = "bluray"
    elif "DL" in up or "DOUBLE" in up:
        problem = "dual_layer"
    elif not media:
        problem = "unknown"
    appendable = "appendable" in info.status.lower()
    nwa = _next_writable(device) if appendable and media == "dvd" else None
    if not problem and not info.blank and not (appendable and nwa):
        problem = "not_blank"
    if not problem and media == "cd" and not shutil.which("cdrdao"):
        problem = "no_cdrdao"
    sectors = info.sectors
    if media == "cd" and not sectors:
        sectors = cd.disc_capacity(device)
    if nwa and sectors:
        sectors = nwa + sectors                       # "Media space" is what is left after the open session
    return Drive(device, media, info.kind, info.blank, sectors or (dvd.DVD_R_SECTORS if media == "dvd" else None),
                 info.product, problem, appendable, nwa)


_MSINFO = re.compile(r"^\s*(\d+)\s*,\s*(\d+)\s*$", re.M)


def _next_writable(device: str) -> Optional[int]:
    """Where an open disc continues: cdrecord's -msinfo "last session start,next writable"."""
    try:
        res = subprocess.run(["xorriso", "-as", "cdrecord", f"dev={device}", "-msinfo"],
                             capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = _MSINFO.search((res.stdout or "") + "\n" + (res.stderr or ""))
    return int(m.group(2)) if m and int(m.group(2)) > 0 else None


def burn_command(plan_media: str, target: Path, drive: Drive, speed: Optional[int], append: bool = False) -> list[str]:
    if plan_media == "dvd":
        if append:                                    # a new (last) session on an open disc: closes it
            cmd = ["xorrecord", f"dev={drive.device}", "-v", "-eject"]
            if speed:
                cmd.append(f"speed={int(speed)}")
            return cmd + [str(target)]
        return dvd.burn_command(target, drive.device, speed, drive.kind or "DVD-R")
    return cd.burn_command(target, drive.device, speed)


_PROGRESS = re.compile(r"(\d+)\s+of\s+(\d+)\s+MB written")
_CDRDAO = re.compile(r"Wrote\s+(\d+)\s+of\s+(\d+)\s+MB")


def burn_progress(line: str) -> Optional[float]:
    m = _PROGRESS.search(line) or _CDRDAO.search(line)
    if m and int(m.group(2)):
        return int(m.group(1)) / int(m.group(2))
    return None


def burn_problem(log: str) -> str:
    """The line worth showing when a burn fails."""
    for pat in (r"\[3 0C 00\][^\n]*", r"SCSI error[^\n]*", r"FATAL[^\n]*", r"FAILURE[^\n]*", r"ERROR[^\n]*"):
        m = re.findall(pat, log)
        if m:
            return m[0].strip()[:200]
    return ""


# ── profiles (one per disc maker) ──────────────────────────────────────────────

PROFILES = config.DATA_DIR / "discart" / "profiles.json"


@dataclass
class Profile:
    key: str
    media: str
    dark: int
    light: int
    max_mm: Optional[float] = None
    geometry: Optional[dict] = None
    stage: int = STAGE_NONE
    product: str = ""
    history: list = field(default_factory=list)
    levels: list = field(default_factory=list)          # tone bytes, darkest first (2–4); [] = [dark, light]
    preset: str = ""                                     # discart_presets id the geometry started from

    def tone_bytes(self) -> list[int]:
        return list(self.levels) if len(self.levels) >= 2 else [self.dark, self.light]

    def geo(self, cap: int):
        return geo_from_dict(self.media, self.geometry, cap)

    def to_dict(self) -> dict:
        return {"media": self.media, "dark": self.dark, "light": self.light, "max_mm": self.max_mm,
                "geometry": self.geometry, "stage": self.stage, "product": self.product,
                "history": self.history[-30:], "levels": list(self.levels), "preset": self.preset}


def _all() -> dict:
    try:
        d = json.loads(PROFILES.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load_profile(drive_or_key, media: Optional[str] = None, product: str = "") -> Profile:
    key = drive_or_key.key if isinstance(drive_or_key, Drive) else drive_or_key
    media = media or (drive_or_key.media if isinstance(drive_or_key, Drive) else key.split(":")[0])
    product = product or (drive_or_key.product if isinstance(drive_or_key, Drive) else "")
    d = _all().get(key)
    dark, light = default_tones(media)
    if not isinstance(d, dict):
        return Profile(key, media, dark, light, product=product)
    return Profile(key, media, int(d.get("dark", dark)), int(d.get("light", light)), d.get("max_mm"),
                   d.get("geometry"), int(d.get("stage", STAGE_NONE)), d.get("product", product),
                   list(d.get("history", [])), [int(x) for x in d.get("levels", []) if 0 <= int(x) <= 255],
                   str(d.get("preset", "")))


def save_profile(p: Profile, note: str = "") -> None:
    allp = _all()
    if note:
        import time
        p.history.append({"at": time.strftime("%Y-%m-%d %H:%M"), "note": note, "stage": p.stage,
                          "geometry": p.geometry})
    allp[p.key] = p.to_dict()
    allp["_last"] = p.key
    PROFILES.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROFILES.with_suffix(".tmp")
    tmp.write_text(json.dumps(allp, indent=2), encoding="utf-8")
    tmp.replace(PROFILES)


def last_profile() -> Profile:
    """The profile used last (for when there is no disc in the drive), or a DVD one."""
    key = _all().get("_last")
    if isinstance(key, str) and ":" in key:
        return load_profile(key)
    return load_profile("dvd:default", "dvd")


def free_bytes(path: Path) -> int:
    path.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(path).free


WORK_DIR = config.DATA_DIR / "discart"
