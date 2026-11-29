"""
The Disc art tab: a picture you can see on the burned side of a disc, next to the game.
The work is in shelf.discart_job; this file is the screen.

    DiscArtPage      Design (layer editor, in colour, with an "On disc" view) · Calibrate
    LayerEditor      the disc with your images: drag, wheel to resize, sliders, order
    PhotoDialog      a photo of a test disc: mark the rim, then pick rings / match spokes

What goes in the drive decides what Burn does:
  blank disc                 the game + the picture
  a Steam Shelf disc         it is recognised (and added to this shelf if it was made on
                             another PC); a DVD-R/CD-R can't take a picture any more, so a
                             blank disc gets a new copy with the same disc identity; a
                             rewritable disc is erased and burned again with the picture
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw
from PySide6.QtCore import QPointF, QProcess, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QGraphicsItem,
                               QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView,
                               QListWidget, QListWidgetItem, QPlainTextEdit, QProgressBar, QSlider, QSpinBox,
                               QStackedWidget, QWidget)

import config
from shelf import collection, discart, discart_job as job, discart_presets as presets, host, media, sources
from shelf.collection import ShelfEntry
from shelf.disc import DiscTag
from shelf.i18n import t
from ui.async_bridge import run_async
from ui.components import Button, Card, IconButton, Pill, Segmented, hbox, label, scroll_area, vbox
from ui.theme import C, SP

S = 5.0                              # scene units per mm (the disc is 600 × 600)
DISC = 120.0 * S
ART_PX = 1200                        # the picture as burned: 1200 px = 120 mm
DESIGNS = config.DATA_DIR / "discart" / "designs"
TONE_DARK, TONE_LIGHT = (96, 78, 60), (214, 200, 176)
STEPS = [(job.STAGE_TONES, "tones"), (job.STAGE_SWEEP_A, "sweep_a"), (job.STAGE_SWEEP_B, "sweep_b"),
         (job.STAGE_SWEEP_C, "sweep_c"), (job.STAGE_FINE, "fine")]
SWEEP_STAGE = {"sweep_a": job.STAGE_SWEEP_A, "sweep_b": job.STAGE_SWEEP_B, "sweep_c": job.STAGE_SWEEP_C}


def tag_of(e: ShelfEntry) -> DiscTag:
    return DiscTag(store=e.store, game_id=e.game_id, title=e.title, disc_id=e.disc_id, created=e.created,
                   app=f"Steam Shelf {config.VERSION}")


def _qpix(im: Image.Image) -> QPixmap:
    im = im.convert("RGBA")
    q = QImage(im.tobytes("raw", "RGBA"), im.width, im.height, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(q.copy())


def tone_colours(n: int) -> list[tuple[int, int, int]]:
    return [tuple(round(TONE_DARK[c] + (TONE_LIGHT[c] - TONE_DARK[c]) * i / (n - 1)) for c in range(3))
            for i in range(n)]


def on_disc_image(composite: Image.Image, levels: int, r_from: float, r_to: float) -> Image.Image:
    """What the burned side should look like: the picture in `levels` tones, only inside the
    drawn ring. Shown smaller than burned, so the fine dither reads as shades, like on the disc."""
    lv = discart.prepare_levels(composite, levels, ART_PX)
    pal = []
    for rgb in tone_colours(levels):
        pal += list(rgb)
    p = Image.frombytes("P", lv.size, lv.tobytes())
    p.putpalette(pal + [0, 0, 0] * (256 - levels))
    rgba = p.convert("RGBA")
    mask = Image.new("L", lv.size, 0)
    d = ImageDraw.Draw(mask)
    k = ART_PX / 120.0
    c = ART_PX / 2
    d.ellipse([c - r_to * k, c - r_to * k, c + r_to * k, c + r_to * k], fill=255)
    d.ellipse([c - r_from * k, c - r_from * k, c + r_from * k, c + r_from * k], fill=0)
    out = Image.new("RGBA", lv.size, (0, 0, 0, 0))
    out.paste(rgba, mask=mask)
    return out


# ── the layer editor ───────────────────────────────────────────────────────────

class LayerItem(QGraphicsPixmapItem):
    def __init__(self, path: Path, name: str, pm: QPixmap):
        super().__init__(pm)
        self.path, self.name = path, name
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable |
                      QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.setTransformOriginPoint(pm.width() / 2, pm.height() / 2)
        self.setCursor(Qt.CursorShape.SizeAllCursor)

    def center_on(self, x: float, y: float):
        self.setPos(x - self.pixmap().width() / 2, y - self.pixmap().height() / 2)

    def center(self) -> tuple[float, float]:
        return self.pos().x() + self.pixmap().width() / 2, self.pos().y() + self.pixmap().height() / 2

    def to_dict(self) -> dict:
        cx, cy = self.center()
        return {"path": str(self.path), "name": self.name, "cx": cx / S, "cy": cy / S, "scale": self.scale(),
                "rotation": self.rotation(), "opacity": self.opacity(), "visible": self.isVisible()}

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene():
            for v in self.scene().views():
                if isinstance(v, LayerEditor):
                    v.changed.emit()
        return super().itemChange(change, value)


class Guides(QGraphicsItem):
    """Darkens what will not be drawn (outside the ring, the hub) and outlines the ring."""

    def __init__(self):
        super().__init__()
        self.r_from, self.r_to = 24.0, 58.0
        self.setZValue(1000)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def boundingRect(self) -> QRectF:
        return QRectF(-3000, -3000, DISC + 6000, DISC + 6000)       # covers whatever sticks out of the disc

    def paint(self, p: QPainter, _opt, _w=None):
        c = DISC / 2
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.OddEvenFill)
        path.addRect(self.boundingRect())
        path.addEllipse(QPointF(c, c), self.r_to * S, self.r_to * S)
        path.addEllipse(QPointF(c, c), self.r_from * S, self.r_from * S)
        p.fillPath(path, QColor(15, 15, 18, 225))
        p.setPen(QPen(QColor(C["text_dim"]), 1.2, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for r in (self.r_from, self.r_to):
            p.drawEllipse(QPointF(c, c), r * S, r * S)
        p.setPen(QPen(QColor(C["border_strong"]), 1))
        p.drawEllipse(QPointF(c, c), 60 * S, 60 * S)
        p.setBrush(QColor(C["surface_3"]))
        p.drawEllipse(QPointF(c, c), 7.5 * S, 7.5 * S)


class LayerEditor(QGraphicsView):
    changed = Signal()
    selected = Signal(object)          # LayerItem or None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene_ = QGraphicsScene(-40, -40, DISC + 80, DISC + 80, self)
        self.setScene(self.scene_)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QBrush(QColor(C["surface"])))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumSize(380, 380)
        self.bg = QGraphicsRectItem(0, 0, DISC, DISC)
        self.bg.setZValue(-1000)
        self.bg.setPen(QPen(Qt.PenStyle.NoPen))
        self.scene_.addItem(self.bg)
        self.set_background("dark")
        self.guides = Guides()
        self.scene_.addItem(self.guides)
        self.disc_view = QGraphicsPixmapItem()
        self.disc_view.setZValue(900)
        self.disc_view.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.disc_view.setScale(DISC / ART_PX)
        self.disc_view.hide()
        self.scene_.addItem(self.disc_view)
        self.layers: list[LayerItem] = []
        self.scene_.selectionChanged.connect(self._sel)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fitInView(self.scene_.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def showEvent(self, e):
        super().showEvent(e)
        self.fitInView(self.scene_.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def wheelEvent(self, e):
        item = self.current()
        if item is None or self.disc_view.isVisible():
            return
        steps = e.angleDelta().y() / 120
        item.setScale(max(0.02, min(20.0, item.scale() * (1.06 ** steps))))
        self.changed.emit()
        self.selected.emit(item)

    def _sel(self):
        self.selected.emit(self.current())

    def current(self) -> Optional[LayerItem]:
        items = [i for i in self.scene_.selectedItems() if isinstance(i, LayerItem)]
        return items[0] if items else None

    def set_ring(self, r_from: float, r_to: float):
        self.guides.r_from, self.guides.r_to = r_from, r_to
        self.guides.update()

    def set_background(self, which: str):
        self.background = which
        self.bg.setBrush(QColor(255, 255, 255) if which == "light" else QColor(0, 0, 0))
        self.changed.emit()

    def add_layer(self, path: Path, name: str, fill: bool = False, state: Optional[dict] = None) -> Optional[LayerItem]:
        pm = QPixmap(str(path))
        if pm.isNull():
            return None
        item = LayerItem(path, name, pm)
        self.scene_.addItem(item)
        self.layers.append(item)
        if state:
            item.setScale(float(state.get("scale", 1.0)))
            item.setRotation(float(state.get("rotation", 0.0)))
            item.setOpacity(float(state.get("opacity", 1.0)))
            item.setVisible(bool(state.get("visible", True)))
            item.center_on(float(state.get("cx", 60.0)) * S, float(state.get("cy", 60.0)) * S)
        else:
            k = (max if fill else min)(DISC / pm.width(), DISC / pm.height())
            item.setScale(k if fill else k * 0.6)
            item.center_on(DISC / 2, DISC / 2)
        self._restack()
        item.setSelected(True)
        self.changed.emit()
        return item

    def remove(self, item: LayerItem):
        if item in self.layers:
            self.layers.remove(item)
            self.scene_.removeItem(item)
            self._restack()
            self.changed.emit()

    def move(self, item: LayerItem, delta: int):
        i = self.layers.index(item)
        j = max(0, min(len(self.layers) - 1, i + delta))
        self.layers.insert(j, self.layers.pop(i))
        self._restack()
        self.changed.emit()

    def clear(self):
        for it in list(self.layers):
            self.scene_.removeItem(it)
        self.layers = []
        self.changed.emit()

    def _restack(self):
        for z, it in enumerate(self.layers):
            it.setZValue(z)

    def composite(self) -> Image.Image:
        """The disc as composed (no guides), as a 1200 × 1200 grayscale picture."""
        was = self.guides.isVisible(), self.disc_view.isVisible()
        self.guides.hide()
        self.disc_view.hide()
        sel = self.scene_.selectedItems()
        for i in sel:
            i.setSelected(False)
        img = QImage(ART_PX, ART_PX, QImage.Format.Format_RGB32)
        img.fill(QColor(0, 0, 0))
        p = QPainter(img)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.scene_.render(p, QRectF(0, 0, ART_PX, ART_PX), QRectF(0, 0, DISC, DISC))
        p.end()
        for i in sel:
            i.setSelected(True)
        self.guides.setVisible(was[0])
        self.disc_view.setVisible(was[1])
        g = img.convertToFormat(QImage.Format.Format_Grayscale8)
        raw = bytes(g.constBits())
        bpl = g.bytesPerLine()
        rows = b"".join(raw[y * bpl:y * bpl + ART_PX] for y in range(ART_PX))
        return Image.frombytes("L", (ART_PX, ART_PX), rows)

    def show_disc(self, pm: Optional[QPixmap]):
        if pm is None:
            self.disc_view.hide()
            return
        self.disc_view.setPixmap(pm)
        self.disc_view.show()

    def to_design(self) -> dict:
        return {"background": self.background, "layers": [it.to_dict() for it in self.layers]}

    def load_design(self, d: dict):
        self.clear()
        self.set_background(d.get("background", "dark"))
        for st in d.get("layers", []):
            p = Path(st.get("path", ""))
            if p.is_file():
                self.add_layer(p, st.get("name") or p.name, state=st)
        for it in self.layers:
            it.setSelected(False)


# ── the page ───────────────────────────────────────────────────────────────────

class DiscArtPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.drive: Optional[job.Drive] = None
        self.disc_tag: Optional[DiscTag] = None       # the Steam Shelf disc in the drive, if any
        self.profile: Optional[job.Profile] = None
        self.entry: Optional[ShelfEntry] = None
        self.proc: Optional[QProcess] = None
        self.log_text = ""
        self.burning = False
        self._loading = False
        self._save_timer = QTimer(self, singleShot=True, interval=600, timeout=self._save_design)
        self._disc_timer = QTimer(self, singleShot=True, interval=350, timeout=self._render_disc_view)

        lay = vbox(self, (0, 0, 0, 0), SP["md"])
        top = hbox(spacing=SP["md"])
        self.mode = Segmented([("design", t("art.mode_design")), ("calibrate", t("art.mode_calibrate"))], "design")
        self.mode.changed.connect(lambda k: self.pages.setCurrentIndex(0 if k == "design" else 1))
        top.addWidget(self.mode)
        top.addStretch(1)
        self.drive_title = label(t("art.drive_reading"), "body")
        top.addWidget(self.drive_title)
        self.drive_pill = Pill("", "neutral")
        top.addWidget(self.drive_pill)
        top.addWidget(Button(t("art.refresh"), "ghost", "refresh-cw", on_click=self.read_drive))
        lay.addLayout(top)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._design_page())
        self.pages.addWidget(scroll_area(self._calibrate_page()))
        lay.addWidget(self.pages, 1)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.hide()
        lay.addWidget(self.progress)
        foot = hbox(spacing=SP["sm"])
        self.status = label("", "muted", wrap=True)
        foot.addWidget(self.status, 1)
        self.btn_log = Button(t("art.show_log"), "link", on_click=lambda: self.log.setVisible(not self.log.isVisible()))
        self.btn_log.hide()
        foot.addWidget(self.btn_log)
        self.btn_cancel = Button(t("art.cancel"), "ghost", "x", on_click=self._cancel)
        self.btn_cancel.hide()
        foot.addWidget(self.btn_cancel)
        lay.addLayout(foot)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(130)
        self.log.hide()
        lay.addWidget(self.log)
        self._read_once = False

    # ── design page ──────────────────────────────────────────────────────────
    def _design_page(self) -> QWidget:
        w = QWidget()
        row = hbox(w, spacing=SP["lg"])
        left = vbox(spacing=SP["sm"])
        self.editor = LayerEditor()
        self.editor.changed.connect(self._design_changed)
        self.editor.selected.connect(self._selected)
        left.addWidget(self.editor, 1)
        vrow = hbox(spacing=SP["sm"])
        self.view = Segmented([("color", t("art.view_color")), ("disc", t("art.view_disc"))], "color")
        self.view.changed.connect(self._view_changed)
        vrow.addWidget(self.view)
        self.view_note = label(t("art.view_color_note"), "muted", wrap=True)
        vrow.addWidget(self.view_note, 1)
        left.addLayout(vrow)
        row.addLayout(left, 1)

        side = vbox(spacing=SP["md"])
        holder = QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(360)
        # the game + what is in the drive
        gcard = Card(padding=SP["md"], spacing=SP["sm"])
        gcard.body.addWidget(label(t("art.game"), "eyebrow"))
        self.game = QComboBox()
        self.game.currentIndexChanged.connect(self._game_changed)
        gcard.body.addWidget(self.game)
        self.situation = label("", "muted", wrap=True)
        gcard.body.addWidget(self.situation)
        side.addWidget(gcard)
        # layers
        lcard = Card(padding=SP["md"], spacing=SP["sm"])
        lhead = hbox(spacing=SP["xs"])
        lhead.addWidget(label(t("art.layers"), "eyebrow"), 1)
        lhead.addWidget(IconButton("image", t("art.add_cover"), 15, on_click=self.add_cover))
        lhead.addWidget(IconButton("plus", t("art.add_image"), 15, on_click=self.add_image))
        lhead.addWidget(IconButton("chevron-up", t("art.layer_up"), 15, on_click=lambda: self._move(1)))
        lhead.addWidget(IconButton("chevron-down", t("art.layer_down"), 15, on_click=lambda: self._move(-1)))
        lhead.addWidget(IconButton("trash", t("art.layer_remove"), 15, on_click=self._remove))
        lcard.body.addLayout(lhead)
        self.layer_list = QListWidget()
        self.layer_list.setFixedHeight(104)
        self.layer_list.currentRowChanged.connect(self._list_pick)
        self.layer_list.itemChanged.connect(self._list_toggle)
        lcard.body.addWidget(self.layer_list)
        self.sliders = {}
        for key, lo, hi in (("size", 2, 800), ("rotate", -180, 180), ("opacity", 0, 100)):
            r = hbox(spacing=SP["sm"])
            r.addWidget(label(t(f"art.layer_{key}"), "muted"))
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.valueChanged.connect(lambda v, k=key: self._slider(k, v))
            r.addWidget(sl, 1)
            lcard.body.addLayout(r)
            self.sliders[key] = sl
        brow = hbox(spacing=SP["sm"])
        brow.addWidget(label(t("art.background"), "muted"), 1)
        self.bg = Segmented([("dark", t("art.bg_dark")), ("light", t("art.bg_light"))], "dark")
        self.bg.changed.connect(self.editor.set_background)
        brow.addWidget(self.bg)
        lcard.body.addLayout(brow)
        lcard.body.addWidget(label(t("art.layers_help"), "muted", wrap=True))
        side.addWidget(lcard)
        # burn
        bcard = Card(padding=SP["md"], spacing=SP["sm"])
        bcard.body.addWidget(label(t("art.disc_type"), "eyebrow"))
        self.preset = QComboBox()
        self.preset.setToolTip(t("art.disc_type_tip"))
        self.preset.currentIndexChanged.connect(self._preset_changed)
        bcard.body.addWidget(self.preset)
        r = hbox(spacing=SP["sm"])
        r.addWidget(label(t("art.edge"), "muted"), 1)
        self.edge = QDoubleSpinBox()
        self.edge.setRange(40.0, 58.0)
        self.edge.setSingleStep(0.5)
        self.edge.setDecimals(1)
        self.edge.setSuffix(" mm")
        self.edge.setValue(58.0)
        self.edge.setToolTip(t("art.edge_tip"))
        self.edge.valueChanged.connect(self._edge_changed)
        r.addWidget(self.edge)
        bcard.body.addLayout(r)
        r = hbox(spacing=SP["sm"])
        r.addWidget(label(t("art.speed"), "muted"), 1)
        self.speed = QComboBox()
        for v in (2, 4, 8):
            self.speed.addItem(f"{v}x", v)
        r.addWidget(self.speed)
        bcard.body.addLayout(r)
        self.cal_warning = label("", "muted", wrap=True)
        bcard.body.addWidget(self.cal_warning)
        self.btn_burn = Button(t("art.burn"), "primary", "disc-3", on_click=self.burn_picture)
        bcard.body.addWidget(self.btn_burn)
        side.addWidget(bcard)
        side.addStretch(1)
        row.addWidget(scroll_area(holder))
        return w

    # ── calibrate page ───────────────────────────────────────────────────────
    def _calibrate_page(self) -> QWidget:
        w = QWidget()
        lay = vbox(w, (0, 0, SP["sm"], 0), SP["md"])
        lay.addWidget(label(t("art.cal_help"), "muted", wrap=True))
        self.cal_profile = label("", "body", wrap=True)
        lay.addWidget(self.cal_profile)
        self.step_cards = {}
        for stage, key in STEPS:
            card = Card(padding=SP["md"], spacing=SP["xs"])
            top = hbox(spacing=SP["sm"])
            top.addWidget(label(t(f"art.step_{key}"), "body", weight=600), 1)
            pill = Pill("", "neutral")
            top.addWidget(pill)
            card.body.addLayout(top)
            card.body.addWidget(label(t(f"art.step_{key}_help"), "muted", wrap=True))
            row = hbox(spacing=SP["sm"])
            b_burn = Button(t("art.step_burn"), "default", "disc-3", on_click=lambda _=False, k=key: self.burn_test(k))
            row.addWidget(b_burn)
            if key == "tones":
                self.ring_spins = []
                for name, lo in (("darkest", 1), ("dark", 0), ("light", 0), ("lightest", 1)):
                    row.addWidget(label(t(f"art.ring_{name}"), "muted"))
                    sp = QSpinBox()
                    sp.setRange(lo, 16)
                    sp.setSpecialValueText("–" if lo == 0 else "")
                    row.addWidget(sp)
                    self.ring_spins.append(sp)
                b_measure = Button(t("art.save"), "primary", "check", on_click=self.save_tones)
            else:
                b_measure = Button(t("art.step_photo"), "primary", "crosshair",
                                   on_click=lambda _=False, k=key: self.measure(k))
            row.addStretch(1)
            row.addWidget(b_measure)
            card.body.addLayout(row)
            lay.addWidget(card)
            self.step_cards[key] = (stage, card, pill, b_burn, b_measure)
        rrow = hbox(spacing=SP["sm"])
        rrow.addStretch(1)
        rrow.addWidget(Button(t("art.reset"), "link", "trash", on_click=self.reset_profile))
        lay.addLayout(rrow)
        lay.addStretch(1)
        return w

    # ── when the tab opens ───────────────────────────────────────────────────
    def activate(self):
        self.reload_games()
        if not self._read_once:
            self._read_once = True
            self.read_drive()

    def reload_games(self, select_disc_id: str = ""):
        keep = select_disc_id or (self.entry.disc_id if self.entry else "")
        self._loading = True
        self.game.clear()
        entries = sorted(collection.load(), key=lambda e: e.title.lower())
        for e in entries:
            self.game.addItem(e.title, e.disc_id)
        self._loading = False
        idx = self.game.findData(keep) if keep else (0 if entries else -1)
        if idx < 0 and entries:
            idx = 0
        if idx >= 0:
            self.game.setCurrentIndex(idx)
            self._game_changed(idx)
        else:
            self.entry = None
            self._situation()

    def select_disc(self, disc_id: str):
        self.reload_games(disc_id)

    # ── the drive ────────────────────────────────────────────────────────────
    def read_drive(self):
        drives = host.optical_drives()
        if not drives:
            self._drive_done((job.Drive("", "", "", False, None, "", "no_drive"), None))
            return
        self.drive_title.setText(t("art.drive_reading"))
        self.drive_pill.setText("…")
        self.drive_pill.set_tone("neutral")

        def work():
            d = job.read_drive(drives[0])
            tag = None
            if not d.blank and d.problem in ("not_blank", ""):
                try:
                    tag, _ = sources.read(drives[0])
                except Exception:                  # noqa: BLE001 — a bad tag: just not ours
                    tag = None
            return d, tag
        run_async(self, work, self._drive_done)

    def _drive_done(self, res):
        if isinstance(res, Exception):
            res = (job.Drive("", "", "", False, None, "", "unknown"), None)
        d, tag = res
        self.drive, self.disc_tag = d, tag
        if tag is not None:
            self.drive_title.setText(t("art.drive_has", title=tag.title))
            if collection.adopt(tag, d.device):
                self.win.refresh()
                self.win.toasts.show(t("art.adopted", title=tag.title), "success", 7000)
            self.reload_games(tag.disc_id)
        elif d.media and d.blank:
            self.drive_title.setText(f"{d.kind or d.media.upper()} · {(d.sectors or 0) * 2048 / 1e9:.1f} GB")
        else:
            self.drive_title.setText(t("art.no_disc_title") if not d.media else (d.kind or d.media.upper()))
        self.profile = job.load_profile(d) if d.media else (self.profile or job.last_profile())
        if d.media and not self.profile.geometry:              # start from the measured preset that fits
            pre = presets.suggest(d.media, d.kind, d.product, d.sectors)
            self.profile.geometry, self.profile.preset = pre.geometry().to_dict(), pre.id
            self._save_profile(f"preset {pre.id}")
        self._fill_presets()
        if self.profile:
            if self.profile.max_mm:
                self.edge.blockSignals(True)
                self.edge.setValue(float(self.profile.max_mm))
                self.edge.blockSignals(False)
        ok = self._burn_mode() is not None
        self.drive_pill.setText(t("art.ready") if ok else t("art.not_ready"))
        self.drive_pill.set_tone("green" if ok else "gold")
        self._refresh_steps()
        self._update_ring()
        self._situation()

    def _burn_mode(self) -> Optional[str]:
        """'blank' | 'erase' (a rewritable disc to wipe) | None (can't burn now)."""
        d = self.drive
        if not d or not d.media:
            return None
        if d.blank and not d.problem:
            return "blank"
        if d.appendable and d.nwa and d.media == "dvd" and not d.problem and self.disc_tag is not None:
            return "append"                        # an open game disc: the picture goes around the game
        if d.problem == "not_blank" and d.rewritable and d.media == "dvd":
            return "erase"
        return None

    def _situation(self):
        d, e = self.drive, self.entry
        mode = self._burn_mode()
        if d is None:
            text = t("art.drive_reading")
        elif self.disc_tag is not None and mode == "append":
            text = t("art.sit_append", title=self.disc_tag.title)
        elif self.disc_tag is not None and mode == "erase":
            text = t("art.sit_rewrite", title=self.disc_tag.title)
        elif self.disc_tag is not None:
            text = t("art.sit_written", title=self.disc_tag.title)
        elif mode == "blank":
            text = t("art.sit_blank", title=e.title) if e else t("art.sit_pick")
        elif mode == "erase":
            text = t("art.sit_erase_other")
        else:
            text = t(f"art.problem_{d.problem or 'no_disc'}")
        self.situation.setText(text)
        self.btn_burn.setEnabled(bool(e) and not self.burning)

    # ── game + design ────────────────────────────────────────────────────────
    def _game_changed(self, idx: int):
        if self._loading or idx < 0:
            return
        self.entry = collection.find(self.game.itemData(idx))
        self._load_design()
        self._situation()

    def _design_file(self) -> Optional[Path]:
        return DESIGNS / f"{self.entry.store}_{self.entry.game_id}.json" if self.entry else None

    def _load_design(self):
        self._loading = True
        f = self._design_file()
        data = None
        if f and f.is_file():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
        if data:
            self.editor.load_design(data)
            self.bg.set_current(self.editor.background, emit=False)
        else:
            self.editor.clear()
            self.editor.set_background("dark")
            self.bg.set_current("dark", emit=False)
            if self.entry:
                self.add_cover(select=False)
        self._loading = False
        self._sync_list()
        self._design_changed()

    def _save_design(self):
        f = self._design_file()
        if not f:
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(self.editor.to_design(), indent=1), encoding="utf-8")

    def _design_changed(self):
        if self._loading:
            return
        self._save_timer.start()
        if self.view.current() == "disc":
            self._disc_timer.start()

    def add_cover(self, select: bool = True):
        if not self.entry:
            return
        p = media.cover_path(self.entry.store, self.entry.game_id)
        if p.is_file():
            self.editor.add_layer(p, t("art.cover_layer"), fill=True)
            self._sync_list()
            return
        e = self.entry

        def got(res):
            if isinstance(res, Path) and self.entry is e:
                self.editor.add_layer(res, t("art.cover_layer"), fill=True)
                self._sync_list()
        run_async(self, lambda: media.fetch_cover(e.store, e.game_id), got)

    def add_image(self):
        f, _ = QFileDialog.getOpenFileName(self, t("art.add_image"), str(Path.home()),
                                           "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if not f:
            return
        # keep a copy: the design must still open if the original moves
        src = Path(f)
        dst = DESIGNS / "images" / f"{abs(hash((str(src), src.stat().st_size))) % 10**12}{src.suffix.lower()}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if not dst.is_file():
                dst.write_bytes(src.read_bytes())
        except OSError:
            dst = src
        if self.editor.add_layer(dst, src.name) is None:
            self.win.toasts.show(t("art.bad_image"), "warning")
        self._sync_list()

    def _sync_list(self):
        self.layer_list.blockSignals(True)
        self.layer_list.clear()
        cur = self.editor.current()
        for it in reversed(self.editor.layers):            # top layer first, like image editors
            li = QListWidgetItem(it.name)
            li.setFlags(li.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            li.setCheckState(Qt.CheckState.Checked if it.isVisible() else Qt.CheckState.Unchecked)
            self.layer_list.addItem(li)
            if it is cur:
                self.layer_list.setCurrentItem(li)
        self.layer_list.blockSignals(False)
        self._selected(cur)

    def _item_at_row(self, row: int) -> Optional[LayerItem]:
        n = len(self.editor.layers)
        return self.editor.layers[n - 1 - row] if 0 <= row < n else None

    def _list_pick(self, row: int):
        it = self._item_at_row(row)
        if it:
            self.editor.scene_.clearSelection()
            it.setSelected(True)

    def _list_toggle(self, li: QListWidgetItem):
        it = self._item_at_row(self.layer_list.row(li))
        if it:
            it.setVisible(li.checkState() == Qt.CheckState.Checked)
            self._design_changed()

    def _selected(self, item):
        for k, sl in self.sliders.items():
            sl.blockSignals(True)
            sl.setEnabled(item is not None)
            if item is not None:
                sl.setValue(int(item.scale() * 100) if k == "size" else int(item.rotation()) if k == "rotate"
                            else int(item.opacity() * 100))
            sl.blockSignals(False)
        if item is not None:
            n = len(self.editor.layers)
            row = n - 1 - self.editor.layers.index(item)
            if self.layer_list.currentRow() != row:
                self.layer_list.blockSignals(True)
                self.layer_list.setCurrentRow(row)
                self.layer_list.blockSignals(False)

    def _slider(self, key: str, v: int):
        it = self.editor.current()
        if not it:
            return
        if key == "size":
            it.setScale(v / 100)
        elif key == "rotate":
            it.setRotation(v)
        else:
            it.setOpacity(v / 100)
        self._design_changed()

    def _move(self, delta: int):
        it = self.editor.current()
        if it:
            self.editor.move(it, delta)
            self._sync_list()

    def _remove(self):
        it = self.editor.current()
        if it:
            self.editor.remove(it)
            self._sync_list()

    def _view_changed(self, key: str):
        if key == "disc":
            self.view_note.setText(t("art.view_disc_note", n=len(self._tones())))
            self._render_disc_view()
        else:
            self.view_note.setText(t("art.view_color_note"))
            self.editor.show_disc(None)

    def _render_disc_view(self):
        if self.view.current() != "disc":
            return
        r0, r1 = self._ring()
        img = on_disc_image(self.editor.composite(), len(self._tones()), r0, r1)
        self.editor.show_disc(_qpix(img))

    def _tones(self) -> list[int]:
        if self.profile:
            return self.profile.tone_bytes()
        return list(job.default_tones(self.drive.media if self.drive and self.drive.media else "dvd"))

    def _fill_presets(self):
        p = self.profile
        self.preset.blockSignals(True)
        self.preset.clear()
        media = p.media if p else "dvd"
        for pre in presets.for_media(media):
            self.preset.addItem(pre.label + (f"  ·  {t('art.measured_by', who=pre.credit)}" if pre.credit else ""), pre.id)
        if p and p.preset:
            i = self.preset.findData(p.preset)
            if i >= 0:
                self.preset.setCurrentIndex(i)
        if p and p.stage >= job.STAGE_SWEEP_A:
            self.preset.insertItem(0, t("art.own_calibration"), "")
            self.preset.setCurrentIndex(0)
        self.preset.blockSignals(False)

    def _preset_changed(self, idx: int):
        pid = self.preset.itemData(idx)
        if not self.profile or not pid:
            return
        pre = presets.by_id(pid)
        self.profile.geometry, self.profile.preset = pre.geometry().to_dict(), pre.id
        self.profile.stage = min(self.profile.stage, job.STAGE_TONES)       # the measured spiral replaces sweeps
        self._save_profile(f"preset {pre.id}")
        self._fill_presets()
        self._refresh_steps()
        self._update_ring()

    # ── ring / profile ───────────────────────────────────────────────────────
    def _max_mm(self) -> Optional[float]:
        v = self.edge.value()
        return None if v >= 58.0 else float(v)

    def _ring(self) -> tuple[float, float]:
        d = self.drive
        if d and d.media and d.sectors:
            geo = self.profile.geo(d.sectors) if self.profile else job.default_geo(d.media, d.sectors)
            start = int(d.nwa) if self._burn_mode() == "append" else 0
            try:
                plan = job.make_plan(d.media, 2_400_256 if not start else 60_000, d.sectors, geo, self._max_mm(),
                                     start_lsn=start)
                return plan.r_first, plan.r_last
            except ValueError:
                pass
        return 24.2, self._max_mm() or 58.0

    def _update_ring(self):
        self.editor.set_ring(*self._ring())
        if self.view.current() == "disc":
            self._disc_timer.start()

    def _edge_changed(self, v: float):
        if self.profile:
            self.profile.max_mm = None if v >= 58.0 else float(v)
            self._save_profile("")
        self._update_ring()

    def _refresh_steps(self):
        p = self.profile
        stage = p.stage if p else job.STAGE_NONE
        pre = presets.by_id(p.preset) if p and p.preset else None
        self.cal_profile.setText((t("art.profile_line", maker=p.product or p.key,
                                    done=sum(1 for s, _ in STEPS if stage >= s), total=len(STEPS))
                                  + (f"  ·  {t('art.from_preset', disc=pre.label)}" if pre else ""))
                                 if p else t("art.profile_none"))
        for s, key in STEPS:
            _, card, pill, b_burn, b_measure = self.step_cards[key]
            done = stage >= s
            nxt = stage == s - 1
            pill.setText(t("art.done") if done else t("art.next") if nxt else t("art.later"))
            pill.set_tone("green" if done else "accent" if nxt else "neutral")
            b_burn.setEnabled(bool(p) and not self.burning)        # every step is optional, in any order
            b_measure.setEnabled(bool(p))
        if p:
            cands = job.candidates_for(p.media)
            tb = p.tone_bytes()
            picks = [tb[0], tb[1] if len(tb) == 4 else None, tb[-2] if len(tb) >= 3 else None, tb[-1]]
            if len(tb) == 3:
                picks = [tb[0], tb[1], None, tb[2]]
            for sp, b in zip(self.ring_spins, picks):
                sp.setValue(cands.index(b) + 1 if b in cands else sp.minimum())
        calibrated = bool(p) and stage >= job.STAGE_FINE
        pre = presets.by_id(p.preset) if p else None
        if calibrated:
            self.cal_warning.setText("")
        elif pre and pre.id not in ("dvd-standard", "cd-80"):
            self.cal_warning.setText(t("art.using_preset", disc=pre.label))
        else:
            self.cal_warning.setText(t("art.not_calibrated"))

    def _pending_for(self, key: str) -> Optional[dict]:
        if not self.profile:
            return None
        pend = job._all().get(self.profile.key, {}).get("pending") or {}
        return pend if pend.get("step") == key else None

    def _write_all(self, allp: dict):
        job.PROFILES.parent.mkdir(parents=True, exist_ok=True)
        tmp = job.PROFILES.with_suffix(".tmp")
        tmp.write_text(json.dumps(allp, indent=2), encoding="utf-8")
        tmp.replace(job.PROFILES)

    def _set_pending(self, key: str, data: dict):
        allp = job._all()
        d = dict(allp.get(self.profile.key) or {})
        d.update(self.profile.to_dict())
        d["pending"] = dict(data, step=key)
        allp[self.profile.key] = d
        self._write_all(allp)

    def _save_profile(self, note: str):
        pend = job._all().get(self.profile.key, {}).get("pending")
        job.save_profile(self.profile, note)
        if pend:
            allp = job._all()
            allp[self.profile.key]["pending"] = pend
            self._write_all(allp)

    def reset_profile(self):
        if not self.profile:
            return
        dark, light = job.default_tones(self.profile.media)
        self.profile = job.Profile(self.profile.key, self.profile.media, dark, light, product=self.profile.product)
        allp = job._all()
        allp.pop(self.profile.key, None)
        self._write_all(allp)
        self._refresh_steps()
        self.win.toasts.show(t("art.reset_done"), "info")

    # ── calibration steps ────────────────────────────────────────────────────
    def save_tones(self):
        if not self.profile:
            return
        cands = job.candidates_for(self.profile.media)
        rings = [sp.value() for sp in self.ring_spins]
        picked = [cands[r - 1] for r in rings if r > 0]
        if len(set(picked)) != len(picked):
            self.win.toasts.show(t("art.same_ring"), "warning")
            return
        self.profile.levels = picked
        self.profile.dark, self.profile.light = picked[0], picked[-1]
        self.profile.stage = max(self.profile.stage, job.STAGE_TONES)
        self._save_profile("tones " + " ".join(f"0x{b:02X}" for b in picked))
        self._refresh_steps()
        self.win.toasts.show(t("art.tones_saved", n=len(picked)), "success")

    def burn_test(self, key: str):
        if not self._ready(allow_append=False):
            return
        d, prof = self.drive, self.profile
        out = job.WORK_DIR / d.media / key
        max_mm, stage, erase = self._max_mm(), SWEEP_STAGE.get(key), self._burn_mode() == "erase"
        page = self

        def work(progress):
            iso = job._small_iso(out, t(f"art.step_{key}"))
            geo = prof.geo(d.sectors)
            plan = job.make_plan(d.media, iso.stat().st_size, d.sectors, geo, max_mm)
            page._check_space(plan, out)
            tb = prof.tone_bytes()
            if key == "tones":
                vals, _bands = job.tone_test_values(plan, job.candidates_for(d.media))
            elif stage is not None:
                vals = job.to_values(job.sweep_tones(plan, job.plan_sweep(plan, stage), lambda x: progress(x * 0.5)),
                                     [tb[0], tb[-1]])
            else:
                vals = job.to_values(job.picture_tones(discart.calibration_art(), plan, lambda x: progress(x * 0.5)),
                                     [tb[0], tb[-1]])
            target = job.write_values(plan, out, iso, vals, lambda x: progress(0.5 + x * 0.5))
            page._set_pending(key, {"geometry": geo.to_dict(), "cap": d.sectors, "max_mm": max_mm,
                                    "iso_bytes": iso.stat().st_size})
            return target, plan
        self._build_then_burn(work, t("art.building_test", step=t(f"art.step_{key}")), erase,
                              on_burned=lambda: self._test_burned(key))

    def _test_burned(self, key: str):
        self.win.toasts.show(t("art.test_burned", step=t(f"art.step_{key}")), "success", 9000)
        self._read_once = False
        self._refresh_steps()

    def measure(self, key: str):
        if not self.profile:
            return
        pend = self._pending_for(key)
        if not pend:          # burned elsewhere, or before: assume it was drawn with the current values
            cap = (self.drive.sectors if self.drive and self.drive.sectors else 2298496)
            pend = {"geometry": self.profile.geometry, "cap": cap, "max_mm": self._max_mm(), "iso_bytes": 2_400_256}
        m = self.profile.media
        geo = job.geo_from_dict(m, pend["geometry"], pend["cap"])
        plan = job.make_plan(m, pend["iso_bytes"], pend["cap"], geo, pend.get("max_mm"))
        stage = SWEEP_STAGE.get(key)
        if stage is not None:
            sweep = job.plan_sweep(plan, stage)
            dlg = PhotoDialog(self, plan, sweep=sweep)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            try:
                new = job.solve_sweep(plan, sweep, dlg.pick[0], dlg.pick[1])
            except ValueError as e:
                self.win.toasts.show(str(e), "error", 8000)
                return
            self.profile.stage = max(self.profile.stage, stage)
            note = f"{key}: inner ring {dlg.pick[0]}, outer ring {dlg.pick[1]}"
        else:
            dlg = PhotoDialog(self, plan, fine=True)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            new = job.adjust(plan.geo, dlg.twist, dlg.bend)
            self.profile.stage = job.STAGE_FINE
            note = f"fine: twist {dlg.twist:.2e}, bend {dlg.bend:.2e}"
        self.profile.geometry = new.to_dict()
        self._save_profile(note)
        self._refresh_steps()
        self._update_ring()
        self.win.toasts.show(t("art.measured"), "success", 6000)

    # ── burning ──────────────────────────────────────────────────────────────
    def _ready(self, allow_append: bool = True) -> bool:
        if self.burning:
            return False
        if not allow_append and self._burn_mode() == "append":
            self.win.toasts.show(t("art.test_needs_blank"), "warning", 6000)
            return False
        if self._burn_mode() is None or not self.profile:
            d = self.drive
            why = t(f"art.problem_{d.problem}") if d and d.problem else t("art.insert_blank")
            if self.disc_tag is not None:
                why = t("art.sit_written", title=self.disc_tag.title)
            self.win.toasts.show(why, "warning", 7000)
            return False
        return True

    def _check_space(self, plan: job.Plan, out: Path):
        need = job.bytes_needed(plan) + 200_000_000
        if job.free_bytes(out.parent) < need:
            raise RuntimeError(t("art.no_space", gb=f"{need / 1e9:.1f}"))

    def burn_picture(self):
        if not self.entry or not self._ready():
            return
        if self._burn_mode() == "append":
            self._append_picture()
            return
        composite = self.editor.composite()            # Qt drawing: on the GUI thread
        d, prof, entry = self.drive, self.profile, self.entry
        tag = tag_of(entry)                             # same disc identity as the shelf entry
        tones = prof.tone_bytes()
        out = job.WORK_DIR / d.media / "game"
        max_mm, erase = self._max_mm(), self._burn_mode() == "erase"
        page = self

        def work(progress):
            iso = media.make_iso(tag)
            plan = job.make_plan(d.media, iso.stat().st_size, d.sectors, prof.geo(d.sectors), max_mm)
            page._check_space(plan, out)
            levels = discart.prepare_levels(composite, len(tones), ART_PX)
            tt = job.picture_tones(levels, plan, lambda x: progress(x * 0.5))
            return job.write_values(plan, out, iso, job.to_values(tt, tones), lambda x: progress(0.5 + x * 0.5)), plan
        self._build_then_burn(work, t("art.building_game", title=tag.title), erase,
                              on_burned=lambda: self._game_burned(entry))

    def _append_picture(self):
        """The disc in the drive has its game and was left open: add the picture around it, as a
        last session that carries the disc's files again (what Windows reads) and closes the disc."""
        tag = self.disc_tag
        if self.entry.disc_id != tag.disc_id:
            self.reload_games(tag.disc_id)
            self.win.toasts.show(t("art.append_same_game", title=tag.title), "info", 6000)
            return
        composite = self.editor.composite()
        d, prof, entry = self.drive, self.profile, self.entry
        tones = prof.tone_bytes()
        out = job.WORK_DIR / d.media / "add"
        max_mm, start = self._max_mm(), int(d.nwa)
        page = self

        def work(progress):
            jpg, ico = media.disc_assets(media.fetch_cover(tag.store, tag.game_id))
            vol = job.session_volume(tag, jpg, ico, start)
            plan = job.make_plan(d.media, len(vol), d.sectors, prof.geo(d.sectors), max_mm, start_lsn=start)
            page._check_space(plan, out)
            levels = discart.prepare_levels(composite, len(tones), ART_PX)
            tt = job.picture_tones(levels, plan, lambda x: progress(x * 0.5))
            return job.write_values(plan, out, vol, job.to_values(tt, tones), lambda x: progress(0.5 + x * 0.5),
                                    start_lsn=start), plan
        self._append_burn = True
        self._build_then_burn(work, t("art.building_add", title=tag.title), False,
                              on_burned=lambda: self._game_burned(entry))

    def _game_burned(self, entry: ShelfEntry):
        collection.mark(entry.disc_id, burned=True)
        self.win.refresh()
        self.win.sync_shelf()
        self._read_once = False
        self.win.toasts.show(t("art.burned_game", title=entry.title), "success", 9000)

    def _build_then_burn(self, work, busy: str, erase: bool, on_burned):
        if getattr(self.win, "_busy", ""):
            self.win.toasts.show(t("burn.busy", drive=host.drive_name(self.win._busy)), "warning", 4500)
            return
        self._set_busy(True, busy)
        self.progress.setRange(0, 1000)
        dev = self.drive.device

        def wrapped(progress):
            res = work(progress)
            if erase:
                progress(1.0)
                media.erase(dev)
            return res

        def done(res):
            if isinstance(res, Exception):
                self._set_busy(False, t("art.build_failed", error=res))
                return
            target, plan = res
            self._burn(target, plan, on_burned)
        run_async(self, wrapped, done, lambda x: self.progress.setValue(int(x * 1000)))

    def _set_busy(self, on: bool, text: str = ""):
        self.burning = on
        self.win._busy = self.drive.device if on and self.drive else ""
        self.progress.setVisible(on)
        self.status.setText(text)
        self._situation()
        self._refresh_steps()

    def _burn(self, target: Path, plan: job.Plan, on_burned):
        d = self.drive
        speed = self.speed.currentData()
        self.status.setText(t("art.burning", minutes=self._minutes(plan, speed)))
        self.progress.setValue(0)
        self.log_text = ""
        self.log.clear()
        self.btn_log.show()
        if sys.platform == "win32":
            from shelf import imapi
            self.progress.setRange(0, 0)

            def done(res):
                self.progress.setRange(0, 1000)
                if isinstance(res, Exception):
                    self._set_busy(False, t("art.burn_failed", error=res))
                    return
                self._set_busy(False, t("art.burn_ok"))
                on_burned()
            run_async(self, lambda: imapi.burn_image(target, d.device), done)
            return
        kind = d.kind if self._burn_mode() != "erase" else d.kind + " RW"
        append = getattr(self, "_append_burn", False)
        self._append_burn = False
        cmd = job.burn_command(plan.media, target, job.Drive(d.device, d.media, kind, True, d.sectors, d.product),
                               speed, append=append)
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(str(target.parent))
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read_proc)
        self.proc.finished.connect(lambda code, _st: self._proc_done(code, target, on_burned))
        self.btn_cancel.show()
        self._append(" ".join(cmd) + "\n")
        self.proc.start(cmd[0], cmd[1:])

    def _minutes(self, plan: job.Plan, speed: int) -> int:
        mb = job.bytes_needed(plan) / 1e6
        rate = (1.385 if plan.media == "dvd" else 0.15) * max(1, speed)
        return max(1, round(mb / rate / 60))

    def _read_proc(self):
        text = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        self._append(text)
        for line in text.replace("\r", "\n").splitlines():
            x = job.burn_progress(line)
            if x is not None:
                self.progress.setValue(int(x * 1000))

    def _append(self, text: str):
        self.log_text += text
        self.log.appendPlainText(text.rstrip("\n"))

    def _proc_done(self, code: int, target: Path, on_burned):
        self.btn_cancel.hide()
        try:
            (target.parent / "burn.log").write_text(self.log_text, encoding="utf-8")
        except OSError:
            pass
        if code == 0:
            self._set_busy(False, t("art.burn_ok"))
            on_burned()
            return
        problem = job.burn_problem(self.log_text)
        if "[3 0C 00]" in problem:
            self._set_busy(False, t("art.burn_edge", edge=f"{max(40.0, self.edge.value() - 3):.0f}"))
        else:
            self._set_busy(False, t("art.burn_failed", error=problem or f"exit {code}"))
        self.log.show()

    def _cancel(self):
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.kill()


# ── photo of a test disc ───────────────────────────────────────────────────────

class PhotoCanvas(QWidget):
    """Shows the photo; collects rim clicks, then picks; draws the overlay the dialog asks for."""
    clicked = Signal(float, float)                  # r_mm, angle (rad, counter-clockwise from +x)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(560, 560)
        self.pix: Optional[QPixmap] = None
        self.rim: list[QPointF] = []                  # image coordinates
        self.circle: Optional[tuple[float, float, float]] = None
        self.marking = True
        self.mirror = False
        self.overlay = None                           # callable(painter, to_screen)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def set_photo(self, path: Path):
        self.pix = QPixmap(str(path))
        self.rim, self.circle, self.marking = [], None, True
        self.update()

    # image ↔ screen
    def _fit(self):
        if not self.pix or self.pix.isNull():
            return 1.0, 0.0, 0.0
        s = min(self.width() / self.pix.width(), self.height() / self.pix.height())
        return s, (self.width() - self.pix.width() * s) / 2, (self.height() - self.pix.height() * s) / 2

    def to_screen(self, r_mm: float, ang: float) -> QPointF:
        s, ox, oy = self._fit()
        cx, cy, rr = self.circle
        k = rr / 60.0
        sy = -1 if not self.mirror else 1
        return QPointF(ox + (cx + r_mm * k * math.cos(ang)) * s, oy + (cy + sy * r_mm * k * math.sin(ang)) * s)

    def mousePressEvent(self, e):
        if not self.pix or e.button() != Qt.MouseButton.LeftButton:
            return
        s, ox, oy = self._fit()
        x, y = (e.position().x() - ox) / s, (e.position().y() - oy) / s
        if self.marking:
            self.rim.append(QPointF(x, y))
            if len(self.rim) >= 3:
                self.circle = fit_circle([(p.x(), p.y()) for p in self.rim])
            self.update()
            return
        if self.circle:
            cx, cy, rr = self.circle
            dx, dy = x - cx, y - cy
            if not self.mirror:
                dy = -dy
            self.clicked.emit(math.hypot(dx, dy) / rr * 60.0, math.atan2(dy, dx))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(C["surface"]))
        if not self.pix or self.pix.isNull():
            p.setPen(QColor(C["text_muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, t("art.photo_none"))
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        s, ox, oy = self._fit()
        p.drawPixmap(int(ox), int(oy), int(self.pix.width() * s), int(self.pix.height() * s), self.pix)
        p.setPen(QPen(QColor(C["gold"]), 2))
        for pt in self.rim:
            p.drawEllipse(QPointF(ox + pt.x() * s, oy + pt.y() * s), 4, 4)
        if self.circle:
            cx, cy, rr = self.circle
            p.setPen(QPen(QColor(C["cyan"]), 1.5))
            p.drawEllipse(QPointF(ox + cx * s, oy + cy * s), rr * s, rr * s)
            p.drawEllipse(QPointF(ox + cx * s, oy + cy * s), rr * s * 7.5 / 60, rr * s * 7.5 / 60)
            if self.overlay:
                self.overlay(p, self.to_screen)
        p.end()


def fit_circle(pts: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Least-squares circle (Kåsa) through the rim clicks: (cx, cy, r) in image pixels."""
    n = len(pts)
    sx = sum(x for x, _ in pts); sy = sum(y for _, y in pts)
    sxx = sum(x * x for x, _ in pts); syy = sum(y * y for _, y in pts); sxy = sum(x * y for x, y in pts)
    sz = [x * x + y * y for x, y in pts]
    b1 = sum(z for z in sz); bx = sum(z * x for z, (x, _) in zip(sz, pts)); by = sum(z * y for z, (_, y) in zip(sz, pts))
    # solve [[sxx sxy sx],[sxy syy sy],[sx sy n]] · [D E F] = -[bx by b1]
    m = [[sxx, sxy, sx, -bx], [sxy, syy, sy, -by], [sx, sy, n, -b1]]
    for i in range(3):
        piv = max(range(i, 3), key=lambda r: abs(m[r][i]))
        m[i], m[piv] = m[piv], m[i]
        if abs(m[i][i]) < 1e-12:
            raise ValueError("points are on a line")
        for r in range(3):
            if r != i:
                f = m[r][i] / m[i][i]
                m[r] = [a - f * b for a, b in zip(m[r], m[i])]
    D, E, F = (m[i][3] / m[i][i] for i in range(3))
    cx, cy = -D / 2, -E / 2
    return cx, cy, math.sqrt(max(cx * cx + cy * cy - F, 1e-9))


class PhotoDialog(QDialog):
    """Sweep: pick the crispest ring of each zone. Fine: match the spokes with two sliders."""

    def __init__(self, parent, plan: job.Plan, sweep: Optional[job.Sweep] = None, fine: bool = False):
        super().__init__(parent)
        self.plan, self.sweep, self.fine = plan, sweep, fine
        self.pick = [len(sweep.zone(0)) // 2 + 1, len(sweep.zone(1)) // 2 + 1] if sweep else [0, 0]
        self.twist = self.bend = 0.0
        self.rotate = 0.0
        self.setWindowTitle(t("art.photo_title"))
        self.setMinimumSize(1000, 700)
        outer = hbox(self, (SP["lg"],) * 4, SP["lg"])
        self.canvas = PhotoCanvas()
        self.canvas.clicked.connect(self._clicked)
        self.canvas.overlay = self._overlay
        outer.addWidget(self.canvas, 1)
        side = vbox(spacing=SP["md"])
        side.addWidget(Button(t("art.photo_open"), "primary", "image", on_click=self._open))
        self.hint = label(t("art.photo_rim"), "muted", wrap=True)
        side.addWidget(self.hint)
        rrow = hbox(spacing=SP["sm"])
        rrow.addWidget(Button(t("art.photo_rim_again"), "ghost", "refresh-cw", on_click=self._rim_again))
        self.btn_rim_done = Button(t("art.photo_rim_done"), "default", "check", on_click=self._rim_done)
        rrow.addWidget(self.btn_rim_done)
        side.addLayout(rrow)
        self.mirror = QCheckBox(t("art.photo_mirror"))
        self.mirror.toggled.connect(self._mirror)
        side.addWidget(self.mirror)
        if sweep:
            side.addWidget(label(t("art.photo_sweep_help"), "muted", wrap=True))
            self.spins = []
            for z in (0, 1):
                row = hbox(spacing=SP["sm"])
                row.addWidget(label(t("art.zone_inner") if z == 0 else t("art.zone_outer"), "body"), 1)
                sp = QSpinBox()
                sp.setRange(1, len(sweep.zone(z)))
                sp.setValue(self.pick[z])
                sp.valueChanged.connect(lambda v, z=z: self._set_pick(z, v))
                row.addWidget(sp)
                side.addLayout(row)
                self.spins.append(sp)
        if fine:
            side.addWidget(label(t("art.photo_fine_help"), "muted", wrap=True))
            self.sliders = {}
            for key, lo, hi in (("rotate", 0, 3600), ("twist", -3000, 3000), ("bend", -3000, 3000)):
                side.addWidget(label(t(f"art.slider_{key}"), "body"))
                sl = QSlider(Qt.Orientation.Horizontal)
                sl.setRange(lo, hi)
                sl.setValue(0)
                sl.valueChanged.connect(self._sliders)
                side.addWidget(sl)
                self.sliders[key] = sl
        side.addStretch(1)
        brow = hbox(spacing=SP["sm"])
        brow.addStretch(1)
        brow.addWidget(Button(t("art.cancel"), "ghost", on_click=self.reject))
        self.btn_ok = Button(t("art.photo_use"), "primary", "check", on_click=self.accept)
        self.btn_ok.setEnabled(False)
        brow.addWidget(self.btn_ok)
        side.addLayout(brow)
        holder = QWidget()
        holder.setFixedWidth(300)
        holder.setLayout(side)
        outer.addWidget(holder)

    def _open(self):
        f, _ = QFileDialog.getOpenFileName(self, t("art.photo_open"), str(Path.home()),
                                           "Images (*.png *.jpg *.jpeg *.webp *.heic *.bmp)")
        if f:
            self.canvas.set_photo(Path(f))
            self.hint.setText(t("art.photo_rim"))
            self.btn_ok.setEnabled(False)

    def _rim_again(self):
        self.canvas.rim, self.canvas.circle, self.canvas.marking = [], None, True
        self.hint.setText(t("art.photo_rim"))
        self.btn_ok.setEnabled(False)
        self.canvas.update()

    def _rim_done(self):
        if not self.canvas.circle:
            self.hint.setText(t("art.photo_rim_more"))
            return
        self.canvas.marking = False
        self.hint.setText(t("art.photo_pick") if self.sweep else t("art.photo_match"))
        self.btn_ok.setEnabled(True)
        self.canvas.update()

    def _mirror(self, v: bool):
        self.canvas.mirror = v
        self.canvas.update()

    def _set_pick(self, z: int, v: int):
        self.pick[z] = v
        self.canvas.update()

    def _clicked(self, r_mm: float, _ang: float):
        if not self.sweep:
            return
        u = self.plan.unit_at_radius(r_mm)
        for b in self.sweep.bands:
            if b.u_from <= u < b.u_to:
                self.pick[b.zone] = b.index
                self.spins[b.zone].setValue(b.index)
                break
        self.canvas.update()

    def _sliders(self, _v=None):
        self.rotate = self.sliders["rotate"].value() / 3600 * 2 * math.pi
        self.twist = self.sliders["twist"].value() * 1e-7          # ±3e-4
        self.bend = self.sliders["bend"].value() * 1e-6            # ±3e-3
        self.canvas.update()

    def _overlay(self, p: QPainter, to_screen):
        g = self.plan.geo
        if self.sweep:
            for b in self.sweep.bands:
                r0, r1 = g.radius(b.u_from), g.radius(b.u_to)
                chosen = self.pick[b.zone] == b.index
                col = QColor(C["gold"] if chosen else (C["cyan"] if b.index % job.SEPARATOR_EVERY == 0 else C["text_dim"]))
                col.setAlpha(230 if chosen else 90)
                p.setPen(QPen(col, 2 if chosen else 1))
                c = to_screen(0, 0)
                for r in ((r0, r1) if chosen else (r0,)):
                    e = to_screen(r, 0)
                    rad = math.hypot(e.x() - c.x(), e.y() - c.y())
                    p.drawEllipse(c, rad, rad)
            return
        true = job.adjust(g, self.twist, self.bend)
        first, last = self.plan.first_unit, self.plan.first_unit + self.plan.units
        for i in range(12):
            alpha = 2 * math.pi * i / 12
            pts = job.spoke_points(g, true, alpha, first, last, self.rotate, samples=400)
            col = QColor(C["gold"] if i == 0 else C["cyan"])
            col.setAlpha(220 if i == 0 else 120)
            p.setPen(QPen(col, 2 if i == 0 else 1))
            prev = None
            for r, a in pts:
                q = to_screen(r, a)
                if prev is not None and math.hypot(q.x() - prev.x(), q.y() - prev.y()) < 40:
                    p.drawLine(prev, q)
                prev = q
