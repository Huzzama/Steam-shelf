"""
Disc art on a DVD (DVD-R / DVD+R / DVD±RW, single layer), from ECMA-267 (DVD-ROM) and
ECMA-359 (DVD-R). Our own method; see discart.py for the idea.

How a DVD differs from a CD:

* The whole disc is one data image (a plain ISO), so any burner writes it: xorrecord on
  Linux, IMAPI on Windows. The small ISO 9660 + Joliet file system with
  STEAMSHELF/DISC.JSON sits at the start (inner ring); the picture fills the rest.
* Every sector's 2048 bytes are XORed with a scrambling sequence before they reach the
  disc (ECMA-267 §17). The sequence is known: a 15-bit shift register, preset from Table 3
  by bits b7..b4 of the sector number. So we write D = tone ⊕ S and the disc carries the
  tone. ID, IED, CPR_MAI, EDC and the PI/PO parity (about 15 % of the bytes) stay as the
  drive makes them: a faint texture, nothing more.
* Where a byte lands (§16, §18–§21): a sector's 2064-byte Data Frame is 12 rows × 172; the
  recording frame adds 10 PI bytes per row and one PO row (13 rows × 182), each row is
  written as 2 sync frames of 91 bytes (32 + 1456 channel bits). The unit we draw with is the
  sync frame: 26 per sector, about 0.2 mm of track.
* Geometry: Data Zone from PSN 030000h at radius 24.0 mm, track pitch 0.74 µm, channel bit
  133.3 nm (single layer). As with CDs, the calibration disc measures what a disc really does.
"""
from __future__ import annotations

import math
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from PIL import Image

from shelf import discart as cd

SECTOR = 2048
SYNC_FRAMES = 26                     # per physical sector (13 rows × 2)
SYNC_FRAME_BITS = 32 + 1456          # SYNC code + 91 bytes × 16 channel bits
ECC_SECTORS = 16
DATA_ZONE_PSN = 0x030000
LEADOUT_MARGIN = 1024                # sectors left unused at the end
DVD_R_SECTORS = 2_298_496            # a 4.7 GB DVD-R; DVD+R is 2,295,104

# Tones are byte values in the *scrambled* domain (what the disc carries). Starting pair
# reported publicly for DVD; the tone test disc picks the pair for your discs.
DEFAULT_DARK = 0xA5
DEFAULT_LIGHT = 0x92
TONE_CANDIDATES = (0x00, 0x11, 0x24, 0x36, 0x49, 0x55, 0x6C, 0x7E, 0x92, 0xA5, 0xB3, 0xC9, 0xDB, 0xE4, 0xF0, 0xFF)

ProgressFn = Callable[[float], None]


# ── scrambler (ECMA-267 §17, Table 3) ──────────────────────────────────────────

PRESETS = (0x0001, 0x5500, 0x0002, 0x2A00, 0x0004, 0x5400, 0x0008, 0x2800,
           0x0010, 0x5000, 0x0020, 0x2001, 0x0040, 0x4002, 0x0080, 0x0005)


def _step(reg: int) -> int:
    """One shift of the 15-bit register r14..r0: shift towards r14, r0 ← r14 ⊕ r10.
    (Figure 19 is an image in the standard; Table 3 pins it down: each odd preset is the
    even one before it shifted once, and only this feedback reproduces all of them.)"""
    return ((reg << 1) | (((reg >> 14) ^ (reg >> 10)) & 1)) & 0x7FFF


def scramble_bytes(preset: int) -> bytes:
    """S0..S2047 for a preset: S0 is r7..r0 as preset, then 8 shifts per byte."""
    reg = preset
    out = bytearray(SECTOR)
    for k in range(SECTOR):
        out[k] = reg & 0xFF
        for _ in range(8):
            reg = _step(reg)
    return bytes(out)


_SCR = [int.from_bytes(scramble_bytes(p), "big") for p in PRESETS]


def preset_for(lsn: int) -> int:
    """Preset number: bits b7..b4 of the sector number (PSN = LSN + 030000h)."""
    return ((lsn + DATA_ZONE_PSN) >> 4) & 0xF


# ── where each main-data byte sits inside its physical sector ──────────────────

def _sync_frame_of_byte() -> bytes:
    """For main-data byte k (0..2047): which of the sector's 26 sync frames carries it.
    Data Frame byte b = k + 12 (after ID 4, IED 2, CPR_MAI 6) is at row b // 172,
    column b % 172; the recording row is 182 wide (172 + 10 PI), split 91 | 91."""
    out = bytearray(SECTOR)
    for k in range(SECTOR):
        b = k + 12
        row, col = divmod(b, 172)
        out[k] = row * 2 + (1 if col >= 91 else 0)
    return bytes(out)


SF_OF_BYTE = _sync_frame_of_byte()


# ── geometry ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DvdGeometry:
    """Spiral of a single-layer DVD, in sync frames from LSN 0."""
    r0_mm: float = 24.0
    pitch_um: float = 0.74
    bit_nm: float = 133.3
    angle0_deg: float = 0.0

    @classmethod
    def for_capacity(cls, sectors: int, r0_mm: float = 24.0, r_end_mm: float = 58.0,
                     pitch_um: float = 0.74) -> "DvdGeometry":
        area = math.pi * (r_end_mm ** 2 - r0_mm ** 2)
        length_mm = area / (pitch_um / 1000.0)
        bit = length_mm / (sectors * SYNC_FRAMES * SYNC_FRAME_BITS) * 1e6
        return cls(r0_mm=r0_mm, pitch_um=pitch_um, bit_nm=bit)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "DvdGeometry":
        return cls(**{k: float(d[k]) for k in ("r0_mm", "pitch_um", "bit_nm", "angle0_deg") if k in d})

    @property
    def _mm_per_frame(self) -> float:                       # one sync frame
        return self.bit_nm * SYNC_FRAME_BITS / 1e6

    radius = cd.CdGeometry.radius
    angle = cd.CdGeometry.angle
    frame_at = cd.CdGeometry.frame_at
    _ab = cd.CdGeometry._ab
    turns = cd.CdGeometry.turns
    unit_at_turns = cd.CdGeometry.unit_at_turns
    unit_at_radius = cd.CdGeometry.unit_at_radius


# ── layout and sectors ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DvdLayout:
    data_sectors: int                # the ISO, rounded up to whole ECC blocks
    art_sectors: int

    @property
    def art_start(self) -> int:
        return self.data_sectors

    @property
    def total(self) -> int:
        return self.data_sectors + self.art_sectors

    @property
    def gigabytes(self) -> float:
        return self.total * SECTOR / 1e9


def plan(iso_bytes: int, capacity_sectors: int, geo: Optional["DvdGeometry"] = None,
         max_mm: Optional[float] = None) -> DvdLayout:
    """`max_mm`: stop drawing at this radius (the outer edge of cheap discs often refuses
    writes); the rest of the disc stays blank and the burn is shorter."""
    data = -(-iso_bytes // SECTOR)
    data = -(-data // ECC_SECTORS) * ECC_SECTORS
    art = capacity_sectors - data - LEADOUT_MARGIN
    if max_mm:
        g = geo or DvdGeometry.for_capacity(capacity_sectors)
        p = g.pitch_um / 1000.0
        units = math.pi * (max_mm ** 2 - g.r0_mm ** 2) / p / g._mm_per_frame
        art = min(art, int(units // SYNC_FRAMES) - data)
    art -= art % ECC_SECTORS
    if art < 10_000:
        raise ValueError("the disc is too small for a picture")
    return DvdLayout(data, art)


def sector_bytes(lsn: int, sf_tones: Sequence[int]) -> bytes:
    """The 2048 bytes to write at `lsn` so that, after scrambling, sync frame j of the
    sector carries the byte sf_tones[j] (26 values; only the first 24 hold main data)."""
    table = bytes(sf_tones[i] if i < len(sf_tones) else 0 for i in range(256))
    want = SF_OF_BYTE.translate(table)
    return (int.from_bytes(want, "big") ^ _SCR[preset_for(lsn)]).to_bytes(SECTOR, "big")


def unscramble_check(lsn: int, data: bytes) -> bytes:
    """What the disc carries for these 2048 bytes (data ⊕ S). Used by the tests."""
    return (int.from_bytes(data, "big") ^ _SCR[preset_for(lsn)]).to_bytes(SECTOR, "big")


def tones(art: Image.Image, geo: DvdGeometry, layout: DvdLayout,
          progress: Optional[ProgressFn] = None) -> bytearray:
    """1 per sync frame where the picture is light (26 per sector)."""
    return cd.trace(art, geo, layout.art_start * SYNC_FRAMES, layout.art_sectors, SYNC_FRAMES, progress)


def write_image(path: Path, iso: Path, layout: DvdLayout, sf_tones: bytes,
                dark: int = DEFAULT_DARK, light: int = DEFAULT_LIGHT,
                progress: Optional[ProgressFn] = None) -> int:
    """The whole disc image: the ISO (zero-padded to whole ECC blocks), then one sector per
    26 tones. Returns its size in bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    head = iso.read_bytes()
    head += b"\0" * (layout.data_sectors * SECTOR - len(head))
    uniform = {}
    with open(path, "wb") as fp:
        fp.write(head)
        buf = []
        for s in range(layout.art_sectors):
            lsn = layout.art_start + s
            t = sf_tones[s * SYNC_FRAMES:(s + 1) * SYNC_FRAMES]
            vals = [light if x else dark for x in t]
            if all(x == t[0] for x in t):                 # most sectors are one tone: cache them
                key = (preset_for(lsn), vals[0])
                sec = uniform.get(key)
                if sec is None:
                    sec = uniform[key] = sector_bytes(lsn, vals)
            else:
                sec = sector_bytes(lsn, vals)
            buf.append(sec)
            if len(buf) == 4096:
                fp.write(b"".join(buf))
                buf.clear()
                if progress:
                    progress(s / layout.art_sectors)
        fp.write(b"".join(buf))
    if progress:
        progress(1.0)
    return layout.total * SECTOR


def preview(sf_tones: bytes, geo: DvdGeometry, layout: DvdLayout, px: int = 600) -> Image.Image:
    return cd.preview_units(sf_tones, geo, layout.art_start * SYNC_FRAMES, px)


def tone_test_image(path: Path, iso: Path, geo: DvdGeometry, layout: DvdLayout,
                    candidates: Sequence[int] = TONE_CANDIDATES) -> list[tuple[float, float, int]]:
    """Bands of each candidate (scrambled-domain) byte from the inside out."""
    per = layout.art_sectors // len(candidates)
    path.parent.mkdir(parents=True, exist_ok=True)
    head = iso.read_bytes()
    head += b"\0" * (layout.data_sectors * SECTOR - len(head))
    bands = []
    with open(path, "wb") as fp:
        fp.write(head)
        for i, b in enumerate(candidates):
            n = per if i < len(candidates) - 1 else layout.art_sectors - per * i
            first = layout.art_start + per * i
            cache = {}
            buf = []
            for s in range(n):
                lsn = first + s
                p = preset_for(lsn)
                sec = cache.get(p)
                if sec is None:
                    sec = cache[p] = sector_bytes(lsn, [b] * SYNC_FRAMES)
                buf.append(sec)
                if len(buf) == 4096:
                    fp.write(b"".join(buf))
                    buf.clear()
            fp.write(b"".join(buf))
            u0 = first * SYNC_FRAMES
            bands.append((round(geo.radius(u0), 2), round(geo.radius(u0 + n * SYNC_FRAMES), 2), b))
    return bands


@dataclass(frozen=True)
class DvdArtDisc:
    image: Path
    layout: DvdLayout
    preview: Path


def build(iso: Path, art: Image.Image, out_dir: Path, capacity_sectors: int,
          geo: Optional[DvdGeometry] = None, dark: int = DEFAULT_DARK, light: int = DEFAULT_LIGHT,
          progress: Optional[ProgressFn] = None, max_mm: Optional[float] = None) -> DvdArtDisc:
    """disc.iso (≈ 4.7 GB) + preview.png in out_dir. `art` should come from discart.prepare()."""
    out_dir.mkdir(parents=True, exist_ok=True)
    geo = geo or DvdGeometry.for_capacity(capacity_sectors)
    layout = plan(iso.stat().st_size, capacity_sectors, geo, max_mm)
    t = tones(art, geo, layout, (lambda x: progress(x * 0.4)) if progress else None)
    preview(t, geo, layout).save(out_dir / "preview.png")
    image = out_dir / "disc.iso"
    write_image(image, iso, layout, t, dark, light, (lambda x: progress(0.4 + x * 0.6)) if progress else None)
    return DvdArtDisc(image, layout, out_dir / "preview.png")


# ── the drive (Linux: xorriso / xorrecord, already needed to burn game discs) ──

_SPACE = re.compile(r"Media space\s*:\s*(\d+)\s*s", re.I)
_FREE = re.compile(r"Free Blocks:\s*(\d+)\s*\*2KB", re.I)
_KIND = re.compile(r"Media current\s*:\s*(.+)", re.I)
_STATUS = re.compile(r"Media status\s*:\s*(.+)", re.I)
_PRODUCT = re.compile(r"Media product\s*:\s*(.+)", re.I)


@dataclass(frozen=True)
class MediaInfo:
    kind: str                        # "DVD-R sequential recording", "CD-R", …
    status: str                      # "is blank", "is written , is closed", …
    sectors: Optional[int]
    product: str = ""                # "CMC MAG. AM3 , CMC Magnetics Corporation": who really made the disc

    @property
    def is_dvd(self) -> bool:
        return "DVD" in self.kind.upper()

    @property
    def is_cd(self) -> bool:
        return self.kind.upper().startswith("CD")

    @property
    def blank(self) -> bool:
        return "blank" in self.status.lower()


def parse_media(text: str) -> MediaInfo:
    kind = (_KIND.search(text) or [None, ""])[1].strip()
    status = (_STATUS.search(text) or [None, ""])[1].strip()
    m = _SPACE.search(text) or _FREE.search(text)
    product = (_PRODUCT.search(text) or [None, ""])[1].strip()
    return MediaInfo(kind, status, int(m.group(1)) if m else None, product)


def media_info(device: str = "/dev/sr0", run=subprocess.run) -> Optional[MediaInfo]:
    try:
        res = run(["xorriso", "-outdev", device, "-toc", "-tell_media_space"],
                  capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        return None
    info = parse_media((res.stdout or "") + (res.stderr or ""))
    return info if info.kind else None


def burn_command(image: Path, device: str = "/dev/sr0", speed: Optional[int] = None,
                 kind: str = "DVD-R") -> list[str]:
    """One track from sector 0, so the picture lands where it was drawn; ejects after.
    DVD-R/-RW: disc-at-once. DVD+R/+RW have no such mode: libburn writes them in one go anyway."""
    cmd = ["xorrecord", f"dev={device}", "-v", "-eject"]
    if "+" not in kind and "RW" not in kind.upper():      # DVD-R: disc-at-once; +R and RW: libburn's own way
        cmd.insert(3, "-dao")
    if speed:
        cmd.append(f"speed={int(speed)}")
    return cmd + [str(image)]


def burn(image: Path, device: str = "/dev/sr0", speed: Optional[int] = None, kind: str = "DVD-R",
         on_line: Optional[Callable[[str], None]] = None) -> int:
    proc = subprocess.Popen(burn_command(image, device, speed, kind),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    for line in proc.stdout:
        if on_line:
            on_line(line.rstrip())
    return proc.wait()
