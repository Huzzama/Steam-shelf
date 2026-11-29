import io

import pycdlib

from shelf import iso_writer
from shelf.disc import DiscTag, disc_files, read_tag_from_image

TAG = DiscTag(store="steam", game_id="1262350", title="SIGNALIS")


def _files():
    f = disc_files(TAG, b"\xff\xd8\xff" + b"j" * 5000, b"ico" * 100)
    f.pop("STEAMSHELF/PAD.BIN", None)
    return f


def test_plain_image_opens_in_pycdlib_and_our_reader():
    data = iso_writer.build(_files(), "SIGNALIS")
    iso = pycdlib.PyCdlib()
    iso.open_fp(io.BytesIO(data))
    out = io.BytesIO()
    iso.get_file_from_iso_fp(out, joliet_path="/STEAMSHELF/DISC.JSON")
    assert b'"1262350"' in out.getvalue()
    names = [c.file_identifier() for c in iso.list_children(iso_path="/")]
    assert b"STEAMSHE" in names and b"AUTORUN.INF;1" in names
    iso.close()
    tag, readable = read_tag_from_image(io.BytesIO(data))
    assert readable and tag.disc_id == TAG.disc_id


def test_volume_placed_later_on_the_disc():
    start = 5000
    vol = iso_writer.build(_files(), "SIGNALIS", start_lba=start)
    disc = bytearray(start * 2048) + vol
    # a multisession reader takes the volume descriptors of the last session:
    disc[16 * 2048:19 * 2048] = vol[16 * 2048:19 * 2048]
    tag, readable = read_tag_from_image(io.BytesIO(bytes(disc)))
    assert readable and tag.title == "SIGNALIS"
    assert int.from_bytes(vol[16 * 2048 + 80:16 * 2048 + 84], "little") == start + len(vol) // 2048
