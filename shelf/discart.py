"""
Disc art: a picture you can see on the burned side of a CD, next to the game.

Our own method, worked out from the public CD standards (ECMA-130 / Red Book,
ECMA-394 for CD-R), no third-party code:

* The disc is a **mixed-mode CD**: track 1 is the usual small data track
  (ISO 9660 + Joliet with STEAMSHELF/DISC.JSON, so the disc still starts the
  game), track 2 is an audio track that fills the rest of the disc.
* An audio track is written as it is (no scrambler, no sector headers), so
  every byte of it is ours. Two byte values leave marks that look different
  under light: one reads darker, the other lighter. Choosing which value goes
  where along the spiral draws the picture.
* Where a byte lands: the track is a spiral with a fixed pitch, written at a
  constant linear speed. Frame f (24 bytes, 1/7350 s) sits at track length
  L = f·v/7350 from the start of the program area, so at radius
  r = sqrt(r0² + p·L/π) and angle φ = 2π·(r − r0)/p. r0, p and v differ a bit
  per disc brand: the calibration disc measures them (CdGeometry).

Everything here is the standard library plus Pillow, and streams to disk: an
80-minute disc is ~800 MB of audio.
"""
from __future__ import annotations

import math
import re
import struct
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from PIL import Image, ImageDraw, ImageOps

SECTOR_BYTES = 2352                 # one CD sector (1/75 s of audio)
FRAMES_PER_SECTOR = 98              # F1 frames per sector
FRAME_BYTES = 24                    # audio bytes per frame (6 stereo samples)
FRAMES_PER_SECOND = 7350
SECTORS_PER_SECOND = 75
PREGAP_SECTORS = 150                # 2 s before the audio track (data → audio)
LEADOUT_MARGIN = 300                # sectors left unused before the lead-out
DISC_MM = 120.0

# Starting tone pair, reported publicly for CD-R; the tone test disc picks the pair
# that shows best on your discs and your drive (both are just settings).
DEFAULT_DARK = 0x0D
DEFAULT_LIGHT = 0xAA
TONE_CANDIDATES = (0x00, 0x0D, 0x22, 0x33, 0x49, 0x55, 0x6D, 0x80, 0x92, 0xAA, 0xB6, 0xCC, 0xDB, 0xEE, 0xF0, 0xFF)

# Delay (in frames) that the drive's CIRC encoder gives each of the 24 bytes of a frame
# before it reaches the disc. With it, the bytes are placed early so that every frame
# on the disc carries one tone and edges stay sharp. None: no correction (edges soften
# by up to ~18 mm of track). Filled in from ECMA-130 §16 once it is checked.
CIRC_DELAYS: Optional[Sequence[int]] = None

ProgressFn = Callable[[float], None]


# ── geometry ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CdGeometry:
    """Where the spiral runs. Defaults: an 80-minute CD-R (r0 25 mm, pitch 1.5 µm),
    with the speed chosen so the last sector lands at 58 mm."""
    r0_mm: float = 25.0              # radius of LBA 0 (start of the program area)
    pitch_um: float = 1.5            # track pitch
    velocity_ms: float = 1.1962      # linear speed, m/s
    angle0_deg: float = 0.0          # angle of LBA 0 (only turns the picture)

    @classmethod
    def for_capacity(cls, sectors: int, r0_mm: float = 25.0, r_end_mm: float = 58.0,
                     pitch_um: float = 1.5) -> "CdGeometry":
        """The speed that makes `sectors` fill r0…r_end at this pitch."""
        area = math.pi * (r_end_mm ** 2 - r0_mm ** 2)              # mm²
        length_mm = area / (pitch_um / 1000.0)
        v = length_mm / 1000.0 / (sectors / SECTORS_PER_SECOND)
        return cls(r0_mm=r0_mm, pitch_um=pitch_um, velocity_ms=v)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CdGeometry":
        known = {k: float(d[k]) for k in ("r0_mm", "pitch_um", "velocity_ms", "angle0_deg") if k in d}
        return cls(**known)

    # frame index (from LBA 0) → position
    @property
    def _mm_per_frame(self) -> float:
        return self.velocity_ms * 1000.0 / FRAMES_PER_SECOND

    def radius(self, frame: float) -> float:
        p = self.pitch_um / 1000.0
        return math.sqrt(self.r0_mm ** 2 + p * frame * self._mm_per_frame / math.pi)

    def angle(self, frame: float) -> float:
        """Radians turned since LBA 0 (not wrapped)."""
        p = self.pitch_um / 1000.0
        return 2 * math.pi * (self.radius(frame) - self.r0_mm) / p + math.radians(self.angle0_deg)

    # turns since LBA 0 in closed form: N(u) = sqrt(a² + b·u) − a, a = r0/p, b = mm/(π·p)
    def _ab(self) -> tuple[float, float]:
        p = self.pitch_um / 1000.0
        return self.r0_mm / p, self._mm_per_frame / (math.pi * p)

    def turns(self, frame: float) -> float:
        a, b = self._ab()
        return math.sqrt(a * a + b * frame) - a

    def unit_at_turns(self, n: float) -> float:
        a, b = self._ab()
        return ((n + a) ** 2 - a * a) / b

    def unit_at_radius(self, r_mm: float) -> float:
        return self.unit_at_turns((r_mm - self.r0_mm) / (self.pitch_um / 1000.0))

    def frame_at(self, r_mm: float, theta: float) -> float:
        """The frame on the spiral turn nearest to (r, θ)."""
        p = self.pitch_um / 1000.0
        phi_r = 2 * math.pi * (r_mm - self.r0_mm) / p + math.radians(self.angle0_deg)
        d = (theta - phi_r + math.pi) % (2 * math.pi) - math.pi
        r = self.r0_mm + (phi_r + d - math.radians(self.angle0_deg)) * p / (2 * math.pi)
        return math.pi * (r * r - self.r0_mm ** 2) / p / self._mm_per_frame


# ── layout ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Layout:
    data_sectors: int                # track 1 (the ISO)
    audio_start: int                 # LBA of track 2
    audio_sectors: int

    @property
    def audio_frames(self) -> int:
        return self.audio_sectors * FRAMES_PER_SECTOR

    @property
    def minutes(self) -> float:
        return (self.audio_start + self.audio_sectors) / SECTORS_PER_SECOND / 60


def plan(iso_bytes: int, capacity_sectors: int) -> Layout:
    data = -(-iso_bytes // 2048)
    start = data + PREGAP_SECTORS
    audio = capacity_sectors - start - LEADOUT_MARGIN
    if audio < SECTORS_PER_SECOND * 10:
        raise ValueError("the disc is too small for a picture")
    return Layout(data, start, audio)


# ── the picture ────────────────────────────────────────────────────────────────

def prepare(src: Image.Image, px: int = 1200, *, fit: str = "cover", invert: bool = False,
            dither: bool = True, background: int = 255) -> Image.Image:
    """The picture as the whole disc sees it: a square px×px 1-bit image, 120 mm wide.
    `fit`: "cover" fills the disc, "contain" keeps all of it (bars on the sides).
    White = light tone, black = dark tone."""
    im = ImageOps.exif_transpose(src).convert("L")
    if fit == "contain":
        im = ImageOps.contain(im, (px, px), Image.Resampling.LANCZOS)
        canvas = Image.new("L", (px, px), background)
        canvas.paste(im, ((px - im.width) // 2, (px - im.height) // 2))
        im = canvas
    else:
        im = ImageOps.fit(im, (px, px), Image.Resampling.LANCZOS)
    im = ImageOps.autocontrast(im, cutoff=1)
    if invert:
        im = ImageOps.invert(im)
    return im.convert("1", dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE)


_TRIG = 4096


def tones(art: Image.Image, geo: CdGeometry, layout: Layout,
          progress: Optional[ProgressFn] = None) -> bytearray:
    """One byte per audio frame: 1 where the picture is light, 0 where dark."""
    return trace(art, geo, layout.audio_start * FRAMES_PER_SECTOR, layout.audio_sectors,
                 FRAMES_PER_SECTOR, progress)


def levels_image(art: Image.Image) -> Image.Image:
    """An "L" image whose pixel values are tone levels (0 = darkest). A 1-bit image becomes
    levels 0/1; an image from prepare_levels() already is one."""
    if art.mode == "1":
        return art.convert("L").point(lambda v: 1 if v > 127 else 0)
    if art.mode == "P":
        return Image.frombytes("L", art.size, art.tobytes())
    return art


def prepare_levels(src: Image.Image, levels: int, px: int = 1200) -> Image.Image:
    """A square px×px picture (120 mm wide, already composed) → tone levels 0..levels-1,
    Floyd–Steinberg dithered between neighbouring levels only, so with 3–4 tones the grain
    is much finer than black/white dots."""
    im = ImageOps.exif_transpose(src).convert("L")
    if im.size != (px, px):
        im = im.resize((px, px), Image.Resampling.LANCZOS)
    n = max(2, min(8, int(levels)))
    pal = Image.new("P", (1, 1))
    grays = [round(i * 255 / (n - 1)) for i in range(n)]
    pal.putpalette([g for v in grays for g in (v, v, v)] + [0, 0, 0] * (256 - n))
    q = im.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG)
    return Image.frombytes("L", q.size, q.tobytes())


def trace(art: Image.Image, geo, first_unit: int, groups: int, per_group: int,
          progress: Optional[ProgressFn] = None) -> bytearray:
    """Walk the spiral from unit `first_unit`, `groups` × `per_group` units (a CD sector is
    98 frames, a DVD sector 26 sync frames), and read the picture's tone level under each
    unit (0 = darkest; a 1-bit picture gives 0/1). Within a group the radius barely moves,
    so it is computed once."""
    lv = levels_image(art)
    w = lv.width
    pix = lv.tobytes()
    scale = w / DISC_MM
    c = (w - 1) / 2
    cos_t = [math.cos(2 * math.pi * i / _TRIG) for i in range(_TRIG)]
    sin_t = [math.sin(2 * math.pi * i / _TRIG) for i in range(_TRIG)]
    k_ang = _TRIG / (2 * math.pi)
    out = bytearray(groups * per_group)
    mm_f = geo._mm_per_frame
    for s in range(groups):
        f0 = first_unit + s * per_group
        r = geo.radius(f0 + per_group / 2)
        a = geo.angle(f0) * k_ang
        da = mm_f / r * k_ang
        rs = r * scale
        base = s * per_group
        for k in range(per_group):
            i = int(a) & (_TRIG - 1)
            x = int(c + rs * cos_t[i])
            y = int(c - rs * sin_t[i])
            if 0 <= x < w and 0 <= y < w:
                out[base + k] = pix[y * w + x]
            a += da
        if progress and s % 4096 == 0:
            progress(s / groups)
    if progress:
        progress(1.0)
    return out


def write_wav(path: Path, frame_tones: bytes, dark: int = DEFAULT_DARK, light: int = DEFAULT_LIGHT,
              delays: Optional[Sequence[int]] = CIRC_DELAYS, chunk_frames: int = 98 * 4096) -> int:
    """The audio track (44.1 kHz, 16-bit stereo WAV, bytes in disc order). Each frame
    becomes 24 bytes of its tone. Returns the bytes of audio written."""
    table = bytes(light if i else dark for i in range(256))
    n = len(frame_tones)
    data_len = n * FRAME_BYTES
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fp:
        fp.write(b"RIFF" + struct.pack("<I", 36 + data_len) + b"WAVE")
        fp.write(b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 44100 * 4, 4, 16))
        fp.write(b"data" + struct.pack("<I", data_len))
        mapped = bytes(frame_tones).translate(table)
        last = mapped[-1:] if mapped else bytes([dark])
        for start in range(0, n, chunk_frames):
            end = min(n, start + chunk_frames)
            buf = bytearray((end - start) * FRAME_BYTES)
            for j in range(FRAME_BYTES):
                d = delays[j] if delays else 0
                col = mapped[start + d:end + d]
                if len(col) < end - start:                       # past the end: hold the last tone
                    col += last * (end - start - len(col))
                buf[j::FRAME_BYTES] = col
            fp.write(buf)
    return data_len


def write_toc(path: Path, iso: Path, wav: Path) -> None:
    """cdrdao table of contents: data track, 2 s pregap, the picture track."""
    path.write_text(
        "CD_ROM\n\n"
        "TRACK MODE1\n"
        f'DATAFILE "{iso.name}"\n\n'
        "TRACK AUDIO\n"
        "NO COPY\n"
        "PREGAP 00:02:00\n"
        f'FILE "{wav.name}" 0\n',
        encoding="utf-8")


# ── preview ────────────────────────────────────────────────────────────────────

def preview(frame_tones: bytes, geo: CdGeometry, layout: Layout, px: int = 600) -> Image.Image:
    """What the burned side should look like (light falling straight on it)."""
    return preview_units(frame_tones, geo, layout.audio_start * FRAMES_PER_SECTOR, px)


def preview_units(unit_tones: bytes, geo, first_unit: int, px: int = 600,
                  dark=(120, 96, 70), light=(214, 200, 176), blank=(232, 226, 214)) -> Image.Image:
    """Shared by CD and DVD: unit_tones[i] is the tone of spiral unit first_unit + i
    (a CD frame, a DVD sync frame); geo maps units to the disc (radius/frame_at)."""
    img = Image.new("RGB", (px, px), (0, 0, 0))
    put = img.load()
    scale = DISC_MM / px
    c = (px - 1) / 2
    n = len(unit_tones)
    r_in = geo.radius(first_unit)
    for y in range(px):
        for x in range(px):
            dx, dy = (x - c) * scale, (c - y) * scale
            r = math.hypot(dx, dy)
            if r > 59.0 or r < 7.5:
                continue
            if r < 22.0:
                put[x, y] = (205, 210, 214)                         # clamping area
                continue
            if r < r_in:
                put[x, y] = blank
                continue
            f = int(geo.frame_at(r, math.atan2(dy, dx))) - first_unit
            if 0 <= f < n:
                put[x, y] = light if unit_tones[f] else dark
            else:
                put[x, y] = blank
    return img


# ── calibration and tone test ──────────────────────────────────────────────────

def calibration_art(px: int = 1200, spokes: int = 12) -> Image.Image:
    """Straight radial lines and rings every 5 mm. On a disc whose spiral differs from
    the geometry used, the lines come out curved: the curve gives the correction."""
    im = Image.new("L", (px, px), 255)
    d = ImageDraw.Draw(im)
    c = px / 2
    k = px / DISC_MM
    for i in range(spokes):
        a = 2 * math.pi * i / spokes
        w = max(2, int(k * (1.2 if i == 0 else 0.6)))                 # spoke 0 is wider: the reference
        d.line([(c + 24 * k * math.cos(a), c - 24 * k * math.sin(a)),
                (c + 59 * k * math.cos(a), c - 59 * k * math.sin(a))], fill=0, width=w)
    for r in range(30, 60, 5):
        d.ellipse([c - r * k, c - r * k, c + r * k, c + r * k], outline=0, width=max(1, int(0.4 * k)))
    return im.convert("1", dither=Image.Dither.NONE)


def tone_test_wav(path: Path, geo: CdGeometry, layout: Layout,
                  candidates: Sequence[int] = TONE_CANDIDATES) -> list[tuple[float, float, int]]:
    """Bands of each candidate byte from the inside out; returns (r_from, r_to, byte) so
    the app can say which band is which. The darkest and lightest band are the pair."""
    n = layout.audio_frames
    per = n // len(candidates)
    data_len = n * FRAME_BYTES
    bands = []
    first = layout.audio_start * FRAMES_PER_SECTOR
    with open(path, "wb") as fp:
        fp.write(b"RIFF" + struct.pack("<I", 36 + data_len) + b"WAVE")
        fp.write(b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 44100 * 4, 4, 16))
        fp.write(b"data" + struct.pack("<I", data_len))
        for i, b in enumerate(candidates):
            frames = per if i < len(candidates) - 1 else n - per * i
            remaining = frames * FRAME_BYTES
            block = bytes([b]) * (1 << 20)
            while remaining:
                step = min(remaining, len(block))
                fp.write(block[:step])
                remaining -= step
            f_from = first + per * i
            bands.append((round(geo.radius(f_from), 2), round(geo.radius(f_from + frames), 2), b))
    return bands


# ── build ──────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ArtDisc:
    toc: Path
    iso: Path
    wav: Path
    layout: Layout
    preview: Path


def build(iso: Path, art: Image.Image, out_dir: Path, capacity_sectors: int,
          geo: Optional[CdGeometry] = None, dark: int = DEFAULT_DARK, light: int = DEFAULT_LIGHT,
          progress: Optional[ProgressFn] = None) -> ArtDisc:
    """Everything cdrdao needs in out_dir: the ISO (copied next to it), art.wav, disc.toc,
    plus preview.png. `art` should come from prepare()."""
    out_dir.mkdir(parents=True, exist_ok=True)
    geo = geo or CdGeometry.for_capacity(capacity_sectors)
    layout = plan(iso.stat().st_size, capacity_sectors)
    data = out_dir / "data.iso"
    if iso.resolve() != data.resolve():
        data.write_bytes(iso.read_bytes())
    t = tones(art, geo, layout, (lambda x: progress(x * 0.6)) if progress else None)
    preview(t, geo, layout).save(out_dir / "preview.png")
    wav = out_dir / "art.wav"
    write_wav(wav, t, dark, light)
    if progress:
        progress(0.95)
    toc = out_dir / "disc.toc"
    write_toc(toc, data, wav)
    if progress:
        progress(1.0)
    return ArtDisc(toc, data, wav, layout, out_dir / "preview.png")


# ── the drive (Linux: cdrdao) ──────────────────────────────────────────────────

_CAP = re.compile(r"(?:Total|Remaining) Capacity\s*:\s*(\d+):(\d+):(\d+)", re.I)
_BLOCKS = re.compile(r"Total Capacity\s*:.*?\((\d+) blocks", re.I)
_ATIP_OUT = re.compile(r"ATIP start of lead out:\s*(\d+)", re.I)


def parse_capacity(text: str) -> Optional[int]:
    """Sectors on a blank CD-R from `cdrdao disk-info` or `cdrecord -atip` output."""
    m = _ATIP_OUT.search(text)
    if m:
        return int(m.group(1))
    m = _BLOCKS.search(text)
    if m:
        return int(m.group(1))
    caps = _CAP.findall(text)
    if caps:
        mm, ss, ff = (int(x) for x in caps[-1])
        return (mm * 60 + ss) * SECTORS_PER_SECOND + ff
    return None


def disc_capacity(device: str = "/dev/sr0", run=subprocess.run) -> Optional[int]:
    for cmd in (["cdrdao", "disk-info", "--device", device], ["cdrecord", f"dev={device}", "-atip"]):
        try:
            res = run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        cap = parse_capacity((res.stdout or "") + (res.stderr or ""))
        if cap:
            return cap
    return None


def burn_command(toc: Path, device: str = "/dev/sr0", speed: Optional[int] = None) -> list[str]:
    """Disc-at-once, so the tracks sit exactly where the TOC says; ejects when done."""
    cmd = ["cdrdao", "write", "--device", device, "--eject", "-n"]
    if speed:
        cmd += ["--speed", str(int(speed))]
    return cmd + [toc.name]


def burn(toc: Path, device: str = "/dev/sr0", speed: Optional[int] = None,
         on_line: Optional[Callable[[str], None]] = None) -> int:
    proc = subprocess.Popen(burn_command(toc, device, speed), cwd=toc.parent,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    for line in proc.stdout:
        if on_line:
            on_line(line.rstrip())
    return proc.wait()


__all__ = ["CdGeometry", "Layout", "ArtDisc", "plan", "prepare", "tones", "write_wav", "write_toc",
           "preview", "calibration_art", "tone_test_wav", "build", "parse_capacity", "disc_capacity",
           "burn_command", "burn", "DEFAULT_DARK", "DEFAULT_LIGHT", "TONE_CANDIDATES"]
