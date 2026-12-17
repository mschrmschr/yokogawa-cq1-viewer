# file: plate_view.py
"""Plate view for the Stack Browser (written 2026-12-06, user's option B): the well plate like the CQ1 software shows it
(6 / 12 / 24 / 96 well ...), click a well to see its fields, click a field to open it in the main window.

Data (read only, run folder = the folder with MeasurementProtocol.xml, found up to two parents above the opened folder):
  Base_Yokogawa_ICMMicroplateEnviroment.xml -> name of the plate file MP_*.xml -> columns x rows, well size / shape
  MeasurementProtocol.xml                   -> wells with fields (stage x/y in um from the well centre; local numbering per
                                               well, the same rule as roi_map.parse_field_positions)
  ImagingResult.xml                         -> field footprint (aperture px x pixel size / magnification calibration)
  MeasurementDescription.xml is NOT used here (user 2026-12-07: typed text is error prone; read it with Description (d))
y direction: stored y is drawn DOWNWARDS, checked 2026-12-06 against the Map overview with the brightfield of 5 wells
(CQ1_PlateLayout\\verify_y_direction.py): same frame as the well map window.
Slide holder runs (4Slides, 2026-12-06): `_load_slides` / `_draw_slides` draw the 4 slide positions (W = slide position) with their areas
instead of a plate; y down verified with the Map of two slides (internal test). Reader: slide_holder.py.
Map overview (2026-12-07): `PlateWindow.set_map` puts the well's Map image (roi_map.WellMap, built by the browser) behind the fields.
Does not need the Map\\ folder.
"""
from __future__ import annotations

import os
import tkinter as tk
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.collections import PatchCollection
from matplotlib.figure import Figure
import matplotlib.patheffects as pe
from matplotlib.patches import Circle, Rectangle

import roi_map

ICM = "{http://www.yokogawa.co.jp/LSC/ICMSchema/1.0}"
NS = {"icm": ICM[1:-1]}
PLATE_NAMES = {6: "6-well", 12: "12-well", 24: "24-well", 48: "48-well", 96: "96-well", 384: "384-well"}
DEFAULT_FIELD_UM = 650.0
MAP_PANEL_PX = 1200   # longest side of the Map copy shown behind the fields (the panel itself is about 700 px)


@dataclass
class WellInfo:
    number: int                              # CQ1 well number (row by row), the W#### of the file names
    row: int
    col: int
    fields: Dict[int, Tuple[float, float]]   # local field number -> (x_um, y_um) from the well centre
    label: str = ""                          # slide holder: "S2" (slide position 2); empty = plate name like "B2"

    @property
    def name(self) -> str:
        return self.label or f"{chr(64 + self.row)}{self.col}"


@dataclass
class Plate:
    run_dir: str
    plate_file: str
    product: str
    cols: int
    rows: int
    well_d_um: float
    shape: str
    field_um: float
    wells: Dict[int, WellInfo]               # well number -> info, only wells with fields in the protocol
    # slide holder (2026-12-06): `cols` slide positions side by side, each a rectangle well_d_um wide x well_h_um high
    slides: bool = False
    well_h_um: float = 0.0                   # slide holder: slide height (y); plate: 0 = same as well_d_um
    pitch_um: float = 0.0                    # slide holder: distance between slide centres (x)
    areas: Dict[int, List[int]] = field(default_factory=dict)   # slide position -> fields per area (protocol order)

    @property
    def kind(self) -> str:
        if self.slides:
            return f"{self.cols}-slide holder"
        return PLATE_NAMES.get(self.cols * self.rows, f"{self.cols * self.rows}-well")

    @property
    def half_xy(self) -> Tuple[float, float]:
        """Half width and half height (um) of one well / slide as drawn in the fields panel."""
        return self.well_d_um / 2, (self.well_h_um or self.well_d_um) / 2

    def area_of(self, well: int, f: int) -> Optional[int]:
        start = 0
        for a, n in enumerate(self.areas.get(well, []), 1):
            if f <= start + n:
                return a
            start += n
        return None


def find_run(path: str) -> Optional[str]:
    """`path` or up to two parents holding MeasurementProtocol.xml (like roi_map.find_run_dir, but no Map\\ needed)."""
    p = os.path.abspath(path)
    for _ in range(3):
        if os.path.isfile(os.path.join(p, "MeasurementProtocol.xml")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def _plate_file(run: str) -> str:
    env = os.path.join(run, "Base_Yokogawa_ICMMicroplateEnviroment.xml")
    if os.path.isfile(env):
        for e in ET.parse(env).getroot().iter():
            t = (e.text or "").strip()
            if t.startswith("MP_") and t.endswith(".xml") and os.path.isfile(os.path.join(run, t)):
                return t
    for f in sorted(os.listdir(run)):
        if f.startswith("MP_") and f.endswith(".xml"):
            return f
    raise FileNotFoundError("no MP_*.xml plate file in the run folder")


def _field_um(run: str) -> float:
    """Width of one saved field image in um: PhysicalSizeX x SizeX of MeasurementResult.ome.xml (same source as the well map).
    Without that file: the ImagingResult.xml estimate, which uses the camera APERTURE width and is smaller than the saved image
    (583 instead of 652 um on a 20x slide run, found 2026-12-07)."""
    width = roi_map._field_size_um(run, (0.0, 0.0))[0]
    if width > 0:
        return width
    try:
        r = ET.parse(os.path.join(run, "ImagingResult.xml")).getroot()
        ch = r.find("icm:ChannelInfoList", NS).findall("icm:ChannelInfo", NS)[0].attrib
        ap = r.find("icm:CameraApertureResults/icm:CameraApertureResult", NS).attrib
        cal = r.find("icm:CalibrationInfoList/icm:ChannelCalibrationInfo", NS).attrib
        return (float(ap[ICM + "ApertureHorizontalPixels"]) * float(ch[ICM + "HorizontalPixelSize"])
                / float(cal[ICM + "MagnificationCalibrateRatio"]))
    except Exception:
        return DEFAULT_FIELD_UM


def _load_slides(run: str) -> Optional[Plate]:
    """Slide holder run (4Slides): slide positions side by side. Geometry from the container file (PS_*.xml: WellParameter =
    the slide's usable area, mm) and the <Well><CenterCoord> of the protocol (mm); fields (um from the slide centre) and areas
    from the protocol. None = not a slide holder run."""
    import slide_holder
    holder = slide_holder.load(run)
    if holder is None:
        return None
    proto = ET.parse(os.path.join(run, "MeasurementProtocol.xml")).getroot()
    cp = proto.find("icm:MeasurementTarget/icm:ContainerPath", NS)
    w_um, h_um, product = 24000.0, 68000.0, holder.name
    if cp is not None and os.path.isfile(os.path.join(run, (cp.text or "").strip())):
        c = ET.parse(os.path.join(run, cp.text.strip())).getroot()
        wp = c.find("icm:WellParameter", NS).attrib
        w_um, h_um = float(wp[ICM + "WellTopWidth"]) * 1000.0, float(wp[ICM + "WellTopHeight"]) * 1000.0
        product = f"{holder.name}, {cp.get(ICM + 'Name', '')}"
    imaging = proto.find("icm:ImagingProtocol", NS)
    centres: Dict[int, float] = {}
    wells: Dict[int, WellInfo] = {}
    for w in imaging.iter(ICM + "Well"):
        n = int(w.get(ICM + "Number"))
        cc = w.find("icm:CenterCoord", NS)
        if cc is not None:
            centres[n] = float(cc.get(ICM + "X")) * 1000.0
        fields = {i: (float(f.get(ICM + "X")), float(f.get(ICM + "Y")))
                  for i, f in enumerate(w.findall("icm:Areas/icm:Area/icm:Fields/icm:Field", NS), 1)}
        if fields:
            wells[n] = WellInfo(n, 1, int(w.get(ICM + "Column")), fields, label=f"S{n}")
    xs = [centres[k] for k in sorted(centres)]
    pitch = (xs[-1] - xs[0]) / (len(xs) - 1) if len(xs) > 1 else w_um + 4000.0
    return Plate(run, "", product, holder.positions, 1, w_um, "Rectangle", _field_um(run), wells,
                 slides=True, well_h_um=h_um, pitch_um=pitch, areas=dict(holder.areas))


def load_plate(run: str) -> Plate:
    """Plate geometry + the wells with fields. Raises on a run without plate file / protocol (the caller shows the message)."""
    slides = _load_slides(run)
    if slides is not None:
        return slides
    mp = _plate_file(run)
    r = ET.parse(os.path.join(run, mp)).getroot()
    pp = r.find("icm:PlateParameter", NS).attrib
    wp = r.find("icm:WellParameter", NS).attrib
    prod = r.find("icm:Product", NS).attrib
    wells: Dict[int, WellInfo] = {}
    proto = ET.parse(os.path.join(run, "MeasurementProtocol.xml")).getroot()
    imaging = proto.find("icm:ImagingProtocol", NS)

    def fields_of(el) -> Dict[int, Tuple[float, float]]:
        return {i: (float(f.get(ICM + "X")), float(f.get(ICM + "Y")))
                for i, f in enumerate(el.findall("icm:Areas/icm:Area/icm:Fields/icm:Field", NS) or list(el.iter(ICM + "Field")), 1)}

    # Wells UsesSameSettingParWell="true" (typical 96-well runs): the fields are written ONCE in <SameSettingWell> and apply to every
    # enabled <Well> (whose own <Areas/> is empty); files then carry local field numbers 1..n per well (checked 2026-12-06).
    template: Dict[int, Tuple[float, float]] = {}
    for sw in imaging.iter(ICM + "SameSettingWell"):
        template = fields_of(sw)
        if template:
            break
    uses_same = any(e.get(ICM + "UsesSameSettingParWell") == "true" for e in imaging.iter(ICM + "Wells"))
    for w in imaging.iter(ICM + "Well"):
        fields = fields_of(w)
        if not fields and uses_same and template and w.get(ICM + "IsEnabled") == "true" and w.get(ICM + "IsIgnore") != "true":
            fields = dict(template)
        if fields:
            n = int(w.get(ICM + "Number"))
            wells[n] = WellInfo(n, int(w.get(ICM + "Row")), int(w.get(ICM + "Column")), fields)
    return Plate(run, mp, f"{prod.get(ICM + 'Manufacturer', '')} {prod.get(ICM + 'ProductID', '')}".strip(),
                 int(pp[ICM + "ColumnCount"]), int(pp[ICM + "RowCount"]), float(wp[ICM + "WellTopWidth"]) * 1000.0,
                 wp.get(ICM + "WellShape", "Round"), _field_um(run), wells)


class PlateWindow:
    """Toplevel: left the plate (click a well) and a table, right the fields of the shown well (click = open, wheel = zoom,
    right-drag = pan). Colours: field red = has data in the opened folder, grey = in the protocol only, gold = marked, blue =
    on screen. The shown well follows the main window whenever its well changes; a click on another well overrides that until then."""

    def __init__(self, parent: tk.Tk, theme: dict, dark_title_bar: Callable, on_pick: Callable, on_close: Callable,
                 on_show: Optional[Callable] = None, on_well: Optional[Callable] = None):
        self.T, self.on_pick, self.on_close = theme, on_pick, on_close
        self.on_show = on_show   # called with the well number when a well is clicked here (the browser fetches its Map)
        self.on_well = on_well   # then: the browser opens that well in the viewer
        self.plate: Optional[Plate] = None
        self.shown: Optional[int] = None
        self._cur: Optional[Tuple[int, int]] = None
        self._cur_well: Optional[int] = None
        self._present: set = set()
        self._marked: set = set()
        self._seen: set = set()      # (well, field) already looked at: grey overlay
        self._seen_art = None
        self._pan = None
        self._rects: Dict[int, Rectangle] = {}
        self._maps: Dict[int, tuple] = {}   # well -> (Map overview image, extent in um), filled by set_map
        T = theme
        self.top = tk.Toplevel(parent)
        self.top.configure(bg=T["bg"])
        self.top.title("Plate")
        self.top.geometry("1180x720+60+60")
        self.top.protocol("WM_DELETE_WINDOW", self.close)
        self.status = tk.StringVar(value="")
        ttk.Label(self.top, textvariable=self.status, style="Status.TLabel").pack(side="bottom", fill="x")
        left = tk.Frame(self.top, bg=T["bg"], width=470)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        self.fig_p = Figure(facecolor=T["image_bg"])
        self.ax_p = self.fig_p.add_axes([0.01, 0.01, 0.98, 0.98])
        self.cv_p = FigureCanvasTkAgg(self.fig_p, master=left)
        wp = self.cv_p.get_tk_widget()
        wp.configure(bg=T["image_bg"], highlightthickness=0, height=330)
        wp.pack(side="top", fill="x")
        self.tree = ttk.Treeview(left, columns=("well", "cq1", "fields", "data", "marked"), show="headings", height=8,
                                 selectmode="browse", style="Plate.Treeview")
        look = ttk.Style(self.top)   # 2026-12-07: without it the rows not selected were white with near-white text
        look.configure("Plate.Treeview", background=T["panel"], fieldbackground=T["panel"], foreground=T["fg"])
        look.map("Plate.Treeview", background=[("selected", "#4f6f96")], foreground=[("selected", "#ffffff")])
        for c, t, w_ in (("well", "Well", 50), ("cq1", "CQ1", 60), ("fields", "Fields", 55), ("data", "With data", 70), ("marked", "Marked", 60)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w_, anchor="w", stretch=True)
        self.tree.pack(side="top", fill="both", expand=True, pady=(4, 0))
        self.tree.bind("<<TreeviewSelect>>", self._tree_pick)
        self.fig_f = Figure(facecolor=T["image_bg"])
        self.ax_f = self.fig_f.add_axes([0.01, 0.01, 0.98, 0.94])
        self.cv_f = FigureCanvasTkAgg(self.fig_f, master=self.top)
        wf = self.cv_f.get_tk_widget()
        wf.configure(bg=T["image_bg"], highlightthickness=0)
        wf.pack(side="left", fill="both", expand=True)
        self.cv_p.mpl_connect("button_press_event", self._press_plate)
        self.cv_p.mpl_connect("motion_notify_event", self._hover_plate)
        self.cv_f.mpl_connect("button_press_event", self._press_field)
        self.cv_f.mpl_connect("button_release_event", lambda e: setattr(self, "_pan", None))
        self.cv_f.mpl_connect("motion_notify_event", self._motion_field)
        self.cv_f.mpl_connect("scroll_event", self._scroll_field)
        self._hl = self._hl_text = self._bg = None
        self._plate_sig = self._fields_sig = None
        self.cv_f.mpl_connect("draw_event", self._after_draw)
        dark_title_bar(self.top)

    # ---- window ----
    def close(self) -> None:
        self.top.destroy()
        self.on_close()

    def alive(self) -> bool:
        try:
            return bool(self.top.winfo_exists())
        except tk.TclError:
            return False

    def set_plate(self, plate: Plate) -> None:
        self.plate = plate
        self._maps = {}
        self.top.title(f"Plate - {plate.kind} ({plate.product}), {len(plate.wells)} "
                       f"{'slides' if plate.slides else 'wells'} with fields - {os.path.basename(plate.run_dir)}")
        self.shown = None
        self._cur_well = None
        self._sig = None
        self.tree.delete(*self.tree.get_children())
        for n, w in sorted(plate.wells.items(), key=lambda kv: (kv[1].row, kv[1].col)):
            self.tree.insert("", "end", iid=str(n), values=(w.name, f"W{n:04d}", len(w.fields), "", ""))

    def set_map(self, well: int, wm) -> bool:
        """Map overview of `well` (roi_map.WellMap: grey image + field centres in image px) as the background of the fields panel.
        Placed in stage um from the field positions of the protocol: x_um = x_px * um_per_px + offset, the offset from the fields
        themselves (y down, as the fields are drawn). Returns True when it is new (the caller redraws)."""
        if self.plate is None or well not in self.plate.wells or well in self._maps:
            return False
        w = self.plate.wells[well]
        f = next((i for i in w.fields if i in wm.boxes), None)
        if f is None:
            return False
        p_um = wm.um_per_px   # the Map's own scale (until 2026-12-07 derived from the field size, which was wrong on slide runs)
        bx, by = wm.boxes[f]
        ox, oy = w.fields[f][0] - bx * p_um, w.fields[f][1] - by * p_um
        h, wd = wm.img.shape[:2]
        img = wm.img
        if max(h, wd) > MAP_PANEL_PX:   # smaller copy for this panel only (redraw speed); the extent below stays that of the full Map
            k = MAP_PANEL_PX / max(h, wd)
            img = np.asarray(Image.fromarray(img).resize((max(1, round(wd * k)), max(1, round(h * k))), Image.BOX))
        self._maps[well] = (img, (ox, ox + wd * p_um, oy + h * p_um, oy))
        return True

    def update(self, current: Optional[Tuple[int, int]], present: set, marked: set, seen=()) -> None:
        """Called by the browser at every render: current (well, field) on screen, `present` = (well, field) keys of the opened
        data, `marked` = (well, field) with a mark, `seen` = (well, field) already looked at."""
        if self.plate is None:
            return
        sig = (current, len(present), frozenset(marked), self.shown, len(seen))
        if sig == getattr(self, "_sig", None):   # Z / T scrubbing re-renders without changing anything shown here
            return
        if getattr(self, "_sig", None) is None:   # new plate / forced redraw: nothing on screen can be reused
            self._plate_sig = self._fields_sig = None
        self._sig = sig
        self._present, self._marked, self._cur = present, marked, current
        self._seen = set(seen)
        if current is not None and current[0] != self._cur_well:
            self._cur_well = current[0]
            if current[0] in self.plate.wells:
                self.shown = current[0]
        if self.shown is None and self.plate.wells:
            self.shown = min(self.plate.wells, key=lambda n: (self.plate.wells[n].row, self.plate.wells[n].col))
        # redraw only the parts that changed: stepping from field to field just moves the highlight (2026-12-07, before: both
        # panels were rebuilt each time, about 0.6 s on a 120-field well)
        if self._plate_state() != self._plate_sig:
            for n in self.plate.wells:
                have = sum(1 for (wn, _f) in present if wn == n)
                self.tree.set(str(n), "data", have)
                self.tree.set(str(n), "marked", sum(1 for (wn, _f) in marked if wn == n) or "")   # marked fields
            self._draw_plate()
        if self._fields_state() != self._fields_sig:
            self._draw_fields(reset_view=False)
        else:
            self._move_highlight()

    def _plate_state(self) -> tuple:
        """What the plate panel (left) shows."""
        return (self.shown, None if self._cur is None else self._cur[0], len(self._present), frozenset(self._marked))

    def _fields_state(self) -> tuple:
        """What the fields panel (right) shows apart from the highlight of the field on screen."""
        return (self.shown, len(self._present), frozenset(self._marked), self.shown in self._maps)

    # ---- highlight of the field on screen: drawn on top of a saved copy of the panel (blit) ----
    def _set_highlight(self) -> None:
        w = self.plate.wells[self.shown]
        f = self._cur[1] if self._cur is not None and self._cur[0] == w.number else None
        on = f in w.fields
        if on:
            x, y = w.fields[f]
            s = self.plate.field_um
            self._hl.set_xy((x - s / 2, y - s / 2))
            self._hl_text.set_position((x, y))
            self._hl_text.set_text(str(f))
        self._hl.set_visible(on)
        self._hl_text.set_visible(on)
        s = self.plate.field_um
        self._seen_art.set_paths([Rectangle((x - s / 2, y - s / 2), s, s) for k, (x, y) in w.fields.items()
                                  if (w.number, k) in self._seen and (w.number, k) not in self._marked and k != f])

    def _paint_highlight(self) -> None:
        for artist in (self._seen_art, self._hl, self._hl_text):
            self.ax_f.draw_artist(artist)

    def _after_draw(self, _e) -> None:
        """After every full redraw of the fields panel (zoom, pan, resize, new content): keep its picture, add the highlight."""
        if self.cv_f.is_saving() or self._hl is None:   # savefig draws the highlight itself
            return
        self._bg = self.cv_f.copy_from_bbox(self.fig_f.bbox)
        self._paint_highlight()

    def _move_highlight(self) -> None:
        if self._hl is None or self.shown not in self.plate.wells:
            return
        self._set_highlight()
        if self._bg is None:   # a full redraw is pending: it will include the highlight
            self.cv_f.draw_idle()
            return
        self.cv_f.restore_region(self._bg)
        self._paint_highlight()
        self.cv_f.blit(self.fig_f.bbox)

    # ---- plate (left) ----
    def _geom(self):
        p = self.plate
        return p.cols, p.rows

    def _draw_slides(self) -> None:
        """Slide holder: the slide positions side by side in true proportions (unit = slide pitch), the areas of each slide as
        small boxes (bounding box of their fields)."""
        T, p, ax = self.T, self.plate, self.ax_p
        u = p.pitch_um
        hw, hh = p.well_d_um / 2 / u, p.well_h_um / 2 / u
        have_data = {n for (n, _f) in self._present}
        wells = {w.col: w for w in p.wells.values()}
        s = p.field_um / u
        for c in range(1, p.cols + 1):
            w = wells.get(c)
            cx = c - 1
            if w is None:
                ax.add_patch(Rectangle((cx - hw, -hh), 2 * hw, 2 * hh, fc=T["panel"], ec=T["border"], lw=0.8))
                tc, label = T["border"], f"S{c}"
            else:
                ec, lw = "#bfe3c9", 1.0
                fc = "#2f6f43" if w.number in have_data else "#3a3b45"
                if w.number == self.shown:
                    ec, lw = T["accent"], 3.0
                if self._cur is not None and self._cur[0] == w.number:
                    fc = "#2b5f9e"
                ax.add_patch(Rectangle((cx - hw, -hh), 2 * hw, 2 * hh, fc=fc, ec=ec, lw=lw))
                tc, label = T["fg"], f"{w.name}  W{w.number:04d}"
                start = 0
                for a, n in enumerate(p.areas.get(w.number, []), 1):
                    pts = [w.fields[i] for i in range(start + 1, start + n + 1) if i in w.fields]
                    start += n
                    if not pts:
                        continue
                    x0, x1 = min(x for x, _ in pts) / u - s / 2, max(x for x, _ in pts) / u + s / 2
                    y0, y1 = min(y for _, y in pts) / u - s / 2, max(y for _, y in pts) / u + s / 2
                    ax.add_patch(Rectangle((cx + x0, y0), x1 - x0, y1 - y0, fc=(1, 1, 1, 0.12), ec="#e8e8ee", lw=0.7))
                    ax.text(cx + (x0 + x1) / 2, (y0 + y1) / 2, f"A{a}", ha="center", va="center", fontsize=6, color=T["fg"])
            ax.text(cx, -hh - 0.06, label, ha="center", va="bottom", fontsize=9, color=tc)
        ax.set_xlim(-hw - 0.15, p.cols - 1 + hw + 0.15)
        ax.set_ylim(hh + 0.1, -hh - 0.3)   # y downwards: verified for slides 2026-12-06 (checked on the Map of two slides)
        ax.set_aspect("equal")
        self.cv_p.draw_idle()

    def _draw_plate(self) -> None:
        T, p, ax = self.T, self.plate, self.ax_p
        self._plate_sig = self._plate_state()
        ax.clear()
        ax.set_axis_off()
        if p.slides:
            self._draw_slides()
            return
        cols, rows = self._geom()
        well_at = {(w.row, w.col): w for w in p.wells.values()}
        have_data = {n for (n, _f) in self._present}
        fs = max(5, min(9, int(60 / max(cols, rows))))
        for r in range(1, rows + 1):
            for c in range(1, cols + 1):
                w = well_at.get((r, c))
                nm = f"{chr(64 + r)}{c}"
                if w is None:
                    fc, ec, lw, tc = T["panel"], T["border"], 0.8, T["border"]
                else:
                    on_data = w.number in have_data
                    fc = "#2f6f43" if on_data else "#3a3b45"
                    ec, lw, tc = ("#bfe3c9", 1.0, T["fg"])
                    if w.number == self.shown:
                        ec, lw = T["accent"], 3.0
                    if self._cur is not None and self._cur[0] == w.number:
                        fc = "#2b5f9e"
                if p.shape.lower().startswith("rect") or p.shape.lower().startswith("squ"):
                    ax.add_patch(Rectangle((c - 1 - 0.42, r - 1 - 0.42), 0.84, 0.84, fc=fc, ec=ec, lw=lw))
                else:
                    ax.add_patch(Circle((c - 1, r - 1), 0.44, fc=fc, ec=ec, lw=lw))
                text = f"{nm}\nW{w.number:04d}" if w is not None and cols <= 12 else nm   # 384-well: no room, see table / hover
                ax.text(c - 1, r - 1, text, ha="center", va="center", fontsize=fs, color=tc, linespacing=1.0)
        ax.set_xlim(-0.6, cols - 0.4)
        ax.set_ylim(rows - 0.4, -0.6)
        ax.set_aspect("equal")
        self.cv_p.draw_idle()

    def _well_hit(self, e):
        if e.inaxes is not self.ax_p or e.xdata is None:
            return None
        if self.plate.slides:
            p = self.plate
            if abs(e.ydata) > p.well_h_um / 2 / p.pitch_um:
                return None
            c = int(round(e.xdata)) + 1
            if abs(e.xdata - (c - 1)) > p.well_d_um / 2 / p.pitch_um:
                return None
            return next((w for w in p.wells.values() if w.col == c), None)
        c, r = int(round(e.xdata)) + 1, int(round(e.ydata)) + 1
        return next((w for w in self.plate.wells.values() if w.row == r and w.col == c), None)

    def _press_plate(self, e) -> None:
        if self.plate is None or e.button != 1:
            return
        w = self._well_hit(e)
        if w is not None:
            self._show_well(w.number)

    def _hover_plate(self, e) -> None:
        if self.plate is None:
            return
        w = self._well_hit(e)
        if w is not None:
            self.status.set(f"{w.name} (W{w.number:04d}): {len(w.fields)} fields in the protocol, "
                            f"{sum(1 for (n, _f) in self._present if n == w.number)} with data")

    def _tree_pick(self, _e) -> None:
        sel = self.tree.selection()
        if sel and int(sel[0]) != self.shown:
            self._show_well(int(sel[0]))

    def _show_well(self, number: int) -> None:
        self.shown = number
        if self.on_show is not None:   # a Map already stitched is set at once; otherwise it arrives later (set_map)
            self.on_show(number)
        self._draw_plate()
        self._draw_fields(reset_view=True)
        if self.on_well is not None:
            self.on_well(number)

    # ---- fields of the shown well (right) ----
    def _draw_fields(self, reset_view: bool) -> None:
        T, p, ax = self.T, self.plate, self.ax_f
        if self.shown is None or self.shown not in p.wells:
            return
        w = p.wells[self.shown]
        if self.tree.exists(str(w.number)) and self.tree.selection() != (str(w.number),):
            self.tree.selection_set(str(w.number))
        xlim, ylim = ax.get_xlim(), ax.get_ylim()
        keep = (not reset_view) and getattr(self, "_drawn_well", None) == w.number
        ax.clear()
        ax.set_axis_off()
        R, s = p.well_d_um / 2, p.field_um
        Rx, Ry = p.half_xy
        if w.number in self._maps:   # Map overview behind the fields (when the run has one for this well)
            img, ext = self._maps[w.number]
            ax.imshow(img, cmap="gray", extent=ext, origin="upper", zorder=0.5, interpolation="bilinear")   # above the well fill, below the fields
        if p.shape.lower().startswith(("rect", "squ")):
            ax.add_patch(Rectangle((-Rx, -Ry), 2 * Rx, 2 * Ry, fc=T["panel"], ec=T["border"], lw=1, zorder=0))
        else:
            ax.add_patch(Circle((0, 0), R, fc=T["panel"], ec=T["border"], lw=1, zorder=0))
        self._rects = {}
        for f, (x, y) in w.fields.items():
            key = (w.number, f)
            if key in self._marked:
                ec, fc, lw = T["mark"], (*self._rgb(T["mark"]), 0.45), 1.6
            elif key in self._present:
                ec, fc, lw = "#ff5a5a", (1, 0.35, 0.35, 0.18), 0.9
            else:
                ec, fc, lw = "#6b6c76", (0.4, 0.4, 0.45, 0.06), 0.7
            r = Rectangle((x - s / 2, y - s / 2), s, s, fc=fc, ec=ec, lw=lw)
            ax.add_patch(r)
            self._rects[f] = r
            t = ax.text(x, y, str(f), ha="center", va="center", fontsize=5.5, color=T["fg"], clip_on=True)
            t.set_path_effects([pe.withStroke(linewidth=1.6, foreground="#000000")])   # readable on the bright Map
        if p.slides:   # one label per area, above its fields
            start = 0
            for a, n in enumerate(p.areas.get(w.number, []), 1):
                pts = [w.fields[i] for i in range(start + 1, start + n + 1) if i in w.fields]
                start += n
                if pts:
                    t = ax.text(min(x for x, _ in pts) - s / 2, min(y for _, y in pts) - s / 2, f"A{a}  (F{start - n + 1}-{start})",
                                ha="left", va="bottom", fontsize=7, color="#e8e8ee", clip_on=True)
                    t.set_path_effects([pe.withStroke(linewidth=1.8, foreground="#000000")])
        what = f"Slide {w.col} of {p.cols}" if p.slides else w.name
        ax.set_title(f"{what} (W{w.number:04d})  {len(w.fields)} fields"
                     + (f" in {len(p.areas.get(w.number, []))} areas" if p.slides else ""),
                     color=T["fg"], fontsize=10, loc="left")
        if keep:
            ax.set_xlim(*xlim)
            ax.set_ylim(*ylim)
        elif p.slides and w.fields:   # areas are a few mm on a 68 mm slide: start zoomed to the fields, wheel out = whole slide
            xs, ys = [x for x, _ in w.fields.values()], [y for _, y in w.fields.values()]
            m = 1.5 * s
            ax.set_xlim(min(xs) - m, max(xs) + m)
            ax.set_ylim(max(ys) + m, min(ys) - m)
        else:
            ax.set_xlim(-Rx * 1.03, Rx * 1.03)
            ax.set_ylim(Ry * 1.03, -Ry * 1.03)   # y downwards: same frame as the well map (verified 2026-12-06 for plates and slides)
        ax.set_aspect("equal")
        # the field on screen and the fields already seen: animated artists, left out of the normal redraw and painted on top by
        # _after_draw / _move_highlight (so looking at another field does not redraw the panel)
        self._seen_art = PatchCollection([], facecolor=(0.55, 0.56, 0.62, 0.55), edgecolor="#c9cad2", linewidth=0.8, zorder=3,
                                         animated=True)
        ax.add_collection(self._seen_art, autolim=False)
        self._hl = Rectangle((0, 0), s, s, fc=(*self._rgb(T["accent"]), 0.55), ec=T["accent"], lw=2.2, zorder=4, animated=True)
        ax.add_patch(self._hl)
        self._hl_text = ax.text(0, 0, "", ha="center", va="center", fontsize=5.5, color=T["fg"], clip_on=True, zorder=5,
                                animated=True)
        self._hl_text.set_path_effects([pe.withStroke(linewidth=1.6, foreground="#000000")])
        self._set_highlight()
        self._bg = None
        self._fields_sig = self._fields_state()
        self._drawn_well = w.number
        self.cv_f.draw_idle()
        self.status.set(f"{w.name} (W{w.number:04d}): {len(w.fields)} fields, {sum(1 for (n, _f) in self._present if n == w.number)} with data"
                        f"   |   click a field = open it · wheel = zoom · right-drag = pan · click a well on the left")

    @staticmethod
    def _rgb(h: str):
        return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def _field_hit(self, e):
        w = self.plate.wells[self.shown]
        s = self.plate.field_um
        hits = [(abs(e.xdata - x) + abs(e.ydata - y), f) for f, (x, y) in w.fields.items()
                if abs(e.xdata - x) <= s / 2 and abs(e.ydata - y) <= s / 2]
        return min(hits)[1] if hits else None

    def _press_field(self, e) -> None:
        if self.plate is None or self.shown not in (self.plate.wells if self.plate else {}) or e.inaxes is not self.ax_f or e.xdata is None:
            return
        if e.button in (2, 3):
            self._pan = (e.xdata, e.ydata)
        elif e.button == 1:
            f = self._field_hit(e)
            if f is not None:
                self.on_pick(self.shown, f)

    def _motion_field(self, e) -> None:
        if self.plate is None or self.shown not in self.plate.wells or e.inaxes is not self.ax_f or e.xdata is None:
            return
        if self._pan is not None:
            dx, dy = self._pan[0] - e.xdata, self._pan[1] - e.ydata
            x0, x1 = self.ax_f.get_xlim()
            y1, y0 = self.ax_f.get_ylim()
            self.ax_f.set_xlim(x0 + dx, x1 + dx)
            self.ax_f.set_ylim(y1 + dy, y0 + dy)
            self.cv_f.draw_idle()
            return
        f = self._field_hit(e)
        if f is not None:
            x, y = self.plate.wells[self.shown].fields[f]
            n = self.plate.wells[self.shown].number
            self.status.set(f"F{f:04d} W{n:04d} ({self.plate.wells[self.shown].name}): stage x {x:.0f}, y {y:.0f} um from the well centre   "
                            f"{'(data in the opened folder)' if (n, f) in self._present else '(no data in the opened folder)'}")

    def _scroll_field(self, e) -> None:
        if self.plate is None or e.inaxes is not self.ax_f or e.xdata is None:
            return
        k = 0.8 if e.button == "up" else 1.25
        x0, x1 = self.ax_f.get_xlim()
        y1, y0 = self.ax_f.get_ylim()
        Rx, Ry = (v * 1.03 for v in self.plate.half_xy)
        nx0, nx1 = e.xdata - (e.xdata - x0) * k, e.xdata + (x1 - e.xdata) * k
        ny0, ny1 = e.ydata - (e.ydata - y0) * k, e.ydata + (y1 - e.ydata) * k
        if nx1 - nx0 > 2 * Rx or ny1 - ny0 > 2 * Ry:
            nx0, nx1, ny0, ny1 = -Rx, Rx, -Ry, Ry
        self.ax_f.set_xlim(nx0, nx1)
        self.ax_f.set_ylim(ny1, ny0)
        self.cv_f.draw_idle()
