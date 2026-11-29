"""
Disc art from the terminal, to try it on real discs before the app has a screen for it.
Linux. Blank DVDs (DVD-R/+R, single layer) burn with xorrecord (comes with xorriso, which
Steam Shelf already needs); blank CD-Rs burn with cdrdao (sudo pacman -S cdrdao).

    python tools/discart_cli.py info                      what blank disc is in the drive
    python tools/discart_cli.py tone-test [--burn]        bands of 16 byte values: pick the darkest/lightest
    python tools/discart_cli.py calibrate [--burn]        straight lines and rings: shows how the spiral really runs
    python tools/discart_cli.py game --appid 1259420 --title "Days Gone" --image cover.png [--burn]

The disc type is read from the drive. Without a disc, add --media dvd|cd (and optionally
--sectors) to only build the files. Files go to ~/.local/share/SteamShelf/discart/<media>/<cmd>/
(a DVD image is ~4.7 GB; it is rebuilt each time). Use blank discs: the picture fills the whole
disc (a DVD takes ~15–25 min at 4x, a CD ~10 min at 8x).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config                                   # noqa: E402
from PIL import Image                            # noqa: E402
from shelf import disc, discart, discart_dvd     # noqa: E402

PROFILE = config.DATA_DIR / "discart" / "profile.json"


def _profile(media: str) -> dict:
    try:
        return json.loads(PROFILE.read_text(encoding="utf-8")).get(media, {})
    except (OSError, ValueError, AttributeError):
        return {}


def _detect(device: str) -> tuple[str, int, str]:
    """("dvd" | "cd", sectors, kind) of the blank disc in the drive, or exit with the reason."""
    if not shutil.which("xorriso"):
        sys.exit("xorriso is not installed. Arch/CachyOS: sudo pacman -S libisoburn  (Ubuntu: sudo apt install xorriso)")
    info = discart_dvd.media_info(device)
    if info is None:
        sys.exit(f"Could not read the drive {device}. Is there a disc in it? If your user can't open it: "
                 "sudo usermod -aG optical $USER, then log out and in.")
    print(f"Disc: {info.kind} · {info.status} · {info.sectors or '?'} sectors")
    if "DL" in info.kind.upper() or "DOUBLE" in info.kind.upper():
        sys.exit("Dual-layer DVDs are not supported (yet). Use a single-layer DVD-R or DVD+R.")
    if "BD" in info.kind.upper():
        sys.exit("Blu-ray comes later. For now: a blank DVD or CD-R.")
    if not info.blank:
        sys.exit("The disc is not blank. Disc art needs a new disc (rewritable ones: erase it first).")
    if info.is_dvd:
        return "dvd", info.sectors or discart_dvd.DVD_R_SECTORS, info.kind
    if info.is_cd:
        cap = info.sectors or discart.disc_capacity(device)
        if not cap:
            sys.exit("Could not read the size of the CD.")
        return "cd", cap, info.kind
    sys.exit(f"Unknown disc type: {info.kind}")


def _game_iso(out: Path, appid: str, title: str) -> Path:
    tag = disc.DiscTag(store="steam", game_id=appid, title=title, app=f"Steam Shelf {config.VERSION}")
    return disc.build_iso(tag, out / "game.iso")


def _progress():
    last = [-1]

    def f(x: float) -> None:
        p = int(x * 100)
        if p // 10 != last[0] // 10:
            last[0] = p
            print(f"  {p}%", flush=True)
    return f


def _run(cmd: list[str], cwd: Path) -> int:
    print("\nBurning (do not eject the disc or put the PC to sleep)…\n  " + " ".join(cmd))
    log = cwd / "burn.log"
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    with open(log, "w", encoding="utf-8") as fp:
        fp.write(" ".join(cmd) + "\n")
        for line in proc.stdout:
            print(line.rstrip())
            fp.write(line)
            fp.flush()
    code = proc.wait()
    print("Done." if code == 0 else f"The burner ended with code {code}. Full log: {log}")
    return code


def main() -> int:
    common = argparse.ArgumentParser(add_help=False)          # accepted before or after the command
    common.add_argument("--device", default=argparse.SUPPRESS)
    common.add_argument("--speed", type=int, default=argparse.SUPPRESS, help="burn speed (default: DVD 4, CD 8)")
    common.add_argument("--media", choices=("dvd", "cd"), default=argparse.SUPPRESS,
                        help="build without a disc in the drive")
    common.add_argument("--sectors", type=int, default=argparse.SUPPRESS, help="with --media: disc size in sectors")
    common.add_argument("--max-mm", type=float, default=argparse.SUPPRESS,
                        help="DVD: stop drawing at this radius in mm (default 58 = the whole disc; "
                             "try 54 if the outer edge of your discs fails to write)")
    ap = argparse.ArgumentParser(prog="discart", parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", parents=[common])
    for name in ("tone-test", "calibrate"):
        sub.add_parser(name, parents=[common]).add_argument("--burn", action="store_true")
    g = sub.add_parser("game", parents=[common])
    g.add_argument("--appid", required=True)
    g.add_argument("--title", required=True)
    g.add_argument("--image", required=True, type=Path)
    g.add_argument("--fit", choices=("cover", "contain"), default="cover")
    g.add_argument("--invert", action="store_true")
    g.add_argument("--burn", action="store_true")
    args = ap.parse_args()
    for k, v in (("device", "/dev/sr0"), ("speed", None), ("media", None), ("sectors", None), ("max_mm", None)):
        if not hasattr(args, k):
            setattr(args, k, v)

    if args.media:
        media = args.media
        cap = args.sectors or (discart_dvd.DVD_R_SECTORS if media == "dvd" else 359_849)
        kind = "DVD-R" if media == "dvd" else "CD-R"
        if getattr(args, "burn", False):
            sys.exit("--media is for building without a disc; drop it to burn.")
    else:
        media, cap, kind = _detect(args.device)
    dvd = media == "dvd"
    speed = args.speed or (4 if dvd else 8)
    prof = _profile(media)
    if dvd:
        geo = discart_dvd.DvdGeometry.from_dict(prof["geometry"]) if "geometry" in prof \
            else discart_dvd.DvdGeometry.for_capacity(cap)
        dark, light = prof.get("dark", discart_dvd.DEFAULT_DARK), prof.get("light", discart_dvd.DEFAULT_LIGHT)
    else:
        geo = discart.CdGeometry.from_dict(prof["geometry"]) if "geometry" in prof \
            else discart.CdGeometry.for_capacity(cap)
        dark, light = prof.get("dark", discart.DEFAULT_DARK), prof.get("light", discart.DEFAULT_LIGHT)

    max_mm = args.max_mm or prof.get("max_mm")

    if args.cmd == "info":
        print(f"Ready for disc art on {media.upper()}: {cap} sectors. Geometry: {geo}")
        if not dvd and not shutil.which("cdrdao"):
            print("To burn CDs, install cdrdao: sudo pacman -S cdrdao")
        return 0

    out = config.DATA_DIR / "discart" / media / args.cmd
    out.mkdir(parents=True, exist_ok=True)
    title = {"tone-test": "Tone test", "calibrate": "Calibration"}.get(args.cmd)
    iso = _game_iso(out, "0", title) if title else _game_iso(out, args.appid, args.title)

    if args.cmd == "tone-test":
        if dvd:
            layout = discart_dvd.plan(iso.stat().st_size, cap, geo, max_mm)
            image = out / "disc.iso"
            print("Writing the image (~4.7 GB)…")
            bands = discart_dvd.tone_test_image(image, iso, geo, layout)
        else:
            layout = discart.plan(iso.stat().st_size, cap)
            (out / "data.iso").write_bytes(iso.read_bytes())
            bands = discart.tone_test_wav(out / "art.wav", geo, layout)
            discart.write_toc(out / "disc.toc", out / "data.iso", out / "art.wav")
        print("\nBands from the inside out (radius in mm → byte):")
        for i, (a, b, v) in enumerate(bands, 1):
            print(f"  {i:2d}. {a:5.1f}–{b:5.1f} mm  0x{v:02X} ({v})")
        print(f"\nAfter burning, the darkest and lightest band are your pair. Put them in {PROFILE}:")
        print(f'  {{"{media}": {{"dark": <darkest>, "light": <lightest>}}}}')
    else:
        art = discart.calibration_art() if args.cmd == "calibrate" else \
            discart.prepare(Image.open(args.image), fit=args.fit, invert=args.invert)
        print("Building…")
        if dvd:
            res = discart_dvd.build(iso, art, out, cap, geo, dark, light, _progress(), max_mm)
        else:
            res = discart.build(iso, art, out, cap, geo, dark, light, _progress())
        print(f"\nPreview: {res.preview}")

    cmd = discart_dvd.burn_command(out / "disc.iso", args.device, speed, kind) if dvd \
        else discart.burn_command(out / "disc.toc", args.device, speed)
    print(f"Files: {out}")
    if getattr(args, "burn", False):
        if not dvd and not shutil.which("cdrdao"):
            sys.exit("To burn CDs, install cdrdao: sudo pacman -S cdrdao")
        return 0 if _run(cmd, out) == 0 else 1
    print(f"To burn:  cd '{out}' && {' '.join(cmd)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
