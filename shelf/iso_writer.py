"""
A small ISO 9660 + Joliet writer for Steam Shelf's own files, that can place the volume at any
sector of the disc. Needed when the picture is added to a game disc that was left open: the new
session must carry the disc's files again, addressed from where the session starts, because
Windows (and Linux when mounting) read the files of the last session.

Only what a Steam Shelf disc holds: a root and one level of folders, small files. ECMA-119 for
the primary tree (level 1 names, 8.3) and Joliet (UCS-2 names) for the real names.
"""
from __future__ import annotations

import struct
import time

SECTOR = 2048


def _both16(v: int) -> bytes:
    return struct.pack("<H", v) + struct.pack(">H", v)


def _both32(v: int) -> bytes:
    return struct.pack("<I", v) + struct.pack(">I", v)


def _rec_date(t) -> bytes:
    return bytes([t.tm_year - 1900, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, 0])


def _vd_date(t) -> bytes:
    return time.strftime("%Y%m%d%H%M%S", t).encode() + b"00" + b"\x00"


def _pad(s: bytes, n: int, fill: bytes = b" ") -> bytes:
    return (s + fill * n)[:n]


def _l1(name: str, is_dir: bool) -> str:
    """ISO 9660 level 1 name: 8.3, upper case, d-characters."""
    keep = lambda x: "".join(c if c.isalnum() or c == "_" else "_" for c in x.upper())
    if is_dir:
        return keep(name)[:8]
    base, _, ext = name.rpartition(".") if "." in name else (name, "", "")
    return f"{keep(base)[:8]}.{keep(ext)[:3]};1"


def _record(name: bytes, lba: int, size: int, is_dir: bool, t, hidden: bool = False) -> bytes:
    n = len(name)
    length = 33 + n + (1 if n % 2 == 0 else 0)
    flags = (0x02 if is_dir else 0) | (0x01 if hidden else 0)
    rec = bytes([length, 0]) + _both32(lba) + _both32(size) + _rec_date(t) + bytes([flags, 0, 0]) + \
        _both16(1) + bytes([n]) + name
    return rec + (b"\x00" if n % 2 == 0 else b"")


def build(files: dict[str, bytes], label: str, start_lba: int = 0, app: str = "STEAM SHELF") -> bytes:
    """The volume as bytes, with every address counted from the disc's sector `start_lba`
    (0 for a plain image). files: {"STEAMSHELF/DISC.JSON": b"…", "AUTORUN.INF": b"…"}."""
    t = time.gmtime()
    dirs = sorted({p.split("/")[0] for p in files if "/" in p})
    root_files = sorted(p for p in files if "/" not in p)
    sub_files = {d: sorted(p.split("/", 1)[1] for p in files if p.startswith(d + "/")) for d in dirs}

    # local sector layout
    PVD, SVD, TERM = 16, 17, 18
    LP, MP, LJ, MJ = 19, 20, 21, 22
    ROOT_P = 23
    DIR_P = {d: 24 + i for i, d in enumerate(dirs)}
    ROOT_J = 24 + len(dirs)
    DIR_J = {d: ROOT_J + 1 + i for i, d in enumerate(dirs)}
    nxt = ROOT_J + 1 + len(dirs)
    data_lba = {}
    for p in sorted(files):
        data_lba[p] = nxt
        nxt += max(1, -(-len(files[p]) // SECTOR))
    total = nxt
    A = lambda local: start_lba + local          # absolute address on the disc

    def directory(joliet: bool, folder: str = "") -> bytes:
        own = A((DIR_J if joliet else DIR_P)[folder]) if folder else A(ROOT_J if joliet else ROOT_P)
        parent = A(ROOT_J if joliet else ROOT_P)
        out = _record(b"\x00", own, SECTOR, True, t) + _record(b"\x01", parent, SECTOR, True, t)
        entries = []
        if not folder:
            for d in dirs:
                nm = d.encode("utf-16-be") if joliet else _l1(d, True).encode()
                entries.append((nm, A((DIR_J if joliet else DIR_P)[d]), SECTOR, True, False))
            names = root_files
        else:
            names = sub_files[folder]
        for f in names:
            full = f"{folder}/{f}" if folder else f
            nm = f.encode("utf-16-be") if joliet else _l1(f, False).encode()      # Joliet: no ";1", like pycdlib
            entries.append((nm, A(data_lba[full]), len(files[full]), False, f.upper() == "PAD.BIN"))
        for nm, lba, size, is_dir, hidden in sorted(entries, key=lambda e: e[0]):
            out += _record(nm, lba, size, is_dir, t, hidden)
        if len(out) > SECTOR:
            raise ValueError("too many files for one directory sector")
        return out.ljust(SECTOR, b"\x00")

    def path_table(joliet: bool, big: bool) -> tuple[bytes, int]:
        fmt32, fmt16 = (">I", ">H") if big else ("<I", "<H")
        out = bytes([1, 0]) + struct.pack(fmt32, A(ROOT_J if joliet else ROOT_P)) + struct.pack(fmt16, 1) + b"\x00\x00"
        for d in dirs:
            nm = d.encode("utf-16-be") if joliet else _l1(d, True).encode()
            out += bytes([len(nm), 0]) + struct.pack(fmt32, A((DIR_J if joliet else DIR_P)[d])) + \
                struct.pack(fmt16, 1) + nm + (b"\x00" if len(nm) % 2 else b"")
        return out.ljust(SECTOR, b"\x00"), len(out)

    def vd(joliet: bool, pt_size: int) -> bytes:
        enc = (lambda s, n: _pad(s.encode("utf-16-be"), n, b"\x00 ")) if joliet else (lambda s, n: _pad(s.encode(), n))
        d = bytearray(SECTOR)
        d[0] = 2 if joliet else 1
        d[1:6] = b"CD001"
        d[6] = 1
        d[8:40] = enc("", 32)
        d[40:72] = enc(label[:16] if joliet else label[:32], 32)
        d[80:88] = _both32(start_lba + total)
        if joliet:
            d[88:91] = b"%/E"
        d[120:124] = _both16(1)
        d[124:128] = _both16(1)
        d[128:132] = _both16(SECTOR)
        d[132:140] = _both32(pt_size)
        d[140:144] = struct.pack("<I", A(LJ if joliet else LP))
        d[148:152] = struct.pack(">I", A(MJ if joliet else MP))
        d[156:190] = _record(b"\x00", A(ROOT_J if joliet else ROOT_P), SECTOR, True, t)
        d[190:318] = enc("", 128)
        d[318:446] = enc("", 128)
        d[446:574] = enc("", 128)
        d[574:702] = enc(app, 128)
        d[702:813] = enc("", 111)
        for off in (813, 830):
            d[off:off + 17] = _vd_date(t)
        for off in (847, 864):
            d[off:off + 17] = b"0" * 16 + b"\x00"
        d[881] = 1
        return bytes(d)

    lp, size_p = path_table(False, False)
    mp, _ = path_table(False, True)
    lj, size_j = path_table(True, False)
    mj, _ = path_table(True, True)
    term = bytearray(SECTOR)
    term[0] = 255
    term[1:6] = b"CD001"
    term[6] = 1

    out = bytearray(total * SECTOR)
    def put(local: int, data: bytes):
        out[local * SECTOR:local * SECTOR + len(data)] = data
    put(PVD, vd(False, size_p))
    put(SVD, vd(True, size_j))
    put(TERM, bytes(term))
    put(LP, lp); put(MP, mp); put(LJ, lj); put(MJ, mj)
    put(ROOT_P, directory(False))
    put(ROOT_J, directory(True))
    for d in dirs:
        put(DIR_P[d], directory(False, d))
        put(DIR_J[d], directory(True, d))
    for p, lba in data_lba.items():
        put(lba, files[p])
    return bytes(out)
