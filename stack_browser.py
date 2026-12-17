# file: stack_browser.py
"""Quick-look browser for CQ1 acquisitions -- skim fields without writing stacks.

Two kinds of folder work:
  * Raw: the dataset folder you'd give the pipeline as ``base_path`` (the one
    containing ``Image\\``), or the Image folder itself. Per-plane TIFFs are
    indexed by filename only (Well/Field/Timepoint/Z/Channel, same pattern as
    ``ome_xml_assembler._FLAT_TOKEN``).
  * Stacks: a folder of already assembled multi-page (OME-)TIFFs such as the
    pipeline's ``Stacks\\`` (files directly in it or in ``W####\\`` subfolders).
    Only the headers are read up front; axes (T/Z/C) and channel names come
    from the file.
Planes are read on demand into an in-memory LRU cache. Files appear only where you save them (marks / crop / montage
CSVs, PNG / TIFF / video exports), plus one small page-position file per compressed stack in
%LOCALAPPDATA%\\CQ1_StackBrowser\\page_cache (cq1_data.page_cache_dir) and the folder of the last saved marks / crops
CSV in %LOCALAPPDATA%\\CQ1_StackBrowser\\last_save_folder.txt (SAVE_FOLDER_FILE).

Unlike `assemble_one_job`, the T token is kept as its own axis, so
time-lapse acquisitions (many T per field) can be browsed per timepoint.

Keys (click the image first so it has focus):
    Up / Down        previous / next field (list entry)
    Shift+Up / Down  previous / next well (slide)
    Left / Right     Z -1 / +1
    Ctrl + wheel     Z -1 / +1 (wheel up / down, mouse over the image)
    wheel            zoom the image at the cursor; drag (left when zoomed in, right / middle always) = pan; r = reset zoom
    PgUp / PgDn      T -1 / +1
    Space            toggle single plane <-> MIP over Z
    m                mark / unmark current field (+ T) as suitable
    z / t            play / stop through Z (switches MIP off) or T (respects MIP); button "Load all + ▶ T" (no key):
                     read every time point first (into memory, else a temporary file, play_temp.py), then play.
                     Button "Keep for fast reopening" (no key): save the MIPs on screen on this computer (on request
                     only; keep_mips.py); pressed again when all are kept: remove them
    p                well map window (needs the run's Map\ folder): all field footprints on the
                     stitched overview, click one to open it; marks show in gold
    w                plate window, OPENS BY ITSELF with the folder (2026-12-06; the well map does not)
                     (plate_view.py; needs MeasurementProtocol.xml + the MP_*.xml plate file, no Map\):
                     the 6 / 12 / 24 / 96 well plate, click a well to see its fields, click a field to open it;
                     slide holder runs (slide_holder.py): the 4 slide positions with their areas instead
    Fields list      well picker above it (always): the list shows only the fields of the chosen well / slide
    g                view "Channels of this image": one panel per channel of the current image
                     (+ a merge panel of the checked channels). In the stitched tile-scan view: one stitched
                     panel per channel of the whole scan; g again or s = merged scan
    o                view "All images in folder": one tile per image/field at this T, built from
                     the checked channels (click a tile to open it)
    a                auto contrast per channel from the image on screen (fluorescence: min = 25th percentile, max with
                     0.175 % saturated; brightfield: low / high %), then LOCKED:
                     the same min/max for every Z / T / field until you untick "lock" (Min/Max... = sliders)
    e                save the current image (or stitched tile scan) as a high-resolution PNG: one Z plane,
                     MIP of all Z or MIP of a Z range; checked channels, current colours and contrast
                     (Ortho view: the three panels with their cut lines, no dialog)
    d                measurement description panel
    r                whole image again (reset the zoom)
    s                view "Stitched tile scan": all tiles of the current field's multi-tile area, stitched
                     (click a tile to open it; m marks the whole scan)
    x                view "Ortho": XY with XZ above and YZ right (click / drag = move the cuts, wheel = zoom)
    v                cycle single image -> channels of this image -> Ortho -> all images -> tile scan
    c / u            crop picker on / off, undo the last box
    k / j            montage frame: keep / remove the view on screen, undo the last one kept
    f                save a video of a time course

Usage: ``python stack_browser.py [base_path]``, or double-click ``start_viewer.bat``.
"""
from __future__ import annotations

import copy
import csv
import os
import queue
import sys
import threading
import time
import traceback
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser
from tkinter import font as tkfont

import numpy as np
from tifffile import imread  # noqa: F401  used by tests as sb.imread
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

import re

try:  # well map (uses the vendored cq1map.acquisition); the browser works without it
    import roi_map
except Exception:  # pragma: no cover
    roi_map = None

try:  # plate view (2026-12-06): well plate grid + fields of a clicked well; the browser works without it
    import plate_view
except Exception:  # pragma: no cover
    plate_view = None

try:  # slide holder runs (2026-12-06): W = slide position, then area, then field
    import slide_holder
except Exception:  # pragma: no cover
    slide_holder = None

try:  # stitched tile-scan view
    import tile_scan
except Exception:  # pragma: no cover
    tile_scan = None


from cq1_data import (  # noqa: E402  (data layer, no GUI imports)
    CACHE_MB, IO_THREADS, LITE, Index, _read_plane,
    build_index, build_source, _find_stack_files,   # build_index: used by tests as sb.build_index
    read_measurement_description, mosaic_id, find_pages, time_points, format_elapsed, system_memory_mb,
)
import browse_extras  # noqa: E402  (recent folders, go to field, copy path, load marks, histogram: 2026-12-07)
import compare_view  # noqa: E402  (two fields side by side: 2026-12-07)
import ortho_clean  # noqa: E402  ('clean' in the Ortho view)
import ui_layout as ui  # noqa: E402  (colours and headed groups of the window)
import video_export  # noqa: E402  (frames + MP4 / TIFF writers for time-course videos)
import play_temp  # noqa: E402  (temporary file of 'Load all + play' for time courses that do not fit in memory)
import keep_mips  # noqa: E402  (MIP copies kept on request: 'Keep for fast reopening')
import montage_frames  # noqa: E402  (picked montage frames -> CSV)
STAMP_MODES = ["off", "elapsed", "date + time"]

# Folder of the last "Save crops..." / "Save marks..." (2026-11-29), kept across restarts in one small file on this computer.
# Tests that save must point this at a scratch file.
SAVE_FOLDER_FILE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                                "CQ1_StackBrowser", "last_save_folder.txt")
SEEN_FG = "#7d7f8a"   # Fields list: a field whose picture has already been on screen in this folder (2026-12-07)

# Standard MIP colours = mip_defaults.channel_colors of the stack pipeline (also its GUI default);
# read from its jobs_ome.json when that sits next to this folder, so both tools stay in sync.
# Colours past the 4th continue with mip_plotter's fallback palette.
_PIPELINE_JOBS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                              "CQ1_FieldtoStacks_parallel_MIP", "jobs_ome.json")
_MIP_COLORS = ["#0000FF", "#FF00FF", "#00FFFF", "#FFB000"]
_EXTRA_COLORS = ["#00FF00", "#FFFF00", "#FF0000", "#FFFFFF", "#FFA500"]


def _brightfield_channels(path: str, ch_names: Dict[int, str]) -> set:
    """Channel numbers that are brightfield / phase contrast: Method="BrightField" in the run's MeasurementProtocol.xml
    (looked for in the dataset folder and its parent), else a channel name containing 'bright'/'BF'/'phase'."""
    out = set()
    for d in (path, os.path.dirname(path.rstrip("\\/"))):
        xml = os.path.join(d, "MeasurementProtocol.xml")
        if os.path.isfile(xml):
            try:
                with open(xml, "r", encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read()
                for m in re.finditer(r'<icm:Channel\b[^>]*?icm:Number="(\d+)"[^>]*?icm:Method="([^"]*)"', txt):
                    if m.group(2) in ("BrightField", "PhaseContrast"):
                        out.add(int(m.group(1)))
            except Exception:
                pass
            break
    for c, n in (ch_names or {}).items():
        if re.search(r"bright|phase|(^|[\s_\-])bf($|[\s_\-])", str(n), re.I):
            out.add(c)
    return out


def _channel_wavelengths(path: str) -> Dict[int, int]:
    """Excitation wavelength (nm) per channel number from the run's MeasurementProtocol.xml (dataset folder or its parent):
    the channel's LightSourceParameter name, e.g. '488nm'. Brightfield ('Lamp') and anything unreadable are left out. (2026-11-27)"""
    out: Dict[int, int] = {}
    for d in (path, os.path.dirname(path.rstrip("\\/"))):
        xml = os.path.join(d, "MeasurementProtocol.xml")
        if os.path.isfile(xml):
            try:
                with open(xml, "r", encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read()
                for m in re.finditer(r"<icm:Channel\b([^>]*)>(.*?)</icm:Channel>", txt, re.S):
                    num = re.search(r'icm:Number="(\d+)"', m.group(1))
                    light = re.search(r'<icm:LightSourceParameter[^>]*icm:Name="(\d{3})\s*nm"', m.group(2))
                    if num and light:
                        out[int(num.group(1))] = int(light.group(1))
            except Exception:
                pass
            break
    return out


# Default colour by excitation wavelength (user 2026-11-27: colours automatically from the channel in the XML, not by channel order).
# Nearest line wins; a colour picked on the chip always overrides. Colours = the stain colours of cq1map.pretty FC_COLORS
# for the stain usually on that line in the
# 4-channel runs (C1..C4 = DAPI 405, NFH 488, MBP 561, BCAS1 640): DAPI blue (0.24, 0.35, 1.0) = #3D59FF (without cq1map's 0.55 underlay
# dimming), MBP magenta #FF00FF, BCAS1 cyan #00E6E6. 488 stays green (suits GFP / Citrine reporters; the NFH stain colour orange is in the palette).
WAVE_COLORS = [(405, "#3D59FF"), (488, "#00FF00"), (561, "#FF00FF"), (640, "#00E6E6")]


def wave_color(nm: int) -> str:
    return min(WAVE_COLORS, key=lambda wc: abs(wc[0] - nm))[1]


AUTO_OPEN_SCAN = False  # True = tile-scan datasets open in the stitched view instead of "Single image"


def _load_default_colors() -> List[str]:
    colors = _MIP_COLORS
    try:
        import json
        with open(_PIPELINE_JOBS, encoding="utf-8") as fh:
            cfg = json.load(fh).get("mip_defaults", {}).get("channel_colors")
        if cfg:
            colors = [str(c) for c in cfg]
    except (OSError, ValueError):
        pass
    return colors + [c for c in _EXTRA_COLORS if c.upper() not in {x.upper() for x in colors}]


DEFAULT_COLORS = _load_default_colors()

# Channel colour choices, named like napari's colormaps (2026-11-08). A colour is a hex tint (additive blend), except GRAY_R:
# an inverted ramp (high signal = dark on white). As soon as one channel is gray_r, composite() blends ALL channels
# subtractively on white (like stains on paper) -- meant for one channel, a mix of gray_r + colours is still well defined.
GRAY_R = "gray_r"
PALETTE = [("gray", "#ffffff"), ("gray_r", GRAY_R), ("green", "#00ff00"), ("magenta", "#ff00ff"), ("cyan", "#00ffff"),
           ("yellow", "#ffff00"), ("red", "#ff0000"), ("blue", "#0000ff"),
           ("bop orange", "#ff8000"), ("bop purple", "#a040ff"), ("bop blue", "#0080ff"),
           ("pipeline blue", "#0000ff"), ("pipeline amber", "#ffb000"),
           # figure stain colours (cq1map.pretty FC_COLORS), selectable on the chip
           ("figure orange (NFH)", "#ff9600"), ("figure magenta (MBP)", "#ff00ff"),
           ("figure cyan (BCAS1)", "#00e6e6"), ("figure blue (DAPI)", "#3d59ff")] + ui.MORE_COLOURS

# ----------------------------
# Dark theme
# ----------------------------
T = dict(bg="#0e0e12", panel="#16161c", widget="#22232b", hover="#2c2e38", border="#33343e",
         fg="#e9e9ee", muted="#8d8e9a", accent="#5aa9ff", accent_dim="#2f5f9e", mark="#ffd24a",
         image_bg="#050507")
UI_FONT = ("Segoe UI", 10)
MONO_FONT = ("Cascadia Mono", 10)


def apply_dark_theme(root: tk.Tk) -> None:
    """Style ttk (clam base) and the root window dark; tk-only widgets are styled where created."""
    root.configure(bg=T["bg"])
    root.option_add("*Font", UI_FONT)
    root.option_add("*TCombobox*Listbox*Background", T["widget"])
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=T["bg"], foreground=T["fg"], fieldbackground=T["widget"],
                bordercolor=T["border"], lightcolor=T["border"], darkcolor=T["border"],
                troughcolor=T["widget"], focuscolor=T["bg"], font=UI_FONT)
    s.configure("TFrame", background=T["bg"])
    s.configure("Panel.TFrame", background=T["panel"])
    s.configure("TLabel", background=T["bg"], foreground=T["fg"])
    s.configure("Muted.TLabel", background=T["bg"], foreground=T["muted"], font=("Segoe UI", 9))
    s.configure("Status.TLabel", background=T["panel"], foreground=T["muted"], padding=(10, 5),
                font=("Segoe UI", 9))
    s.configure("TButton", background=T["widget"], foreground=T["fg"], padding=(12, 5),
                borderwidth=1, relief="flat")
    s.map("TButton", background=[("pressed", T["accent_dim"]), ("active", T["hover"])],
          bordercolor=[("active", T["accent"])])
    s.configure("Accent.TButton", background=T["accent"], foreground="#06121f", padding=(14, 5))
    s.map("Accent.TButton", background=[("pressed", T["accent_dim"]), ("active", "#7dbcff")],
          foreground=[("pressed", "#ffffff")])
    s.configure("TCheckbutton", background=T["bg"], foreground=T["fg"], indicatorbackground=T["widget"],
                indicatorforeground="#06121f", upperbordercolor=T["border"], lowerbordercolor=T["border"],
                padding=(2, 3))
    s.map("TCheckbutton", background=[("active", T["bg"])], foreground=[("active", "#ffffff")],
          indicatorbackground=[("pressed", T["hover"]), ("selected", T["accent"]), ("!selected", T["widget"])],
          indicatorforeground=[("selected", "#06121f")])
    s.configure("Horizontal.TScale", background=T["accent"], troughcolor=T["widget"], bordercolor=T["border"],
                lightcolor=T["accent"], darkcolor=T["accent"])
    s.map("Horizontal.TScale", background=[("active", "#8cc4ff")], lightcolor=[("active", "#8cc4ff")],
          darkcolor=[("active", "#8cc4ff")])
    s.configure("TEntry", fieldbackground=T["widget"], foreground=T["fg"], insertcolor=T["fg"],
                padding=(6, 4), bordercolor=T["border"])
    s.map("TEntry", bordercolor=[("focus", T["accent"])])
    s.configure("TSpinbox", fieldbackground=T["widget"], foreground=T["fg"], insertcolor=T["fg"],
                arrowcolor=T["muted"], background=T["widget"], bordercolor=T["border"])
    s.map("TSpinbox", arrowcolor=[("active", T["accent"])], bordercolor=[("focus", T["accent"])])
    s.configure("TCombobox", fieldbackground=T["widget"], foreground=T["fg"], background=T["widget"],
                arrowcolor=T["muted"], insertcolor=T["fg"], bordercolor=T["border"])
    # clam paints a read-only box light grey by default: white text on it was unreadable
    s.map("TCombobox", fieldbackground=[("readonly", T["widget"])], foreground=[("readonly", T["fg"])],
          selectbackground=[("readonly", T["widget"])], selectforeground=[("readonly", T["fg"])],
          arrowcolor=[("active", T["accent"])], bordercolor=[("focus", T["accent"])])
    root.option_add("*TCombobox*Listbox*Foreground", T["fg"])
    s.configure("TSeparator", background=T["border"])


def _dark_title_bar(root: tk.Tk) -> None:
    """Ask Windows for a dark title bar (Win10 1809+/11); silently does nothing elsewhere."""
    try:
        import ctypes
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        on = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE: 20 on 2004+, 19 on older builds
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), ctypes.sizeof(on))
    except Exception:
        pass


def _slider(parent, var, from_, to, command, resolution: float = 1.0, length: int = 420, fmt: str = "{:g}",
            style: str = "", count: bool = False):
    """Themed slider with a value readout; returns (frame, ttk.Scale).

    `command()` fires on user changes. The value snaps to `resolution` (ttk.Scale itself is
    continuous), and the readout follows `var`, so programmatic changes show too.
    count=True (Z and T, 2026-11-30): the readout is position / number of positions (1-based, e.g. 3/25); `var` and the
    scale stay 0-based. It shows "–" until the range has been set.
    """
    frame = ttk.Frame(parent)

    def on_move(v):
        val = round(float(v) / resolution) * resolution
        var.set(int(val) if resolution >= 1 else round(val, 3))
        command()

    scale = ttk.Scale(frame, variable=var, from_=from_, to=to, orient="horizontal", length=length,
                      command=on_move, **({"style": style} if style else {}))
    scale.pack(side="left", fill="x", expand=True)
    lbl = ttk.Label(frame, style="Muted.TLabel", width=5, anchor="e")
    lbl.pack(side="left", padx=(6, 0))
    ranged = []   # count=True: set once the scale has a real range

    def show(*_):
        if not count:
            lbl.configure(text=fmt.format(var.get()))
        elif not ranged:
            lbl.configure(text="–")
        else:
            n = int(round(float(scale.cget("to")))) + 1
            i = min(max(int(var.get()), 0), n - 1) + 1
            lbl.configure(text=f"{i}/{n}", width=max(5, 2 * len(str(n)) + 1))

    def range_set(_event):
        ranged.append(True)
        show()

    if count:
        scale.bind("<<RangeChanged>>", range_set, add="+")   # sent by ttk.Scale.configure(from_ / to)
    var.trace_add("write", show)
    show()
    return frame, scale
GRID_TILE_PX = 768 if LITE else 1024   # grid panels are downsampled to at most this many px per side
THUMB_PX = 300 if LITE else 400        # overview thumbnails: at most this many px per side
DISPLAY_OVERSAMPLE = 1.0 if LITE else 1.25   # single view is composed at ~this x the canvas size (not full resolution)
if LITE and tile_scan is not None:
    tile_scan.MOSAIC_PX = 1600         # stitched tile-scan preview: smaller on weak computers (default 2600)
GRID_GAP = 6
PAN_DRAG_PX = 4   # a held left mouse button must move this many screen pixels before it pans instead of clicking

# ----------------------------
# Rendering
# ----------------------------

def _hex_to_rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)], dtype=np.float32)


# Tone curve per channel (added 2026-11-27, user: "more options to adjust brightness, like gamma ... especially for videos").
# Applied AFTER min/max (n = 0..1), so min and max keep their meaning: ("linear", 1) | ("gamma", g): n ** g, g < 1 lifts
# faint structures | ("asinh", k): asinh(k n) / asinh(k), k > 1 compresses a long bright tail (bright cells next to faint
# processes) more evenly than gamma. Display / export only; a non-linear curve is written into every file note.
TONE_CURVES = ("linear", "gamma", "asinh")
TONE_DEFAULT = {"linear": 1.0, "gamma": 0.6, "asinh": 10.0}


def norm_tone(tone) -> Tuple[str, float]:
    """A tone spec as (curve, value); anything unusable or neutral (gamma 1, asinh <= 0) becomes ('linear', 1)."""
    try:
        curve, val = tone
        val = float(val)
    except (TypeError, ValueError):
        return ("linear", 1.0)
    if curve == "gamma" and val > 0 and abs(val - 1.0) > 1e-9:
        return ("gamma", val)
    if curve == "asinh" and val > 0:
        return ("asinh", val)
    return ("linear", 1.0)


def apply_tone(n: np.ndarray, tone) -> np.ndarray:
    """In place on a float32 array already scaled to 0..1 (see TONE_CURVES)."""
    curve, val = norm_tone(tone)
    if curve == "gamma":
        np.power(n, val, out=n)
    elif curve == "asinh":
        n *= val
        np.arcsinh(n, out=n)
        n *= 1.0 / float(np.arcsinh(val))
    return n


def tone_text(tones: Dict[int, tuple], chans) -> str:
    """'' when every shown channel is linear, else e.g. 'tone C1 gamma 0.6, C2 linear' (for status lines and file notes)."""
    specs = {c: norm_tone(tones.get(c)) for c in chans}
    if all(s[0] == "linear" for s in specs.values()):
        return ""
    return "tone " + ", ".join(f"C{c} {s[0]}" + (f" {s[1]:g}" if s[0] != "linear" else "") for c, s in specs.items())


BF_UNDERLAY = 0.35   # brightfield in a merge with fluorescence: drawn at this brightness under it (user 2026-11-27: "dim grey underlay")


def composite(planes: List[np.ndarray], colors: List[str], p_low: float, p_high: float,
              as_uint8: bool = False, ranges: Optional[List[Optional[Tuple[float, float]]]] = None,
              tones: Optional[List] = None, underlay: Optional[List[bool]] = None) -> np.ndarray:
    """Percentile-normalize each channel and additively blend into an RGB image (float32 0..1, or uint8).

    Works in place on one (3, H, W) float32 buffer and only touches the colour components a channel actually has
    (blue/magenta/cyan/amber use 1-2 of 3), ~3x faster and far fewer temporaries than the earlier broadcast version;
    `as_uint8` returns the display-ready 8-bit image (a quarter of the memory and of the draw time).
    `ranges`: per plane a fixed (min, max) in intensity units (locked contrast) or None = this image's percentiles.
    `tones`: per plane a tone spec (see TONE_CURVES) or None = linear (the image is then byte-identical to before).
    `underlay`: per plane True = brightfield; when at least one other plane is in the merge, it is scaled to BF_UNDERLAY (dim grey
    under the fluorescence). Alone it is shown at full range."""
    h, w = planes[0].shape
    dim = (underlay is not None and any(underlay[:len(planes)]) and not all(underlay[:len(planes)]))
    on_white = GRAY_R in colors   # subtractive blend on white (see GRAY_R)
    acc = np.ones((3, h, w), np.float32) if on_white else np.zeros((3, h, w), np.float32)
    for i, (img, col) in enumerate(zip(planes, colors)):
        if ranges is not None and i < len(ranges) and ranges[i] is not None:
            lo, hi = ranges[i]
        else:
            sub = img[::4, ::4]  # percentiles on a subsample: plenty for display, much faster
            lo, hi = np.percentile(sub, [p_low, p_high])
        n = img.astype(np.float32)
        n -= lo
        n *= 1.0 / max(float(hi) - float(lo), 1e-6)
        np.clip(n, 0.0, 1.0, out=n)
        if tones is not None and i < len(tones) and tones[i] is not None:
            apply_tone(n, tones[i])
        if dim and i < len(underlay) and underlay[i]:
            n *= BF_UNDERLAY
        rgb3 = np.ones(3, np.float32) if col == GRAY_R else (1.0 - _hex_to_rgb(col) if on_white else _hex_to_rgb(col))
        for k, comp in enumerate(rgb3):
            if comp > 0:
                if on_white:
                    acc[k] -= n if comp >= 0.999 else n * comp
                else:
                    acc[k] += n if comp >= 0.999 else n * comp
    np.clip(acc, 0.0, 1.0, out=acc)
    if as_uint8:
        out = np.empty((h, w, 3), np.uint8)
        acc *= 255.0
        acc += 0.5
        for k in range(3):
            np.copyto(out[..., k], acc[k], casting="unsafe")
        return out
    return np.ascontiguousarray(np.moveaxis(acc, 0, -1))


# ---- orthogonal view (2026-11-28) ----
# Layout after the ZEN Ortho view (ZEISS LSM 880 manual, Ortho View: XZ section above the XY image, YZ section to its
# right; green line = XZ cut, red line = YZ cut, positions set by X / Y / Z) + the Tomo3D 'thickness' (ZEISS knowledge
# base, Ortho Display tab: a maximum intensity projection over the chosen line width). Z is drawn to scale (z step /
# pixel size) when the z step is known. CQ1: z step = PhysicalSizeZ of this field in the OME xml (never the stage PositionZ).
ORTHO_GAP = 6
ORTHO_LINE = {"xz": "#33FF33", "yz": "#FF3333", "z": "#4D8CFF"}   # green XZ cut, red YZ cut, blue Z plane


def ortho_sections(pages: List[np.ndarray], x: int, y: int, half: int = 0) -> Tuple[np.ndarray, np.ndarray]:
    """XZ section through row y (rows = Z planes, shape (n_z, W)) and YZ section through column x (columns = Z planes,
    shape (H, n_z)). half > 0: maximum over rows y-half..y+half / columns x-half..x+half (ZEN Tomo3D thickness)."""
    h, w = pages[0].shape
    y0, y1 = max(0, y - half), min(h, y + half + 1)
    x0, x1 = max(0, x - half), min(w, x + half + 1)
    xz = np.stack([p[y0:y1].max(axis=0) for p in pages])
    yz = np.stack([p[:, x0:x1].max(axis=1) for p in pages], axis=1)
    return xz, yz


def _down_axis(a: np.ndarray, step: int, axis: int) -> np.ndarray:
    """Block mean by `step` along one axis (remainder cropped, as tile_scan.downsample does on both axes)."""
    a = a.astype(np.float32)
    if step <= 1:
        return a
    n = a.shape[axis] // step * step
    a = np.take(a, np.arange(n), axis=axis)
    shp = list(a.shape)
    shp[axis:axis + 1] = [n // step, step]
    return a.reshape(shp).mean(axis=axis + 1)


def _z_index(n_z: int, rows: int) -> np.ndarray:
    """Plane shown in each of `rows` display rows (nearest plane; Z is drawn to scale, so a plane spans several rows)."""
    return np.minimum(((np.arange(rows) + 0.5) * n_z / rows).astype(int), n_z - 1)


def ortho_range(xy: np.ndarray, xz: np.ndarray, yz: np.ndarray, plow: float, phigh: float) -> Tuple[float, float]:
    """Unlocked contrast of one channel in the Ortho view (2026-11-29, user saw saturated XZ / YZ): the percentiles of the
    XY panel, with the maximum raised to the same percentile of XZ + YZ when that is higher. (Before: XY only, so a dim XY
    plane clipped up to 80 % of the section pixels.)"""
    lo, hi = np.percentile(xy[::4, ::4], [plow, phigh])
    side = np.percentile(np.concatenate([xz.ravel(), yz.ravel()]), phigh)
    return float(lo), float(max(hi, side))


def ortho_figure(xy: Dict[int, np.ndarray], xz: Dict[int, np.ndarray], yz: Dict[int, np.ndarray], chans: List[int],
                 colors: Dict[int, str], plow: float, phigh: float, rng: Dict, tones: Dict, bfs, step: int,
                 z_ratio: float, bg: str) -> Tuple[np.ndarray, dict]:
    """Compose the ortho layout. xy: full-res planes; xz (n_z, W) / yz (H, n_z): full-res sections. One contrast for all
    three panels: the given range, else ortho_range (XY percentiles, maximum raised for bright sections).
    Returns (uint8 RGB, layout {h, w, z_rows, n_z, g, step}); layout in display px."""
    c0 = chans[0]
    n_z = xz[c0].shape[0]
    xy_d = {c: tile_scan.downsample(xy[c], step) if (tile_scan and step > 1) else xy[c].astype(np.float32) for c in chans}
    h, w = xy_d[c0].shape
    z_rows = max(1, int(round(n_z * z_ratio / step)))
    zi = _z_index(n_z, z_rows)
    xz_d = {c: _down_axis(xz[c], step, 1)[:, :w][zi] for c in chans}
    yz_d = {c: _down_axis(yz[c], step, 0)[:h][:, zi] for c in chans}
    ranges = []
    for c in chans:
        r = rng.get(c)
        if r is None:
            r = ortho_range(xy_d[c], xz_d[c], yz_d[c], plow, phigh)
        ranges.append(r)
    kw = dict(as_uint8=True, ranges=ranges, tones=[tones.get(c) for c in chans], underlay=[c in bfs for c in chans])
    cols = [colors[c] for c in chans]
    p_xy = composite([xy_d[c] for c in chans], cols, plow, phigh, **kw)
    p_xz = composite([xz_d[c] for c in chans], cols, plow, phigh, **kw)
    p_yz = composite([yz_d[c] for c in chans], cols, plow, phigh, **kw)
    g = ORTHO_GAP
    out = np.empty((z_rows + g + h, w + g + z_rows, 3), np.uint8)
    out[:] = (_hex_to_rgb(bg) * 255 + 0.5).astype(np.uint8)
    out[:z_rows, :w] = p_xz
    out[z_rows + g:, :w] = p_xy
    out[z_rows + g:, w + g:] = p_yz
    return out, dict(h=h, w=w, z_rows=z_rows, n_z=n_z, g=g, step=step, ranges=dict(zip(chans, ranges)), xy=xy_d,
                    side={c: np.concatenate([xz_d[c].ravel(), yz_d[c].ravel()]).reshape(1, -1) for c in chans})


def field_z_steps(path: str, index) -> Tuple[Dict[Tuple[int, int], Tuple[float, float]], str]:
    """Per field (well, field): (z step um, pixel size x um) from PhysicalSizeZ / PhysicalSizeX, and where they come from.
    Raw planes: each field's <Image Name="W..(R..C..),A..,F.."> in the run's MeasurementResult.ome.xml (CQ1 rule: the stage
    PositionZ is NOT the z step; corrected metadata per field). Assembled stacks: the stack file's own OME-XML (may have its
    own Z step). A field without PhysicalSizeZ is left out (= z step unknown); never a made-up value."""
    out: Dict[Tuple[int, int], Tuple[float, float]] = {}
    try:
        first = next(iter(next(iter(next(iter(index.values())).values())).values()))[0][1]
    except Exception:
        return out, "no planes"
    if isinstance(first, tuple):   # Stacks\: one OME-TIFF per field
        import tifffile
        for key, tdict in index.items():
            try:
                ref = next(iter(next(iter(tdict.values())).values()))[0][1]
                with tifffile.TiffFile(ref[0]) as tf:
                    xml = tf.ome_metadata or ""
                pz, px = (re.search(rf'PhysicalSize{a}="([\d.]+)"', xml) for a in "ZX")
                if pz and px:
                    out[key] = (float(pz.group(1)), float(px.group(1)))
            except Exception:
                pass
        return out, "PhysicalSizeZ of the stack file's OME-XML"
    run = tile_scan.find_ome_dir(path) if tile_scan else None
    if not run:
        return out, "no MeasurementResult.ome.xml found"
    with open(os.path.join(run, "MeasurementResult.ome.xml"), "rb") as fh:
        xml = fh.read().decode("utf-8", "ignore")
    for m in re.finditer(r'<Image\b[^>]*\bName="W(\d+)\(R\d+C\d+\),A\d+,F(\d+)"', xml):
        nxt = xml.find("<Image", m.end())
        seg = xml[m.end(): nxt if nxt > 0 else len(xml)]
        pz, px = (re.search(rf'PhysicalSize{a}="([\d.]+)"', seg) for a in "ZX")
        if pz and px:
            out[(int(m.group(1)), int(m.group(2)))] = (float(pz.group(1)), float(px.group(1)))
    return out, "PhysicalSizeZ of this field in MeasurementResult.ome.xml"


_PRETTY = None


def _pretty():
    """cq1map.pretty (vendored in cq1map\\pretty.py; numpy + Pillow only): the 'clean' display (added 2026-11-27)."""
    global _PRETTY
    if _PRETTY is None:
        from cq1map import pretty
        _PRETTY = pretty
    return _PRETTY


SCAN_VIDEO_PX = 2200   # video of a stitched scan: the frame is made at the step that keeps it about this size or less
CLEAN_PER_TILE = True  # stitched scans with 'clean': clean every tile, then blend (was: clean the blended mosaic, which left the tiles'
#                        different backgrounds as lines at the borders, made visible by asinh 50; sibling-browser fork finding + CQ1 check 2026-11-27)


def clean_planes(planes: Dict[int, np.ndarray], um_per_px, settings) -> Dict[int, np.ndarray]:
    """Display only: top-hat haze removal (needs the pixel size) + Gaussian per channel (cq1map.pretty.clean). settings None = unchanged.
    Keys of `planes` are channel numbers; channels in settings.skip_ch (brightfield) are left untouched (2026-11-29, as in the
    sibling browser: the haze removal subtracts their bright background and leaves grain)."""
    if settings is None:
        return planes
    p = _pretty()
    skip = getattr(settings, "skip_ch", None) or set()
    return {c: (a if a is None or c in skip else p.clean(a, um_per_px, settings)) for c, a in planes.items()}


def _style_swatch(lbl, col: str, text=None) -> None:
    """Colour chip of a channel: the tint itself; gray_r (not a hex colour) is white with a black-to-white 'inverted' mark."""
    if col == GRAY_R:
        lbl.configure(bg="#ffffff", fg="#000000", text="inv", font=("Segoe UI", 7))
    else:
        lbl.configure(bg=col, text=text or "", fg="#ffffff")


def _to_u8(rgb: np.ndarray) -> np.ndarray:
    """Float 0..1 RGB -> uint8 (a quarter of the memory; matplotlib draws it faster). uint8 input passes through."""
    if rgb.dtype == np.uint8:
        return rgb
    return (np.clip(rgb, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


def grid_mosaic(tiles: List[np.ndarray], names: List[str]):
    """Lay RGB tiles out in a near-square grid; returns (mosaic, [(x, y, name), ...]) for labels."""
    n = len(tiles)
    cols = int(np.ceil(np.sqrt(n)))
    rows = int(np.ceil(n / cols))
    h, w = tiles[0].shape[:2]
    out = np.full((rows * h + (rows - 1) * GRID_GAP, cols * w + (cols - 1) * GRID_GAP, 3), 0.09, np.float32)
    labels = []
    for i, (tile, name) in enumerate(zip(tiles, names)):
        r, c = divmod(i, cols)
        y0, x0 = r * (h + GRID_GAP), c * (w + GRID_GAP)
        out[y0:y0 + tile.shape[0], x0:x0 + tile.shape[1]] = tile
        labels.append((x0 + 8, y0 + h - 8, name))  # bottom-left, clear of the title line
    return out, labels


class _ExportCancelled(Exception):
    """Raised inside the PNG export worker when the user pressed 'Cancel PNG export'."""


def export_peak_gb(h: int, w: int, n_ch: int) -> float:
    """Rough peak RAM of a PNG export of an h x w image with n_ch channels: one float32 plane per channel, the blend's
    num/den/out and composite's float32 accumulator (3 planes), the uint8 RGB."""
    return h * w * (4 * n_ch + 4 * 3 + 12 + 3) / 1e9


def _short_note(short: Dict[int, int], zi: int) -> str:
    """Status-line warning for channels whose Z stack ends before plane `zi` (0-based), e.g. a CQ1 camera dropout that
    truncated DAPI: those channels are shown blank there instead of repeating their last plane."""
    if not short:
        return ""
    parts = ", ".join(f"C{c} has only {n} z" for c, n in sorted(short.items()))
    return f"   |   ⚠ {parts}: blank at Z {zi + 1}"


CROP_UM_DEFAULT = 83.0   # side of a crop box in µm (2026-11-30); = 512 px, the former default, at 0.162 µm/px (CQ1 40x)

AUTO_SATURATED = 0.35   # % of pixels saturated by "Auto" (Fiji's default), split between both ends


def _thin(img: np.ndarray) -> np.ndarray:
    """Every 2nd row and column of a very large plane; pooled 1-D pixels ("Auto T/Z") are used as they are (2026-11-30:
    indexing them as a plane raised, so "Auto T/Z" failed above 4 million pooled pixels)."""
    return img[::2, ::2] if img.ndim == 2 and img.size > 4_000_000 else img


def auto_range(img: np.ndarray) -> Tuple[float, float]:
    """Fiji-style auto contrast of one channel: (min, max) with AUTO_SATURATED % of the pixels clipped."""
    sub = _thin(img)
    lo, hi = np.percentile(sub, [AUTO_SATURATED / 2, 100 - AUTO_SATURATED / 2])
    if hi <= lo:
        hi = lo + 1
    return float(lo), float(hi)


AUTO_FLOOR_PCT = 25.0   # "Auto": minimum of a fluorescence channel = this percentile (2026-11-29, "idea 1" of auto_multichannel)


def auto_button_range(img: np.ndarray, brightfield: bool, p_low: float, p_high: float) -> Tuple[float, float]:
    """The range "Auto" / "Auto T/Z" lock. Fluorescence: min = the AUTO_FLOOR_PCT percentile (darker background, so several
    channels do not add up to a pale merge; the dimmest pixels turn black), max as auto_range. Brightfield: its normal
    contrast (low % - high %)."""
    sub = _thin(img)
    if brightfield:
        lo, hi = np.percentile(sub, [p_low, p_high])
    else:
        lo, hi = np.percentile(sub, AUTO_FLOOR_PCT), auto_range(img)[1]
    return float(lo), float(max(hi, lo + 1))


def smooth_plane(img: Optional[np.ndarray], sigma) -> Optional[np.ndarray]:
    """Per-channel smoothing (display only): Gaussian of `sigma` CAMERA pixels on the full-resolution plane, before any
    resizing or 'clean'. sigma None / 0 = the plane unchanged."""
    if img is None or not sigma:
        return img
    return _pretty().gaussian(img, float(sigma))


def smooth_planes(planes: Dict[int, np.ndarray], smooth: Optional[Dict[int, float]]) -> Dict[int, np.ndarray]:
    """smooth_plane for every channel that has a sigma in `smooth` {channel: sigma}."""
    if not smooth:
        return planes
    return {c: smooth_plane(a, smooth.get(c)) for c, a in planes.items()}


def smooth_text(smooth: Optional[Dict[int, float]], chans) -> str:
    """'' or e.g. 'smoothed C2 sigma 1 px (Gaussian, camera pixels)' for the shown channels (status line, file notes)."""
    parts = [f"C{c} sigma {smooth[c]:g} px" for c in chans if smooth and smooth.get(c)]
    return f"smoothed {', '.join(parts)} (Gaussian, camera pixels)" if parts else ""


def smoothed_sections(pages, x: int, y: int, half: int, sigma) -> Tuple[np.ndarray, np.ndarray]:
    """ortho_sections of the smoothed planes without smoothing whole planes: per plane only the strip around the cut
    (the band plus the filter's reach of 3 sigma) is filtered, which gives the same values."""
    if not sigma:
        return ortho_sections(pages, x, y, half)
    reach = max(1, int(np.ceil(3 * sigma)))
    h, w = pages[0].shape
    y0, y1 = max(0, y - half), min(h, y + half + 1)
    x0, x1 = max(0, x - half), min(w, x + half + 1)
    ya, yb = max(0, y0 - reach), min(h, y1 + reach)
    xa, xb = max(0, x0 - reach), min(w, x1 + reach)
    xz = np.stack([smooth_plane(p[ya:yb], sigma)[y0 - ya:y1 - ya].max(axis=0) for p in pages])
    yz = np.stack([smooth_plane(p[:, xa:xb], sigma)[:, x0 - xa:x1 - xa].max(axis=1) for p in pages], axis=1)
    return xz, yz


def clean_legend(clean_s, haze: bool, nonlinear: bool) -> str:
    """cq1map.pretty.legend_text with its last sentence replaced (2026-11-29, user: "yes fix both"; as in the sibling browser):
    that sentence is figure's ("linear contrast per channel, 0 to the Nth percentile, the same for all panels of the
    figure; no gamma ...; DAPI not shown in the merge") and is not true here, where the range is each image's low % - high % or
    the locked range, a tone curve may be used and every ticked channel is shown. Range and tone are named in the same note."""
    txt = _pretty().legend_text(clean_s, haze=haze)
    head, marker, _tail = txt.partition("linear contrast per channel")
    if not marker:   # the other tool's wording changed: stop, never write an unchecked contrast sentence
        raise ValueError("cq1map.pretty.legend_text no longer has the expected contrast sentence; check clean_legend")
    contrast = ("contrast range per channel and tone curve as named in this note (non-linear, display only)" if nonlinear
                else "linear contrast per channel, range as named in this note; no gamma")
    txt = f"{head}{contrast}; no local contrast."
    skip = sorted(getattr(clean_s, "skip_ch", None) or ())
    if skip:
        txt += " Clean is not applied to brightfield channels (" + "+".join(f"C{c}" for c in skip) + ")."
    return txt


def own_ranges(planes: Dict[int, np.ndarray], p_low: float, p_high: float) -> Dict[int, Tuple[float, float]]:
    """'follow': each channel's low / high % of this frame, on the same [::4, ::4] subsample as composite() (so ±0 = unlocked display)."""
    out = {}
    for c, p in planes.items():
        lo, hi = np.percentile(p[::4, ::4], [p_low, p_high])
        out[c] = (float(lo), float(max(hi, lo + 1)))
    return out


def median_ranges(per_frame: List[Dict[int, Tuple[float, float]]], chans) -> Dict[int, Tuple[float, float]]:
    """'follow': per channel the median of the frames' own min and of their own max (frames without the channel are skipped)."""
    out = {}
    for c in chans:
        win = [r[c] for r in per_frame if c in r]
        if win:
            lo = float(np.median([w[0] for w in win]))
            out[c] = (lo, float(max(np.median([w[1] for w in win]), lo + 1)))
    return out


VIDEO_TONE_DEFAULT = ("asinh", 50.0)   # tone of fluorescence channels in videos unless "as on screen" is chosen (user 2026-11-27,
#                                        after comparing γ 0.6 / asinh 20 / asinh 50 on a faint live-reporter run: "make asinh 50 as default for videos")
FOLLOW_K_MAX = 5         # 'follow' on screen and in videos: median over ±k frames, k = 0..5
AUTO_ALL_MAX_FRAMES = 60  # "Auto T/Z": at most this many time points (spread evenly) ...
AUTO_ALL_Z_PER_T = 5      # ... and, in a single-plane view, this many Z planes per time point (spread evenly over the stack)


def _nice_bar_um(width_px: int, um_per_px: float) -> float:
    """Scale-bar length: the 'nice' value (1, 2, 5, 10 ...) closest to a fifth of the image width."""
    nice = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000]
    return min(nice, key=lambda v: abs(v - width_px * um_per_px / 5))


def burn_scale_bar(img: np.ndarray, um_per_px: float, label: bool = False) -> np.ndarray:
    """Draw a white scale bar (+ its length as text if `label`) into a uint8 image (H, W) or (H, W, 3), bottom-right
    (for PNG export). The length is `_nice_bar_um(width, um_per_px)`; without the label it is in the file name/metadata."""
    from PIL import Image, ImageDraw, ImageFont
    h, w = img.shape[:2]
    length = _nice_bar_um(w, um_per_px)
    px = length / um_per_px
    pil = Image.fromarray(img)
    d = ImageDraw.Draw(pil)
    white = 255 if img.ndim == 2 else (255, 255, 255)
    margin = max(4, round(min(h, w) * 0.03))
    thick = max(2, round(w * 0.006))
    x1, y1 = w - margin, h - margin
    x0, y0 = x1 - px, y1 - thick
    d.rectangle([x0, y0, x1, y1], fill=white)
    if not label:
        return np.asarray(pil)
    try:
        font = ImageFont.truetype("arial.ttf", max(10, round(w * 0.022)))
    except OSError:
        font = ImageFont.load_default()
    text = f"{length:g} µm" if length < 1000 else f"{length / 1000:g} mm"
    l, t, r, b = d.textbbox((0, 0), text, font=font)
    d.text(((x0 + x1) / 2 - (r - l) / 2 - l, y0 - thick - (b - t) - t), text, fill=white, font=font)
    return np.asarray(pil)


def save_image(path: str, img: np.ndarray, um_per_px: Optional[float], note: str) -> None:
    """Write the export by file extension: `.tif` / `.tiff` = an ImageJ TIFF (8-bit grey or RGB) whose pixel size Fiji
    reads (resolution in px/µm + unit 'micron' in the ImageJ metadata; PNG pixel sizes are ignored by Fiji), else PNG."""
    if os.path.splitext(path)[1].lower() in (".tif", ".tiff"):
        import tifffile
        kw = {}
        if um_per_px:
            kw["resolution"] = (1.0 / um_per_px, 1.0 / um_per_px)
        tifffile.imwrite(path, img, imagej=True, photometric="rgb" if img.ndim == 3 else "minisblack",
                         metadata={"unit": "micron" if um_per_px else "pixel", "Info": note}, **kw)
        return
    save_png(path, img, um_per_px, note)


def save_png(path: str, img: np.ndarray, um_per_px: Optional[float], note: str) -> None:
    """Write an 8-bit PNG (grey or RGB) with the pixel size as resolution (DPI) and a text note."""
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_text("Description", note)
    if um_per_px:
        info.add_text("PixelSize_um", f"{um_per_px:.6g}")
    kw = {"dpi": (25400.0 / um_per_px,) * 2} if um_per_px else {}
    Image.fromarray(img).save(path, pnginfo=info, **kw)


# ----------------------------
# GUI
# ----------------------------

class MapWindow:
    """Separate window with the stitched well overview and every field's footprint on it.

    Built with the vendored cq1map library (see roi_map.py). Footprint colours: red = field with images,
    grey = in the protocol but not in the opened data, gold = marked, blue = currently shown.
    Left click opens a field, wheel zooms at the cursor, right/middle drag pans.
    """

    def __init__(self, parent: tk.Tk, on_pick, on_close):
        self.on_pick, self.on_close = on_pick, on_close
        self.top = tk.Toplevel(parent)
        self.top.configure(bg=T["bg"])
        self.top.protocol("WM_DELETE_WINDOW", self.close)
        self.fig = Figure(facecolor=T["image_bg"])
        self.ax = self.fig.add_axes([0.01, 0.01, 0.98, 0.98])
        self.ax.set_axis_off()
        self.canvas = FigureCanvasTkAgg(self.fig, master=self.top)
        w = self.canvas.get_tk_widget()
        w.configure(bg=T["image_bg"], highlightthickness=0)
        w.pack(fill="both", expand=True)
        self.status = tk.StringVar(value="")
        ttk.Label(self.top, textvariable=self.status, style="Status.TLabel").pack(fill="x")
        self.wm = None
        self.well: Optional[int] = None
        self.rects: Dict[int, object] = {}   # field -> its Rectangle patch
        self._pan = None
        self._sized = False
        self.title_of = lambda well: f"Well map - well {well}"   # the browser replaces it for slide holder runs
        self.canvas.mpl_connect("button_press_event", self._press)
        self.canvas.mpl_connect("button_release_event", lambda e: setattr(self, "_pan", None))
        self.canvas.mpl_connect("motion_notify_event", self._motion)
        self.canvas.mpl_connect("scroll_event", self._scroll)
        _dark_title_bar(self.top)

    def close(self) -> None:
        self.top.destroy()
        self.on_close()

    def alive(self) -> bool:
        try:
            return bool(self.top.winfo_exists())
        except tk.TclError:
            return False

    def show_map(self, well: int, wm) -> None:
        from matplotlib.patches import Rectangle
        self.well, self.wm = well, wm
        self.ax.clear()
        self.ax.set_axis_off()
        self.ax.imshow(wm.img, cmap="gray", interpolation="bilinear")
        self.rects = {}
        fw, fh = wm.field_px
        for f, (cx, cy) in wm.boxes.items():
            r = Rectangle((cx - fw / 2, cy - fh / 2), fw, fh, fill=True)
            self.ax.add_patch(r)
            self.rects[f] = r
            self.ax.text(cx, cy - fh / 2 - 2, f"F{f}", color=T["mark"], fontsize=7, ha="center", va="bottom",
                         clip_on=True)
        h, w = wm.img.shape
        self.ax.set_xlim(0, w)
        self.ax.set_ylim(h, 0)
        self.ax.set_aspect("equal")
        self.top.title(self.title_of(well))
        if not self._sized:  # size the window to the map's shape once
            self._sized = True
            sh = self.top.winfo_screenheight()
            hh = min(sh - 140, 950)
            ww = int(min(max(hh * w / h + 20, 420), 1200)) if h >= w else 1100
            if h < w:
                hh = int(min(max(ww * h / w + 60, 360), sh - 140))
            self.top.geometry(f"{ww}x{hh}+40+40")
        self.canvas.draw_idle()

    def update(self, current: Optional[int], present: set, marked: set) -> None:
        """Recolour footprints: `current` field, `present` (has data), `marked` (user marks)."""
        if not self.rects:
            return
        for f, r in self.rects.items():
            if f == current:
                r.set(edgecolor=T["accent"], facecolor=T["accent"], alpha=1.0, linewidth=2.2)
                r.set_facecolor((*self._rgb(T["accent"]), 0.30))
            elif f in marked:
                r.set_edgecolor(T["mark"])
                r.set_facecolor((*self._rgb(T["mark"]), 0.35))
                r.set_linewidth(1.8)
            elif f in present:
                r.set_edgecolor("#ff5a5a")
                r.set_facecolor((1, 0.35, 0.35, 0.06))
                r.set_linewidth(1.1)
            else:
                r.set_edgecolor("#6b6c76")
                r.set_facecolor((0.4, 0.4, 0.45, 0.04))
                r.set_linewidth(0.8)
        n_marked = len([f for f in marked if f in self.rects])
        self.status.set(f"Well {self.well}: {len(self.rects)} fields in protocol, {len(present)} with data, "
                        f"{n_marked} marked   |   click = open · wheel = zoom · right-drag = pan")
        if current in self.wm.boxes:  # keep the current field in view if the user has zoomed in
            cx, cy = self.wm.boxes[current]
            (x0, x1), (y1, y0) = self.ax.get_xlim(), self.ax.get_ylim()
            if not (x0 <= cx <= x1 and y0 <= cy <= y1):
                dx, dy = cx - (x0 + x1) / 2, cy - (y0 + y1) / 2
                self.ax.set_xlim(x0 + dx, x1 + dx)
                self.ax.set_ylim(y1 + dy, y0 + dy)
        self.canvas.draw_idle()

    @staticmethod
    def _rgb(hex_color: str):
        return tuple(int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))

    # ---- interaction ----
    def _press(self, e) -> None:
        if e.inaxes is not self.ax or e.xdata is None:
            return
        if e.button in (2, 3):
            self._pan = (e.xdata, e.ydata)
        elif e.button == 1 and self.wm is not None:
            fw, fh = self.wm.field_px
            hits = [(abs(e.xdata - cx) / fw + abs(e.ydata - cy) / fh, f) for f, (cx, cy) in self.wm.boxes.items()
                    if abs(e.xdata - cx) <= fw * 0.65 and abs(e.ydata - cy) <= fh * 0.65]
            if hits:
                self.on_pick(self.well, min(hits)[1])

    def _motion(self, e) -> None:
        if self._pan is None or e.inaxes is not self.ax or e.xdata is None:
            return
        dx, dy = self._pan[0] - e.xdata, self._pan[1] - e.ydata
        x0, x1 = self.ax.get_xlim()
        y1, y0 = self.ax.get_ylim()
        self.ax.set_xlim(x0 + dx, x1 + dx)
        self.ax.set_ylim(y1 + dy, y0 + dy)
        self.canvas.draw_idle()

    def _scroll(self, e) -> None:
        if e.inaxes is not self.ax or e.xdata is None or self.wm is None:
            return
        k = 0.8 if e.button == "up" else 1.25
        x0, x1 = self.ax.get_xlim()
        y1, y0 = self.ax.get_ylim()
        h, w = self.wm.img.shape
        nx0, nx1 = e.xdata - (e.xdata - x0) * k, e.xdata + (x1 - e.xdata) * k
        ny0, ny1 = e.ydata - (e.ydata - y0) * k, e.ydata + (y1 - e.ydata) * k
        if nx1 - nx0 > w * 1.05 or ny1 - ny0 > h * 1.05:  # don't zoom out past the whole map
            nx0, nx1, ny0, ny1 = 0, w, 0, h
        self.ax.set_xlim(nx0, nx1)
        self.ax.set_ylim(ny1, ny0)
        self.canvas.draw_idle()


class StackBrowser:
    remember_recent = False   # main() sets it: opened folders go into the "Recent folders" list

    def __init__(self, root: tk.Tk, initial_path: str = ""):
        """Set up the window state (Tk variables, caches, per-view layout and mouse state), build the widgets (_build), bind the
        keys, start the result poll (_poll) and load `initial_path` when one is given."""
        self.root = root
        root.title("CQ1 Stack Browser (quick look)")
        root.geometry("1400x900")

        self.cache = play_temp.PlayCache()   # PlaneCache + the temporary file of 'Load all' for what does not fit
        self._ra_token = None               # what the read-ahead of the unticked channels belongs to (_read_ahead_channels)
        self._ra_lock = threading.Lock()    # one such read-ahead at a time
        self.index: Index = {}
        self.keys: List[Tuple[int, int]] = []
        self.holder = None                       # slide_holder.SlideHolder of a slide holder run, else None (well plate)
        self.shown: List[Tuple[int, int]] = []   # the keys in the Fields list = the fields of the chosen well
        self.well_var = tk.StringVar(value="")
        self.channels: List[int] = []
        # (W, F, T, Z) -> "field" | "scan"; Z = 1-based plane, 0 = the MIP (a mark is for exactly what was on screen)
        self.marks: Dict[Tuple[int, int, int, int], str] = {}
        self._saved_marks: Dict[Tuple[int, int, int, int], str] = {}   # marks as last written to a CSV
        # crop picker (2026-11-08): boxes of a fixed size on the single image, a separate list and CSV (the marks above are
        # unchanged). One dict per box: well, field, t, y0, x0, size (full-resolution px), kind, n_z, chans.
        self.crops: List[dict] = []
        self._saved_crops: List[dict] = []                               # as last written to a CSV
        self.crop_var = tk.BooleanVar(value=False)                       # crop mode on / off (key c)
        self.crop_px = tk.IntVar(value=512)                              # box size in full-resolution pixels
        self.crop_um = tk.StringVar(value=f"{CROP_UM_DEFAULT:g}")        # box side in µm, used when the pixel size is known
        # which folder load is current: answers of earlier loads' threads are dropped (_poll); what the picture on screen shows
        self._load_no = 0
        self._asked: tuple = (0, None)               # (generation, _view_id) of the picture being made
        self._screen_view: Optional[tuple] = None    # _view_id of the picture on screen
        self.crop_kind = tk.StringVar(value="positive")                  # positive (structure in it) | empty (none)
        self._crop_geom = None                                           # (full h, full w, display step) of the image shown
        self._crop_artists: list = []
        self._crop_prev = None                                           # dashed preview box that follows the mouse
        self._crop_t = 0.0
        # montage frames (2026-11-27): views kept for a figure montage (key k), a list and a CSV of their own
        self.frames: List[dict] = []
        self._saved_frames: List[dict] = []                              # as last written to a CSV
        self._frames_picked = 0                                          # running number: order of picking
        self._shown = None                                               # what the single image on screen is made of
        self._partial = False                                            # it still waits for channels (_post_partial)
        self._frame_artists: list = []
        self._loaded_path = ""                                           # folder whose data is shown
        # marks of another source of the same run that could not be mapped onto the open one (raw tiles <-> Stacks\):
        # folder -> {"marks", "sources", "saved"}; they come back when that folder is opened again and are saved too
        self._parked: Dict[str, dict] = {}
        self._carry = None          # snapshot of the previous source's marks while the next one loads
        self._origin = None         # last carry: {path, to, orig marks, derived: new mark -> {original marks}}
        self._scan_done = False     # scan info for the current load has arrived (needed to map tiles <-> mosaics)
        self.ch_names: Dict[int, str] = {}
        self.sources: Dict[Tuple[int, int], str] = {}  # stacks mode: key -> stack file
        self.mode = "raw"
        self._results: "queue.Queue" = queue.Queue()
        self._gen = 0  # bumped per render request; stale results are dropped
        self._walk_keys = None                 # compressed stacks waiting for the background page walk
        self._times_info: Dict[tuple, object] = {}   # field -> time_points(...) result, or "loading"
        self._view_info = None                 # (field, T) of the single image / channels view being rendered
        self._stamp_artist = None
        self._stamp_note = ""
        self._load_warnings: List[str] = []
        self.seen: set = set()        # (well, field) whose picture has been on screen in this folder
        self._seen_folder = ""
        self.compare = None           # compare_view.CompareView, built when first switched on
        self._compare_shown = False   # True while it stands in place of the main picture
        self._walk_stop = threading.Event()    # set when another folder is loaded / the window closes
        self._im = None
        self._screen_item = None               # what the picture asked for belongs to (_item_asked)
        self._blank = False                    # True: another item was asked for, the old picture is hidden

        self.path_var = tk.StringVar(value=initial_path)
        self.t_var = tk.IntVar(value=0)
        self.z_var = tk.IntVar(value=0)
        self.mip_var = tk.BooleanVar(value=False)  # single Z plane by default; the MIP is opt-in (checkbox / space)
        self.plow_var = tk.DoubleVar(value=1.0)
        self.phigh_var = tk.DoubleVar(value=99.8)
        # 'clean' display (2026-11-27, cq1map.pretty recipe): top-hat haze removal + Gaussian, display / export only
        self.clean_var = tk.BooleanVar(value=False)
        self.clean_bg_var = tk.StringVar(value="25")      # top-hat radius, um
        self._clean_now = None                            # settings of the last render (read on the Tk thread), used by exports
        # tone curve per channel (2026-11-27): channel -> (curve, value), missing = linear; 'γ' entry in the contrast row
        # sets gamma for ALL channels, the Min/Max window sets curve and value per channel
        self.ch_tone: Dict[int, Tuple[str, float]] = {}
        # per-channel smoothing (2026-11-29): channel -> Gaussian sigma in camera pixels (missing = off), boxes in the channel list
        self.ch_smooth: Dict[int, float] = {}
        self.ch_smooth_vars: Dict[int, tk.StringVar] = {}
        self._smooth_sig: Dict[int, tuple] = {}
        self._channel_waves: Dict[int, int] = {}
        self._smooth_now: Dict[int, float] = {}   # smoothing of the last render, used by exports (as _clean_now)
        self.gamma_var = tk.StringVar(value="1")          # value of the tone for all channels (γ or asinh k)
        self.tone_kind_var = tk.StringVar(value="γ")       # "γ" | "asinh" (drop-down before the value field)
        # contrast: off = every image scaled by its own low/high % (default); on = fixed per-channel min/max
        # (set by "Auto" from the image on screen, or by hand in the Min/Max window) so images are comparable
        self.lock_var = tk.BooleanVar(value=False)
        # 'follow' on screen (user 2026-11-27): contrast = median of the own low / high % of the frames T-k .. T+k (like the follow video)
        self.follow_var = tk.BooleanVar(value=False)
        self.follow_k_var = tk.IntVar(value=2)
        self._own_rng: Dict = {}      # ((view signature), T) -> {channel: (lo, hi)} of that frame, for 'follow'
        self._auto_all_gen = 0        # "Auto T/Z" run counter (a newer press or a field change drops an older result)
        self.fixed_contrast: Dict[int, Tuple[float, float]] = {}   # channel -> (min, max), intensity units
        # channel -> (source mode, channel name) the range was set for: a lock must not move to another stain when a
        # folder with different channels is opened (raw C# and stack channels need not match, e.g. d75: 5 raw / 4 stack)
        self._fixed_sig: Dict[int, Tuple[str, str]] = {}
        self._chan_max: Dict[int, float] = {}                        # channel -> brightest value seen (slider range)
        self._last_planes: Dict[int, np.ndarray] = {}                # channel -> plane last shown (for Auto)
        self.contrast_win = None
        self.status_var = tk.StringVar(value="Choose a dataset folder and click Load.")
        self.ch_vars: Dict[int, tk.BooleanVar] = {}
        self.ch_colors: Dict[int, str] = {}
        self._picked_colors: set = set()        # channels whose colour was picked on the chip (beats the XML colour)
        self._bf: set = set()                   # brightfield / phase channels of the open folder (from the XML)
        self._channel_waves: Dict[int, int] = {}  # excitation nm per channel from MeasurementProtocol.xml (2026-11-27)
        self.fps_var = tk.DoubleVar(value=5.0)
        self.loop_var = tk.BooleanVar(value=True)
        self.play_axis: Optional[str] = None  # None | "z" | "t"
        self._play_id = None
        self._tick_t = 0.0   # when the frame being loaded was asked for by Play (so the fps pause counts the loading time)
        self._play_have: Optional[Tuple[int, int]] = None   # Play T: (time points in memory, time points of the loop)
        self._play_win: Dict = {}   # Play T + clean MIP: {(field, channels, n): in-focus window (z0, z1)} of the first played frame
        self._preload: Optional[dict] = None   # a running 'Load all, then play' (id, stop event, what it was started for)
        self._preload_id = 0
        self._preload_last = ""     # why the last 'Load all' ended, appended once to the next status line
        # View mode: "single" image, "channels" = one panel per channel of the current image,
        # "all" = one tile per image (field) in the folder. grid_var/overview_var mirror it
        # (kept as the flags the render code reads); change it only through _set_view().
        self.view_var = tk.StringVar(value="single")
        # What the View radio buttons show. Differs from view_var in one case: channel panels of a stitched tile scan
        # (view_var "scan" + grid_var on, radio "channels"), 2026-12-10.
        self.view_radio_var = tk.StringVar(value="single")
        # Ortho view (2026-11-28): cut position per image (full-res x, y), thickness of the cut lines in px, last layout,
        # drag state (panel the drag started in), z steps per field (read once per folder)
        self._ortho_xy: Dict[tuple, List[int]] = {}
        self._ortho_geo: Optional[dict] = None
        self._ortho_artists: list = []
        self._ortho_drag: Optional[str] = None   # panel a left drag started in
        self._ortho_inflight = 0.0               # time a drag render was started (0 = none in flight)
        self._ortho_pending = False              # the mouse moved on while that render was running
        self._ortho_box: Dict[tuple, tuple] = {} # zoomed region per image (x0, y0, x1, y1 full-res px)
        self._ortho_pan0 = None                  # (box, full px per screen px, x, y) at a right / middle press
        self._ortho_zsteps: Optional[tuple] = None
        self.ortho_thick_var = tk.StringVar(value="1")
        self.grid_var = tk.BooleanVar(value=False)
        self.grey_var = tk.BooleanVar(value=False)
        self.merge_var = tk.BooleanVar(value=True)   # channels view: extra merge panel of the checked channels
        self.scale_var = tk.BooleanVar(value=True)   # scale bar on the image (single / channels / tile-scan views)
        self.tilenum_var = tk.BooleanVar(value=True)   # F1, F2 ... on the stitched picture (off: only marked "* F3")
        self._play_place: Optional[tuple] = None     # Play T of a tile scan: ((folder, well, area), T whose positions are used)
        self._zoom_item: Optional[tuple] = None      # the tile scan of the picture on screen (its zoom is kept)
        self.voxel = None                            # (z, y, x) um, from the OME-XML; None = unknown
        self._bar_artists: list = []
        self._last_um = None
        self._tile_texts: list = []
        self.proj: Index = {}  # CQ1 Projection\ planes (raw mode): (W,F) -> T -> C -> [(0, path)]
        self.overview_var = tk.BooleanVar(value=False)
        self._thumbs: Dict[tuple, np.ndarray] = {}  # (key, T, C) -> downsampled plane, RAM only
        self._ov_layout = None  # (cols, tile_h, tile_w, [key per tile]) of the last overview sheet
        self.roi_info = None  # roi_map.RoiInfo of the opened run (None: no MeasurementProtocol/Map found)
        self.well_maps: Dict[int, object] = {}  # well -> roi_map.WellMap (RAM only)
        self._map_loading: set = set()
        self._map_errors: Dict[int, Exception] = {}  # well -> why its Map could not be built (no retry at every redraw)
        self.map_win: Optional[MapWindow] = None
        self.plate_win = None                  # plate_view.PlateWindow
        self.plate = None                      # plate_view.Plate of the opened run (read when the window is first opened)
        self.plate_run: Optional[str] = None   # run folder with MeasurementProtocol.xml above the opened folder
        self.plate_var = tk.BooleanVar(value=False)
        self.map_var = tk.BooleanVar(value=False)
        # measurement description (MeasurementDescription.xml of the run): shown in a panel above the image, off by default
        self.desc_var = tk.BooleanVar(value=False)
        self._desc = None        # (xml path, [(date, user, text)]) | None = no file | "loading"
        self.scan_info = None  # tile_scan.ScanInfo: multi-tile areas of the run (None: single fields only)
        self._scan_geo: Dict[tuple, object] = {}  # (grid, T, step) -> tile_scan.Geometry (measured only)
        self._scan_layout = None  # (well, {field: (x0, y0, x1, y1)}) of the last stitched image, for clicks
        self.view_radios: Dict[str, ttk.Radiobutton] = {}

        apply_dark_theme(root)
        self._ortho_cleaner = ortho_clean.OrthoClean()   # cleaned planes of the Ortho picture ('clean')
        try:  # own window icon instead of Tk's feather (default=True: also for the map window)
            import base64
            from cq1_icon import png_bytes
            self._icons = [tk.PhotoImage(data=base64.b64encode(png_bytes(s))) for s in (64, 32)]
            root.iconphoto(True, *self._icons)
        except Exception:
            pass
        self._build()
        root.protocol("WM_DELETE_WINDOW", self._on_close)   # ask about unsaved marks first
        _dark_title_bar(root)
        root.after(50, self._poll)
        if initial_path:
            root.after(100, self._load)

    # ---- layout ----
    def _build(self) -> None:
        """Create all widgets. Layout B (2026-11-29): dataset bar on top; left column = fields, mark and crop, montage and
        export, open in; middle = image with View, Z and time (and the Ortho row) under it; right column = channels,
        brightness and contrast, image enhancement; status line at the bottom. Then the mouse handlers and key bindings.
        The PACK ORDER matters: what is packed first keeps its space and the image takes what is left. (2026-11-29: the
        image asked for ~800 px, was packed before the status line and pushed it off a 1536 x 889 window.)"""
        ui.add_styles(self.root, T)
        top = ttk.Frame(self.root, padding=(8, 8, 8, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Dataset:").pack(side="left")
        ttk.Entry(top, textvariable=self.path_var, style="Slim.TEntry").pack(side="left", fill="x", expand=True, padx=4)
        self.recent_btn = ttk.Button(top, text="Recent folders ▾", style="Grey.TButton", command=self._show_recent)
        self.recent_btn.pack(side="left", padx=(0, 4))
        ttk.Button(top, text="Browse...", style="Grey.TButton", command=self._browse).pack(side="left")
        ttk.Button(top, text="Load", style="Look.TButton", command=self._load).pack(side="left", padx=(6, 0))
        ttk.Label(self.root, textvariable=self.status_var, anchor="w", style="Status.TLabel").pack(side="bottom", fill="x")

        body = ttk.Frame(self.root, padding=(8, 2, 8, 6))
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        left.pack(side="left", fill="y", padx=(0, 8))
        right = ttk.Frame(body)
        right.pack(side="right", fill="y", padx=(8, 0))
        middle = ttk.Frame(body)
        middle.pack(side="left", fill="both", expand=True)
        self._build_left(left)
        self._build_look(right)
        under = ttk.Frame(middle)                    # packed before the image: keeps its height
        under.pack(side="bottom", fill="x")
        under.columnconfigure(0, weight=1)
        self._build_under_image(under)

        # measurement description panel (read-only, selectable text); packed above the image only while switched on
        self.desc_text = tk.Text(middle, height=3, wrap="word", font=MONO_FONT, bg=T["panel"], fg=T["fg"],
                                 insertbackground=T["fg"], highlightthickness=1, highlightbackground=T["border"],
                                 bd=0, relief="flat", padx=6, pady=4)
        self.desc_text.configure(state="disabled")

        self.fig = Figure(figsize=(8, 8), facecolor=T["image_bg"])
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set_axis_off()
        self.canvas = FigureCanvasTkAgg(self.fig, master=middle)
        w = self.canvas.get_tk_widget()
        w.configure(bg=T["image_bg"], highlightthickness=1, highlightbackground=T["border"],
                    highlightcolor=T["accent"])
        w.pack(side="top", fill="both", expand=True, pady=(0, 5))
        # add="+" (2026-11-08): without it this REPLACES matplotlib's own <Button-1> binding on the same widget, so a real left click
        # never reached button_press_event (clicks on tiles and crop boxes did nothing; only handler calls in tests worked)
        w.bind("<Button-1>", lambda e: w.focus_set(), add="+")
        # zoom / pan of the main image: wheel = zoom at the cursor, drag = pan (left only when zoomed in, right / middle always),
        # r = reset. (Ctrl + wheel is Z and has its own, more specific Tk binding.)
        # A left click acts on RELEASE (_pan_release -> _on_canvas_click), only if the mouse did not drag (2026-11-08).
        self._pan = None         # (xdata, ydata, x px, y px, button) of the press, while a button is held on the image
        self._pan_moved = False  # True once the held mouse has actually moved the image
        self.canvas.mpl_connect("scroll_event", self._zoom_scroll)
        self.canvas.mpl_connect("button_press_event", self._pan_press)
        self.canvas.mpl_connect("motion_notify_event", self._pan_motion)
        self.canvas.mpl_connect("button_release_event", self._pan_release)
        # where the mouse is over the image: `m` in the all-images sheet marks the tile under it
        self._hover = None
        self._sel_box = None   # outline of the list-selected field's tile in the all-images sheet
        self.canvas.mpl_connect("motion_notify_event", self._track_hover)
        self.canvas.mpl_connect("figure_leave_event", lambda e: setattr(self, "_hover", None))
        self.canvas.mpl_connect("motion_notify_event", self._crop_motion)   # preview box in crop mode

        for seq, fn in [("<Up>", lambda e: self._step_list(-1)), ("<Down>", lambda e: self._step_list(1)),
                        ("<Shift-Up>", lambda e: self._step_well(-1)), ("<Shift-Down>", lambda e: self._step_well(1)),
                        ("<Left>", lambda e: self._step(self.z_var, self.z_scale, -1)),
                        ("<Right>", lambda e: self._step(self.z_var, self.z_scale, 1)),
                        ("<Prior>", lambda e: self._step(self.t_var, self.t_scale, -1)),
                        ("<Next>", lambda e: self._step(self.t_var, self.t_scale, 1)),
                        ("<space>", lambda e: (self.mip_var.set(not self.mip_var.get()), self._render())),
                        ("m", lambda e: self._toggle_mark()),
                        ("c", lambda e: self._toggle_crop_mode()),
                        ("u", lambda e: self._undo_crop()),
                        ("k", lambda e: self._toggle_frame()),
                        ("j", lambda e: self._undo_frame()),
                        ("z", lambda e: self._toggle_play("z")),
                        ("t", lambda e: self._toggle_play("t")),
                        ("g", lambda e: self._set_view("channels" if not self.grid_var.get() else
                                                       "scan" if self.view_var.get() == "scan" else "single")),
                        ("o", lambda e: self._set_view("single" if self.view_var.get() == "all" else "all")),
                        ("s", lambda e: self._set_view("single" if self.view_radio_var.get() == "scan" else "scan")),
                        ("x", lambda e: self._set_view("single" if self.view_var.get() == "ortho" else "ortho")),
                        ("v", lambda e: self._cycle_view()),
                        ("p", lambda e: self._toggle_map(flip=True)),
                        ("w", lambda e: self._toggle_plate(flip=True)),
                        ("d", lambda e: self._toggle_desc(flip=True)),
                        ("r", lambda e: self._reset_zoom()),
                        ("e", lambda e: self._export_dialog()),
                        ("f", lambda e: self._video_dialog()),
                        ("a", lambda e: self._auto_contrast())]:
            w.bind(seq, fn)
            if seq not in ("<Up>", "<Down>"):  # the listbox already handles Up/Down itself
                self.listbox.bind(seq, fn)
                self.scanbox.bind(seq, fn)
        # Ctrl + mouse wheel scrolls through Z (wheel down = next plane, like Fiji); debounced render
        w.bind("<Control-MouseWheel>", self._wheel_z)
        self.listbox.bind("<Control-MouseWheel>", self._wheel_z)
        self.scanbox.bind("<Control-MouseWheel>", self._wheel_z)

    # ---- tabs of the left list: Fields | Tile scans (2026-12-03) ----
    def _paint_tabs(self) -> None:
        for name, b in self.tab_btns.items():
            on = name == self.left_tab
            b.configure(bg=ui.HUE["Look"] if on else T["widget"], fg=ui.INK if on else T["fg"])

    def _show_tab(self, name: str) -> None:
        if name == self.left_tab:
            return
        old, new = ((self.listbox, self.scanbox) if name == "scans" else (self.scanbox, self.listbox))
        focus = self.root.focus_get() is old
        old.pack_forget()
        new.pack(fill="both", expand=True)
        if focus:
            new.focus_set()
        self.left_tab = name
        self._paint_tabs()

    def _grid_of(self, key):
        """Grid key of the tile scan that holds image `key`, else None."""
        return self.scan_info.field_grid.get(key) if (self.scan_info is not None and key is not None) else None

    def _scan_name(self, grid) -> str:
        return f"{self._well_both(grid.well)} A{grid.area}"

    def _fill_scan_list(self) -> None:
        """One line per tile scan of the folder: well, area and number of tiles; * = a mark in it."""
        self.scanbox.delete(0, "end")
        self.scan_rows = sorted(self.scan_info.grids) if self.scan_info is not None else []
        for gk in self.scan_rows:
            g = self.scan_info.grids[gk]
            tiles = {(g.well, tl.f) for tl in g.tiles}
            star = "*" if any((m[0], m[1]) in tiles for m in self.marks) else " "
            self.scanbox.insert("end", f"{star} {self._scan_name(g)} ({len(g.tiles)})")
        if not self.scan_rows:
            self.scanbox.insert("end", "  (no tile scans)")
        self.tab_btns["scans"].configure(text=f"Tile scans ({len(self.scan_rows)})" if self.scan_rows else "Tile scans")
        self._sync_tabs()

    def _sync_tabs(self) -> None:
        """The tab shows what the View shows: Tile scans (with the grid of the current image selected) in the stitched
        view, Fields in every other view."""
        if self.view_var.get() != "scan":
            self._show_tab("fields")
            return
        self._show_tab("scans")
        gk = self._grid_of(self._current_key())
        self.scanbox.selection_clear(0, "end")
        if gk in self.scan_rows:
            i = self.scan_rows.index(gk)
            self.scanbox.selection_set(i)
            self.scanbox.activate(i)
            self.scanbox.see(i)

    def _click_tab(self, name: str) -> None:
        if name == "fields":
            self._show_tab("fields")
            if self.view_var.get() == "scan":
                self._set_view("single")
            return
        self._show_tab("scans")
        if self.scan_rows:   # the grid of the image on screen, else the first one
            gk = self._grid_of(self._current_key())
            self._open_scan(gk if gk in self.scan_rows else self.scan_rows[0])

    def _pick_scan(self) -> None:
        sel = self.scanbox.curselection()
        if sel and sel[0] < len(self.scan_rows):
            self._open_scan(self.scan_rows[sel[0]])

    def _open_scan(self, gk) -> None:
        """Show tile scan `gk` stitched: select one of its images in the Fields list (kept if it is in this grid)."""
        if self._grid_of(self._current_key()) != gk:
            g = self.scan_info.grids[gk]
            key = next(((g.well, tl.f) for tl in sorted(g.tiles, key=lambda t: t.f) if (g.well, tl.f) in self.keys), None)
            if key is None:
                return
            self._select_key(key)
        self._set_view("channels" if self.view_var.get() == "scan" and self.grid_var.get() else "scan")

    def _build_left(self, left) -> None:
        """Left column: the field list, then Mark and crop, Montage and export, Open in. The three lower groups are packed
        from the bottom first, so they stay whole in a low window and the list takes what is left."""
        tk.Frame(left, width=ui.LEFT_WIDTH, height=0, bg=T["bg"]).pack(side="top")
        open_box, open_in = ui.group(left, "Open in", "Other", T)
        montage_box, montage = ui.group(left, "Montage and export", "Keep", T)
        mark_box, mark = ui.group(left, "Mark and crop", "Keep", T)
        for box in (open_box, montage_box, mark_box):
            box.pack(side="bottom", fill="x", pady=(5, 0))

        # 2026-12-03 (user: "add a tab fields (1) and (2) tile_scan", built in the sibling browser, then here): the header
        # strip holds two tabs. Fields = single images; Tile scans = one line per grid, a click shows it stitched. The tab
        # follows the View (_sync_tabs).
        fields_box, fields = ui.group(left, "", "Look", T)
        fields_box.pack(side="top", fill="both", expand=True)
        head = fields_box.winfo_children()[0]   # the title label of ui.group: replaced by the tabs
        head.pack_forget()
        strip = tk.Frame(fields_box, bg=T["bg"])
        strip.pack(side="top", fill="x", before=fields)
        self.tab_btns = {}
        for name, text in (("fields", "Fields"), ("scans", "Tile scans")):
            b = tk.Label(strip, text=text, font=ui.HEAD_FONT, padx=6, pady=0, cursor="hand2")
            b.pack(side="left", fill="x", expand=True)
            b.bind("<Button-1>", lambda e, n=name: self._click_tab(n))
            self.tab_btns[name] = b
        self.scan_rows: list = []   # grid keys (ScanInfo.grids), one per line of the Tile scans list
        self.left_tab = "fields"
        # 2026-12-07 "go to field": packed before the list, so the list gives up the height and this line stays
        r = tk.Frame(fields, bg=T["bg"])
        r.pack(side="bottom", fill="x", pady=(2, 0))
        ui.muted(r, "go to field", (0, 4))
        self.goto_var = tk.StringVar()
        ge = ttk.Entry(r, textvariable=self.goto_var, width=9, style="Slim.TEntry")
        ge.pack(side="left", fill="x", expand=True)
        ge.bind("<Return>", lambda e: self._goto_field())
        # height=4 is only its smallest size (it takes all spare height): the buttons below must fit on small screens
        self.listbox = tk.Listbox(fields, width=20, height=4, exportselection=False, font=MONO_FONT, bg=T["panel"],
                                  fg=T["fg"], selectbackground=ui.SELECT, selectforeground="#ffffff",
                                  highlightthickness=1, highlightbackground=T["border"],
                                  highlightcolor=ui.HUE["Look"], bd=0, relief="flat", activestyle="none")
        self.listbox.pack(fill="both", expand=True)
        self.listbox.bind("<<ListboxSelect>>", lambda e: self._render())
        # 2026-12-06 (user: "first wells, then fields only in this well"): well picker above the list; hidden for one well
        self.well_cb = ttk.Combobox(fields, textvariable=self.well_var, state="readonly", width=18, font=MONO_FONT)
        self.well_cb.bind("<<ComboboxSelected>>", lambda e: self._on_well_pick())
        self._well_cb_shown = False
        self.scanbox = tk.Listbox(fields, width=20, height=4, exportselection=False, font=MONO_FONT, bg=T["panel"],
                                  fg=T["fg"], selectbackground=ui.SELECT, selectforeground="#ffffff",
                                  highlightthickness=1, highlightbackground=T["border"],
                                  highlightcolor=ui.HUE["Look"], bd=0, relief="flat", activestyle="none")
        self.scanbox.bind("<<ListboxSelect>>", lambda e: self._pick_scan())
        self._paint_tabs()

        def button(parent, text, command, style="Grey", expand=True, padx=(0, 0), **kw):
            b = ttk.Button(parent, text=text, command=command, style=f"{style}.TButton", **kw)
            b.pack(side="left", fill="x", expand=expand, padx=padx)
            return b

        # 2026-12-07 buttons that go into the header strip of their group (no extra height in the full left column)
        def header_button(box, text, command, x):
            b = tk.Label(box, text=text, font=("Segoe UI", 8), bg=T["widget"], fg=T["fg"], cursor="hand2", padx=4, pady=0)
            b.place(relx=1.0, x=x, y=2, anchor="ne")
            b.bind("<Button-1>", lambda e: command())
            return b
        self.load_marks_btn = header_button(mark_box, "Load marks...", self._load_marks, -3)
        self.explorer_btn = header_button(open_box, "Explorer", self._open_explorer, -3)
        self.copy_btn = header_button(open_box, "Copy path", self._copy_path,
                                      -(self.explorer_btn.winfo_reqwidth() + 7))   # follows the font / screen scaling

        r = ui.row(mark)
        button(r, "Mark (m)", self._toggle_mark, "Keep", width=8)
        button(r, "Save marks...", self._save_marks, padx=(4, 0), width=11)
        # crop picker: click puts a box of this size on the image (single view), a click inside a box removes it
        r = ui.row(mark, (4, 1))
        ttk.Checkbutton(r, text="Pick crops (c)", variable=self.crop_var, style="Keep.TCheckbutton",
                        command=self._on_crop_mode).pack(side="left")
        r = ui.row(mark)
        ui.muted(r, "box")   # side of the box: µm, or px where the pixel size is unknown (_crop_size_widgets)
        self.crop_spin = ttk.Spinbox(r, from_=5, to=2000, increment=5, width=6, textvariable=self.crop_um,
                                     style="Slim.TSpinbox")
        self.crop_spin.pack(side="left", padx=4)
        self.crop_unit = ui.muted(r, "µm")
        self.crop_px_label = ttk.Label(ui.row(mark), text="", style="Muted.TLabel", wraplength=180, justify="left")
        self.crop_px_label.pack(side="left")
        self._crop_mode = "um"
        for var in (self.crop_um, self.crop_px):
            var.trace_add("write", lambda *_: self._crop_size_widgets())
        r = ui.row(mark)
        for text in ("positive", "empty"):
            ttk.Radiobutton(r, text=text, value=text, variable=self.crop_kind,
                            style="Keep.TRadiobutton").pack(side="left", padx=(0, 10))
        self.crop_label = ttk.Label(ui.row(mark), text="no crops picked", style="Muted.TLabel", wraplength=180,
                                    justify="left")
        self.crop_label.pack(side="left")
        r = ui.row(mark)
        button(r, "Undo (u)", self._undo_crop, width=8)
        button(r, "Save crops...", self._save_crops, "Keep", padx=(4, 0), width=11)

        # montage frames: keep the view on screen (field, T, Z / MIP, zoomed area, channels, contrast) for a figure
        button(ui.row(montage), "Montage frame (k)", self._toggle_frame, "Keep")
        self.frame_label = ttk.Label(ui.row(montage), text="no montage frames", style="Muted.TLabel", wraplength=180,
                                     justify="left")
        self.frame_label.pack(side="left")
        r = ui.row(montage)
        button(r, "Undo (j)", self._undo_frame, width=7)
        button(r, "Save montage...", self._save_montage, "Keep", padx=(4, 0), width=14)
        self.export_btn = button(ui.row(montage, 2), "Save PNG... (e)", self._export_dialog, "Keep")
        self._export_dir = None   # last folder a PNG was saved to
        self._export_cancel = threading.Event()
        self._exporting = False
        self.video_btn = button(ui.row(montage, 2), "Save video... (f)", self._video_dialog, "Keep")   # time courses
        # MIPs of what is on screen, kept on this computer ON REQUEST so that it opens quickly another time (2026-11-29)
        self.keep_btn = button(ui.row(montage, 2), "Keep for fast reopening", self._keep_mips, "Keep")
        self._keep: Optional[dict] = None   # a running 'Keep' (id, stop event)
        self._keep_id = 0

        self.source_btn = button(ui.row(open_in, 2), "Other source: none", self._switch_source, state="disabled")
        self._alt_path = None   # raw tiles <-> pre-stitched Stacks\ of the same run

    def _build_look(self, right) -> None:
        """Right column, everything about how the picture looks: Channels (one row per channel, filled in by _load),
        Brightness and contrast, Image enhancement (display only)."""
        tk.Frame(right, width=ui.RIGHT_WIDTH, height=0, bg=T["bg"]).pack(side="top")
        redraw = lambda: self._render(debounce=True)  # noqa: E731

        box, channels = ui.group(right, "Channels", "Chan", T)
        box.pack(side="top", fill="x")
        self.ch_frame = ttk.Frame(channels)
        self.ch_frame.pack(side="top", fill="x")
        r = ui.row(channels, (4, 1))
        for text, var in (("grey panels", self.grey_var), ("merge panel", self.merge_var)):
            ttk.Checkbutton(r, text=text, variable=var, style="Chan.TCheckbutton",
                            command=self._render).pack(side="left", padx=(0, 14))

        box, contrast = ui.group(right, "Brightness and contrast", "Contrast", T)
        box.pack(side="top", fill="x", pady=(5, 0))
        for text, var, lo_, hi_, step, attr in (("low %", self.plow_var, 0, 20, 0.5, "plow_scale"),
                                                ("high %", self.phigh_var, 90, 100, 0.1, "phigh_scale")):
            r = ui.row(contrast)
            ttk.Label(r, text=text, style="Muted.TLabel", width=6).pack(side="left")
            frame, scale = _slider(r, var, lo_, hi_, redraw, resolution=step, length=150, fmt="{:.1f}",
                                   style="Contrast.Horizontal.TScale")
            frame.pack(side="left", fill="x", expand=True)
            setattr(self, attr, scale)
        r = ui.row(contrast, 2)
        ttk.Button(r, text="Auto (a)", style="Contrast.TButton", command=self._auto_contrast).pack(side="left")
        self.auto_all_btn = ttk.Button(r, text="Auto T/Z", style="Contrast.TButton",
                                       command=self._auto_all)   # over all T (and Z): user 2026-11-27
        self.auto_all_btn.pack(side="left", padx=(4, 0))
        r = ui.row(contrast, 2)
        ttk.Checkbutton(r, text="lock", variable=self.lock_var, style="Contrast.TCheckbutton",
                        command=self._on_lock).pack(side="left", padx=(0, 14))
        self.follow_chk = ttk.Checkbutton(r, text="follow ±", variable=self.follow_var, style="Contrast.TCheckbutton",
                                          command=self._on_follow)
        self.follow_chk.pack(side="left")
        fk = ttk.Spinbox(r, from_=0, to=FOLLOW_K_MAX, increment=1, width=2, textvariable=self.follow_k_var,
                         style="Slim.TSpinbox", command=lambda: self._render() if self.follow_var.get() else None)
        fk.pack(side="left", padx=(2, 0))
        fk.bind("<Return>", lambda ev: self._render())
        r = ui.row(contrast, 2)
        ttk.Button(r, text="Min/Max/γ...", style="Grey.TButton", command=self._open_contrast_win).pack(side="left")
        ui.muted(r, "tone", (10, 3))
        # tone for all channels: γ or asinh + value (user 2026-11-27: "is it possible to see asinh also in the stackbrowser")
        tk_ = ttk.Combobox(r, textvariable=self.tone_kind_var, values=("γ", "asinh"), state="readonly", width=5,
                           style="Slim.TCombobox")
        tk_.pack(side="left", padx=(0, 3))
        tk_.bind("<<ComboboxSelected>>", lambda ev: self._on_tone_kind())
        self.tone_kind_box = tk_
        ge = ttk.Entry(r, textvariable=self.gamma_var, width=4, style="Slim.TEntry")
        ge.pack(side="left")
        ge.bind("<Return>", lambda ev: self._set_gamma_all())
        ge.bind("<FocusOut>", lambda ev: self._set_gamma_all())
        self.gamma_entry = ge

        box, enhance = ui.group(right, "Image enhancement (display only)", "Enh", T)
        box.pack(side="top", fill="x", pady=(5, 0))
        ttk.Checkbutton(ui.row(enhance), text="clean (remove haze)", variable=self.clean_var, style="Enh.TCheckbutton",
                        command=self._render).pack(side="left")
        r = ui.row(enhance, 2)
        ui.muted(r, "haze size")   # smoothing is per channel, in the channel list (2026-11-29)
        e = ttk.Entry(r, textvariable=self.clean_bg_var, width=3, style="Slim.TEntry")
        e.pack(side="left")
        e.bind("<Return>", lambda ev: self._render())
        ui.muted(r, "µm", (3, 12))
        ttk.Checkbutton(ui.row(enhance, 2), text="scale bar", variable=self.scale_var, style="Enh.TCheckbutton",
                        command=self._render).pack(side="left")
        ttk.Checkbutton(ui.row(enhance, 2), text="tile numbers (stitched)", variable=self.tilenum_var,
                        style="Enh.TCheckbutton", command=self._render).pack(side="left")   # 2026-12-03: F1, F2 ... off
        r = ui.row(enhance, 2)
        ui.muted(r, "time stamp", (0, 6))
        self.stamp_var = tk.StringVar(value="elapsed")   # time stamp on time courses (drawn top left)
        sc = ttk.Combobox(r, textvariable=self.stamp_var, values=STAMP_MODES, state="readonly", width=11,
                          style="Slim.TCombobox")
        sc.pack(side="left")
        sc.bind("<<ComboboxSelected>>", lambda e: (self._render(), self.canvas.get_tk_widget().focus_set()))

        # 2026-12-07 histogram of the ticked channels; packed last: it takes whatever height is left in this column
        box, hist = ui.group(right, "Histogram (drag min / max)", "Contrast", T)
        box.pack(side="top", fill="both", expand=True, pady=(5, 0))
        hist.pack_configure(fill="both", expand=True)
        self.hist = browse_extras.Histogram(hist, T, self._on_hist)
        self.hist.cv.pack(side="top", fill="both", expand=True)

    def _build_under_image(self, under) -> None:
        """Under the image: View (row 0), Z and time (row 1) and the Ortho controls (row 2, gridded by _set_view)."""
        redraw = lambda: self._render(debounce=True)  # noqa: E731
        box, view = ui.group(under, "View", "Look", T)
        box.grid(row=0, column=0, sticky="we")
        r = ui.row(view)
        for text, mode in [("Single image", "single"), ("Channels (g)", "channels"), ("Ortho (x)", "ortho"),
                           ("All images (o)", "all"), ("Stitched tile scan (s)", "scan")]:
            rb = ttk.Radiobutton(r, text=text, value=mode, variable=self.view_radio_var, style="Look.TRadiobutton",
                                 command=lambda: self._set_view(self.view_radio_var.get()))
            rb.pack(side="left", padx=(0, 2))
            self.view_radios[mode] = rb
        self.view_radios["scan"].state(["disabled"])  # enabled once multi-tile areas are found
        ttk.Separator(r, orient="vertical").pack(side="left", fill="y", padx=(0, 2))
        self.map_btn = ttk.Checkbutton(r, text="Well map (p)", variable=self.map_var, style="Look.TCheckbutton",
                                       command=self._toggle_map, state="disabled")
        self.map_btn.pack(side="left", padx=(0, 2))
        self.plate_btn = ttk.Checkbutton(r, text="Plate (w)", variable=self.plate_var, style="Look.TCheckbutton",
                                         command=self._toggle_plate, state="disabled")
        self.plate_btn.pack(side="left", padx=(0, 2))
        ttk.Checkbutton(r, text="Description (d)", variable=self.desc_var, style="Look.TCheckbutton",
                        command=self._toggle_desc).pack(side="left", padx=(0, 2))
        self.compare_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(r, text="Compare", variable=self.compare_var, style="Look.TCheckbutton",
                        command=self._toggle_compare).pack(side="left")

        box, zt = ui.group(under, "Z and time", "Look", T)
        box.grid(row=1, column=0, sticky="we", pady=(5, 0))
        r = ui.row(zt)
        ttk.Checkbutton(r, text="MIP over Z (space)", variable=self.mip_var, style="Look.TCheckbutton",
                        command=self._render).pack(side="left", padx=(0, 10))
        ttk.Checkbutton(r, text="loop", variable=self.loop_var, style="Look.TCheckbutton").pack(side="right")
        ttk.Spinbox(r, from_=0.5, to=30, increment=0.5, width=4, textvariable=self.fps_var,
                    style="Slim.TSpinbox").pack(side="right", padx=(0, 8))
        ui.muted(r, "fps", (8, 3), side="right")
        self.load_all_btn = ttk.Button(r, text="Load all + ▶ T", width=15, style="Look.TButton",
                                       command=self._load_all_play)
        self.load_all_btn.pack(side="right", padx=(4, 0))
        self.play_t_btn = ttk.Button(r, text="▶ Play T (t)", width=11, style="Look.TButton",
                                     command=lambda: self._toggle_play("t"))
        self.play_t_btn.pack(side="right", padx=(4, 0))
        self.play_z_btn = ttk.Button(r, text="▶ Play Z (z)", width=11, style="Look.TButton",
                                     command=lambda: self._toggle_play("z"))
        self.play_z_btn.pack(side="right", padx=(10, 0))
        for text, var, attr in (("Z", self.z_var, "z_scale"), ("T", self.t_var, "t_scale")):
            ttk.Label(r, text=text).pack(side="left", padx=(0, 4))
            frame, scale = _slider(r, var, 0, 0, redraw, count=True, length=60, style="Look.Horizontal.TScale")
            frame.pack(side="left", fill="x", expand=True, padx=(0, 10 if text == "Z" else 0))
            setattr(self, attr, scale)

        # Ortho view controls (2026-11-28): own group, shown only in the Ortho view
        self.ortho_bar, ortho = ui.group(under, "Ortho", "Look", T)
        r = ui.row(ortho)
        ui.muted(r, "click / drag a panel: move the cuts (XZ green, YZ red), ← → = Z (blue)", (0, 0))
        r = ui.row(ortho)
        ttk.Label(r, text="thickness").pack(side="left", padx=(0, 4))
        sp = ttk.Spinbox(r, from_=1, to=201, increment=2, width=5, textvariable=self.ortho_thick_var, style="Slim.TSpinbox",
                         command=self._render)
        sp.pack(side="left")
        sp.bind("<Return>", lambda e: (self._render(), self.canvas.get_tk_widget().focus_set()))
        ui.muted(r, "px (MIP over the band)", (4, 12))
        ttk.Button(r, text="Centre", style="Grey.TButton", command=self._ortho_centre).pack(side="left")
        ttk.Button(r, text="Save ortho PNG...", style="Keep.TButton",
                   command=self._export_dialog).pack(side="left", padx=(6, 0))

    # ---- recent folders, go to field, copy path, load marks (2026-12-07, browse_extras.py) ----
    def _recent_menu(self) -> tk.Menu:
        menu = tk.Menu(self.root, tearoff=0, bg=T["panel"], fg=T["fg"], activebackground=ui.SELECT,
                       activeforeground="#ffffff")
        folders = browse_extras.read_recent()
        for p in folders:
            menu.add_command(label=p, command=lambda p=p: self._open_recent(p))
        if not folders:
            menu.add_command(label="(no folder opened yet)", state="disabled")
        return menu

    def _show_recent(self) -> None:
        b = self.recent_btn
        self._recent_popup = self._recent_menu()
        self._recent_popup.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def _open_recent(self, path: str) -> None:
        self.path_var.set(path)
        self._load()

    def _goto_field(self) -> str:
        parsed = browse_extras.parse_goto(self.goto_var.get())
        cur = self._current_key()
        if parsed is None or cur is None:
            self.status_var.set("Go to field: type a field number (12), or well and field (W2 F12).")
            return "break"
        key = (cur[0] if parsed[0] is None else parsed[0], parsed[1])
        if key not in self.keys:
            self.status_var.set(f"There is no field {key[1]} in W{key[0]:04d} of this data.")
            return "break"
        if self.overview_var.get():
            self._set_view("single", render=False)
        self._select_key(key)
        self.goto_var.set("")
        self._render()
        self.canvas.get_tk_widget().focus_set()
        return "break"

    def _image_ref(self):
        """(file path, clipboard text) of the image on screen: first ticked channel, the shown Z plane; None = no image."""
        key = self._current_key()
        if key is None or key not in self.index:
            return None
        times = self._times(key)
        t = times[min(self.t_var.get(), len(times) - 1)]
        cdict = self.index[key][t]
        c = next((c for c in self.channels if self.ch_vars[c].get() and c in cdict), min(cdict))
        zl = cdict[c]
        zi = min(self.z_var.get(), len(zl) - 1)
        z, ref = (None, zl[0][1]) if self.mip_var.get() else (zl[zi][0], zl[zi][1])
        run = (plate_view.find_run(self._loaded_path) if plate_view else None) or self._loaded_path
        return browse_extras.image_ref_text(os.path.basename(run.rstrip("\\/")), ref, key[0], key[1], t, z, c, len(zl), self._well_id(key[0]))

    def _copy_path(self) -> None:
        got = self._image_ref()
        if got is None:
            self.status_var.set("Copy path: no image selected.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(got[1])
        self.status_var.set("Copied: " + got[1].replace("\n", "   |   "))

    def _open_explorer(self) -> None:
        got = self._image_ref()
        if got is None:
            self.status_var.set("Explorer: no image selected.")
            return
        try:
            browse_extras.show_in_explorer(got[0])
        except OSError as e:
            self.status_var.set(f"Explorer could not be started: {e}")

    def _load_marks(self, path: Optional[str] = None) -> None:
        """Add the marks of a CSV written by 'Save marks...' (rows of the opened folder only)."""
        if not self.index:
            self.status_var.set("Load marks: open the folder the marks belong to first.")
            return
        path = path or filedialog.askopenfilename(filetypes=[("CSV", "*.csv")], initialdir=self._save_start_dir())
        if not path:
            return
        try:
            marks, other, missing = browse_extras.read_marks_csv(path, self._loaded_path, self.index)
        except Exception as e:
            messagebox.showerror("Load marks", f"{path}\n\n{e}")
            return
        was_saved = not self.marks or self.marks == self._saved_marks
        self.marks.update(marks)
        if was_saved:
            self._saved_marks = dict(self.marks)   # what came from a file does not count as unsaved
        note = f"Loaded {len(marks)} mark(s) from {os.path.basename(path)}"
        if other:
            note += f"; skipped {sum(other.values())} row(s) of another folder ({next(iter(other))})"
        if missing:
            note += f"; skipped {missing} not in this data"
        self._refresh_list()
        self._render()
        self._lock_note = f"   |   {note}"   # stays in the status line when the picture arrives
        self.status_var.set(note)

    def _add_seen(self, keys) -> None:
        new = set(keys) - self.seen
        if not new:
            return
        self.seen |= new
        for i, k in enumerate(self.shown):
            if k in new:
                self.listbox.itemconfig(i, fg=SEEN_FG)

    # ---- histogram under the contrast controls ----
    def _update_hist(self, made_of=None, ortho_lay=None) -> None:
        """Histograms of the ticked channels of the picture on screen, with the min / max it is drawn with."""
        if self.overview_var.get():
            self.hist.set([])
            return
        used = {}
        if made_of is not None:
            used = made_of.get("ranges") or {}
        elif ortho_lay is not None:
            used = ortho_lay.get("ranges") or {}
        locked = self._ranges()
        items = []
        for c in self.channels:
            plane = self._last_planes.get(c)
            if plane is None or c not in self.ch_vars or not self.ch_vars[c].get():
                continue
            lo, hi = (used.get(c) or locked.get(c)
                      or browse_extras.channel_range(plane, self.plow_var.get(), self.phigh_var.get()))
            items.append((c, f"C{c} {self.ch_names.get(c, '')}".strip()[:24], self.ch_colors[c], plane, lo, hi))
        self.hist.set(items)

    def _on_hist(self, c: int, lo: float, hi: float, final: bool) -> None:
        """A min / max line was dragged: lock the contrast (every shown channel at what it shows, so nothing else jumps)."""
        if not self.lock_var.get():
            for ch, rng in self.hist.values().items():
                self.fixed_contrast[ch] = rng
                self._fixed_sig[ch] = self._chan_sig(ch)
            self.follow_var.set(False)
            self.lock_var.set(True)
            self._lock_widgets()
        self.fixed_contrast[c] = (lo, hi)
        self._fixed_sig[c] = self._chan_sig(c)
        self._chan_max[c] = max(self._chan_max.get(c, 0.0), float(hi))
        if final:
            self._refresh_contrast_win()
        self._render(debounce=not final)

    # ---- compare view (compare_view.py) ----
    def _toggle_compare(self) -> str:
        if not self.compare_var.get():
            self._leave_compare(render=True)
            return "break"
        if self._current_key() is None:
            self.compare_var.set(False)
            return "break"
        if self.play_axis:
            self._toggle_play(self.play_axis, render=False)
        if self._preload is not None:
            self._preload_end("Load all: stopped, Compare was switched on.")
        if self.view_var.get() != "single":
            self._set_view("single", render=False)
        picture = self.canvas.get_tk_widget()
        if self.compare is None:
            self.compare = compare_view.CompareView(self, sys.modules[__name__], picture.master)
            w = self.compare.canvas.get_tk_widget()
            for seq, fn in [("<Up>", lambda e: self._step_list(-1)), ("<Down>", lambda e: self._step_list(1)),
                            ("<Shift-Up>", lambda e: self._step_well(-1)), ("<Shift-Down>", lambda e: self._step_well(1)),
                            ("<Left>", lambda e: self._step(self.z_var, self.z_scale, -1)),
                            ("<Right>", lambda e: self._step(self.z_var, self.z_scale, 1)),
                            ("<Prior>", lambda e: self._step(self.t_var, self.t_scale, -1)),
                            ("<Next>", lambda e: self._step(self.t_var, self.t_scale, 1)),
                            ("<space>", lambda e: (self.mip_var.set(not self.mip_var.get()), self._render())),
                            ("a", lambda e: self._auto_contrast()), ("r", lambda e: self._reset_zoom()),
                            ("w", lambda e: self._toggle_plate(flip=True)), ("d", lambda e: self._toggle_desc(flip=True)),
                            ("<Control-MouseWheel>", self._wheel_z)]:
                w.bind(seq, fn)
        self._gen += 1   # a main picture still being read must not arrive behind the panel
        self._show_loading(None)
        picture.pack_forget()
        self.compare.frame.pack(side="top", fill="both", expand=True, pady=(0, 5))
        self._compare_shown = True
        self.compare.canvas.get_tk_widget().focus_set()
        self._render()
        return "break"

    def _leave_compare(self, render: bool = False) -> None:
        if not self._compare_shown:
            return
        self._compare_shown = False
        self.compare_var.set(False)
        self.compare.frame.pack_forget()
        self.canvas.get_tk_widget().pack(side="top", fill="both", expand=True, pady=(0, 5))
        self.canvas.get_tk_widget().focus_set()
        if render:
            self._render()

    def _not_in_compare(self, what: str) -> str:
        self.status_var.set(f"{what} is not available in the Compare view: untick Compare first.")
        return "break"

    def _render_compare(self) -> None:
        """The Z / T sliders follow the field on the left, then the panel reads both pictures."""
        key = self._current_key()
        if key is None or key not in self.index:
            return
        times = self._times(key)
        self.t_scale.configure(from_=0, to=len(times) - 1)
        self.t_scale.state(["disabled" if len(times) < 2 else "!disabled"])
        self.t_var.set(min(self.t_var.get(), len(times) - 1))
        n_z = max(len(zl) for zl in self.index[key][times[self.t_var.get()]].values())
        self.z_scale.configure(from_=0, to=n_z - 1)
        self.z_scale.state(["disabled" if n_z < 2 else "!disabled"])
        self.z_var.set(min(self.z_var.get(), n_z - 1))
        self._gen += 1
        self.compare.refresh()
        self._update_plate()

    def _compare_shown_sides(self, left: dict, right: dict, same_run: bool) -> None:
        """Called by the compare panel with what it just drew."""
        self._last_planes, self._partial, self._blank = dict(left["planes"]), False, False   # for Auto and the histogram
        self._add_seen([left["key"]] + ([right["key"]] if same_run else []))
        self._update_hist()
        self._update_plate()

    # ---- loading ----
    def _browse(self) -> None:
        d = filedialog.askdirectory(initialdir=self.path_var.get() or None)
        if d:
            self.path_var.set(os.path.normpath(d))
            self._load()

    def _load(self) -> None:
        """Open the folder in the path field: ask about unsaved marks / crops / montage frames, reset everything that belongs to
        the previous folder and start the background threads (index, voxel size, description, well map, tile scans)."""
        path = self.path_var.get().strip()
        if not os.path.isdir(path):
            messagebox.showerror("Not found", f"Folder not found:\n{path}")
            return
        if not (self._confirm_crops("opening another folder")      # crop boxes and montage frames belong to the
                and self._confirm_frames("opening another folder")):  # source they were picked on
            self.path_var.set(self._loaded_path)
            return
        if self._same_run(self._loaded_path, path) and (self.marks or self._parked):
            # raw tiles <-> Stacks\ of the same run (or a reload): marks are carried over once the new index is in
            # (_maybe_carry), so nothing is lost and nothing needs asking
            self._carry = self._carry_snapshot()
        else:
            if not self._confirm_marks("opening another folder"):
                self.path_var.set(self._loaded_path)   # stay on the current folder
                return
            self._carry = None
            self._parked = {}
            self._origin = None
        if self.play_axis:   # Play must not go on over the old folder's list once the path has changed
            self._toggle_play(self.play_axis, render=False)
        self._loaded_path = path
        self._load_warnings = []   # what could not be read for this folder; stays at the front of the status line
        self._leave_compare()
        if self.compare is not None:
            self.compare.reset()
        if path != self._seen_folder:
            self.seen, self._seen_folder = set(), path
        self.hist.set([])
        self.holder, holder_error = None, None   # None = well plate
        try:
            self.holder = slide_holder.load(path) if slide_holder else None
        except Exception as e:
            holder_error = e
        self._load_no += 1   # answers of the threads of earlier loads are dropped from now on (_poll)
        load_no = self._load_no
        self._screen_view = None
        self._auto_all_gen += 1   # an Auto T/Z still reading the old folder must not lock its range for the new one
        self.auto_all_btn.state(["!disabled"])

        def post(*msg):   # from a load thread: counts only while this load is the current one
            self._results.put(("load", load_no, msg))

        def failed(what, error):   # an optional part of the folder could not be read: say so instead of looking absent
            print(f"{what} could not be read for {path}: {error!r}", file=sys.stderr)
            post("warn", f"{what} could not be read: {error}")
        if holder_error is not None:
            failed("Slide holder", holder_error)
        if self._preload is not None:
            self._preload_end("Load all: stopped, another folder was opened.")
        self.cache.max_bytes = CACHE_MB * 1024 * 1024   # 'Load all' may have raised it for the previous folder
        self.cache.drop_temp()   # its temporary file goes with the previous folder
        if self._keep is not None:
            self._keep_end("Keep: stopped, another folder was opened (what was written stays).")
        self._walk_stop.set()
        self._walk_stop, self._walk_keys = threading.Event(), None
        self._ra_token = None   # channels read ahead for the previous folder
        self._times_info, self._view_info = {}, None
        self._ortho_xy, self._ortho_geo, self._ortho_zsteps = {}, None, None   # Ortho view: cuts and z steps belong to a folder
        self._ortho_box = {}
        self._saved_marks = {}
        self._scan_done = False
        self.status_var.set(f"Loading folder {path} ... please wait (reading file names / TIFF headers)")
        self._show_loading(f"Loading folder ...\nplease wait\n\n{os.path.basename(path.rstrip(chr(92) + '/')) or path}")
        self.marks.clear()
        self.crops, self._saved_crops, self._crop_geom = [], [], None
        self._crop_label_update()
        self.frames, self._saved_frames, self._frames_picked, self._shown = [], [], 0, None
        self._frame_label_update()
        self._gen += 1   # a picture of the previous folder that is still being read must not come back
        self._clear_folder_widgets()
        self.roi_info = None
        self.well_maps.clear()
        self._map_loading.clear()
        self._map_errors.clear()
        self.map_btn.state(["disabled"])
        self.plate, self.plate_run = None, (plate_view.find_run(path) if plate_view else None)
        self.plate_btn.state(["!disabled"] if self.plate_run else ["disabled"])
        # 2026-12-06 (user: "by default open plate map, not well map"): a run with plate / slide holder data opens the plate window
        # by itself (once per opened folder; closed by hand = stays closed for this folder); another folder re-reads it (none: close)
        if self.plate_run:
            self.plate_var.set(True)
            self._open_plate_window()
        elif self.plate_win is not None and self.plate_win.alive():
            self.plate_win.close()

        self.voxel = None  # (z, y, x) um for the scale bar; None = unknown -> no bar
        # a locked contrast is KEPT across folders (compare datasets with the same min/max); Auto needs a new image
        self._last_planes = {}
        self._indexed, self._auto_scan_done, self._alt_path = False, False, None
        self.source_btn.configure(text="Other source: none", state="disabled")

        def work():
            try:
                src = build_source(path)
                # voxel size first: the index message triggers the first render, which needs it for the scale bar
                post("voxel", tile_scan.read_voxel_size(path, src[0]) if tile_scan else None)
                post("source_hint", self._sibling_source(path, src[3]))
                post("index", src)
            except Exception as e:
                post("error", f"Indexing failed: {e}")
        threading.Thread(target=work, daemon=True).start()

        self._desc = "loading"
        self._fill_desc()

        def desc_work():  # MeasurementDescription.xml: optional, never blocks the browser
            try:
                post("desc", path, read_measurement_description(path))
            except Exception as e:
                post("desc", path, None)
                failed("Measurement description", e)
        threading.Thread(target=desc_work, daemon=True).start()

        def roi_work():  # field positions + Map folders: optional, never blocks the browser
            try:
                post("roi", roi_map.load_roi_info(path) if roi_map else None)
            except Exception as e:
                post("roi", None)
                failed("Well map data", e)
        threading.Thread(target=roi_work, daemon=True).start()

        self.scan_info = None
        self._scan_geo.clear()
        self._scan_layout = None
        self.view_radios["scan"].state(["disabled"])
        if self.view_var.get() == "scan":
            self._set_view("single", render=False)
        self._fill_scan_list()

        def scan_work():  # multi-tile areas from the OME-XML: optional, never blocks the browser
            try:
                post("scan_info", tile_scan.load_scan_info(path) if tile_scan else None)
            except Exception as e:
                post("scan_info", None)
                failed("Tile scan layout", e)
        threading.Thread(target=scan_work, daemon=True).start()

    def _show_loading(self, text: Optional[str]) -> None:
        """Big centred message on the (cleared) image area + busy cursor while a folder loads; None removes it."""
        msg = getattr(self, "_loading_msg", None)
        if msg is not None:
            try:
                msg.remove()
            except Exception:
                pass
            self._loading_msg = None
        if text is None:
            try:
                self.root.configure(cursor="")
            except tk.TclError:
                pass
            self.canvas.draw_idle()
            return
        self.ax.clear()          # drop the previous folder's image so the message is not drawn over it
        self.ax.set_axis_off()
        self._im = None
        self._screen_item, self._blank = None, False
        self._tile_texts, self._bar_artists = [], []
        self._loading_msg = self.fig.text(0.5, 0.5, text, color=T["fg"], fontsize=18, ha="center", va="center",
                                          linespacing=1.6)
        try:
            self.root.configure(cursor="watch")
        except tk.TclError:
            pass
        self.canvas.draw()       # draw now: indexing may keep the Tk loop busy for a moment

    # ---- clear what belongs to the previous item as soon as another one is asked for (2026-11-29) ----
    def _clear_folder_widgets(self) -> None:
        """Empty the field list and the channel boxes of the previous folder while the next one is read (_on_index fills
        them again)."""
        self.keys, self.channels, self.shown = [], [], []   # (self.holder is set by the load, before this call)
        self.well_var.set("")
        self.well_cb["values"] = []
        self._ov_layout = self._scan_layout = None   # a click or `m` during loading must not look up the old fields
        self.listbox.delete(0, "end")
        self.scanbox.delete(0, "end")
        self.scan_rows = []
        for child in self.ch_frame.winfo_children():
            child.destroy()
        self.ch_vars.clear()
        self.ch_smooth_vars.clear()

    # ---- per-channel smoothing (2026-11-29) ----
    def _on_smooth(self, c: int) -> None:
        """A 'smooth σ' box of the channel list was left or Enter pressed: 0 = off, else 0.3 - 10 camera pixels."""
        var = self.ch_smooth_vars.get(c)
        if var is None:
            return
        old = self.ch_smooth.get(c, 0.0)
        try:
            new = float(var.get().strip().replace(",", ".") or 0)
        except ValueError:
            new = None
        if new is None or not (new == 0 or 0.3 <= new <= 10):
            var.set(f"{old:g}")
            self.status_var.set(f"C{c} smooth σ: 0 (off) or 0.3 to 10 camera pixels (1 is a mild start).")
            return
        var.set(f"{new:g}")
        if new == old:
            return
        if new:
            self.ch_smooth[c] = new
            self._smooth_sig[c] = (self._chan_sig(c), self._channel_waves.get(c))
        else:
            self.ch_smooth.pop(c, None)
        self._render()

    def _smoothing(self) -> Dict[int, float]:
        """{channel: sigma in camera pixels} of the smoothed channels (copy, read on the Tk thread; never brightfield)."""
        return {c: s for c, s in self.ch_smooth.items() if s > 0 and c not in self._bf}

    def _item_asked(self) -> Optional[tuple]:
        """What the picture asked for belongs to: one field, one stitched tile scan or the all-images sheet. Z, T,
        channels and contrast are not part of it, so changing those never blanks the picture."""
        if self.overview_var.get() and self.keys:
            return ("all",)
        key = self._current_key()
        if key is None:
            return None
        if self.view_var.get() == "scan" and self.scan_info is not None and key in self.scan_info.field_grid:
            return ("scan", self.scan_info.field_grid[key])
        return ("field", key)

    def _clear_picture(self, text: str) -> None:
        """Take the picture and everything drawn on it off the screen at once and show `text` until the next picture is
        there (_show). The image object is only hidden, so a zoom is kept for a next picture of the same size, as before.
        Nothing on the blank screen can be clicked, kept or measured."""
        self._gen += 1   # a picture still being read for the previous item must not appear
        self._blank, self._partial = True, False
        self._im.set_visible(False)
        for artist in (self._tile_texts + self._bar_artists + self._crop_artists + self._frame_artists
                       + self._ortho_artists + [self._sel_box, self._stamp_artist, self._crop_prev]):
            if artist is not None:
                try:
                    artist.remove()
                except Exception:
                    pass
        self._tile_texts, self._bar_artists, self._crop_artists = [], [], []
        self._frame_artists, self._ortho_artists = [], []
        self._sel_box = self._stamp_artist = self._crop_prev = None
        self.ax.set_title("", loc="left")
        self._crop_geom = self._shown = self._ortho_geo = self._scan_layout = self._ov_layout = None
        self._last_um, self._last_planes = None, {}
        self._show_message(text)
        self.canvas.draw()   # now, before any reading starts

    def _show_message(self, text: str) -> None:
        """Centred message on the image area; replaces an earlier one (removed by _show_loading(None))."""
        if getattr(self, "_loading_msg", None) is not None:
            self._loading_msg.set_text(text)
            return
        self._loading_msg = self.fig.text(0.5, 0.5, text, color=T["fg"], fontsize=18, ha="center", va="center",
                                          linespacing=1.6)

    def _on_index(self, source) -> None:
        index, self.ch_names, self.sources, self.mode, self.proj = source
        if not index:
            self._show_loading(None)
            self.status_var.set("Nothing found: expected CQ1 W/F/T/Z/C plane files (Image\\) or *.ome.tif stacks.")
            return
        self.index = index
        if self.remember_recent:
            browse_extras.add_recent(self._loaded_path)
        self._thumbs.clear()
        self._ov_layout = None
        self.keys = sorted(index.keys())  # by well, then field (2026-12-06: the Fields list shows one well at a time)
        self.well_var.set("")
        first_t = index[self.keys[0]][min(index[self.keys[0]])]
        self.z_var.set(max(len(zl) for zl in first_t.values()) // 2)  # start at the middle Z plane (in focus more often than plane 1)
        self.t_var.set(0)
        chans = sorted({c for tdict in index.values() for cdict in tdict.values() for c in cdict})
        self.channels = chans
        for child in self.ch_frame.winfo_children():
            child.destroy()
        self.ch_vars.clear()
        self.ch_smooth_vars.clear()
        bf = _brightfield_channels(self._loaded_path, self.ch_names)
        first_fl = next((c for c in chans if c not in bf), chans[0] if chans else None)
        waves = _channel_wavelengths(self._loaded_path)
        self._channel_waves = waves
        self._bf = set(bf)   # brightfield channels: dim grey underlay in merges (composite underlay=)
        # smoothing is kept for a channel number only while it still means the same stain (mode, name, wavelength)
        for c in list(self.ch_smooth):
            if c not in chans or c in bf or self._smooth_sig.get(c) != (self._chan_sig(c), waves.get(c)):
                del self.ch_smooth[c]
        ttk.Label(self.ch_frame, text="smooth σ px", style="Muted.TLabel").grid(row=0, column=1, columnspan=2, sticky="e")
        self.ch_frame.columnconfigure(0, weight=1)
        name_font = tkfont.Font(root=self.root, font=UI_FONT)

        def fit(text, room=160):   # a long channel name is cut: the colour chip and the sigma box must stay in the column
            if name_font.measure(text) <= room:
                return text
            while text and name_font.measure(text + "…") > room:
                text = text[:-1]
            return text.rstrip() + "…"
        for i, c in enumerate(chans, 1):
            # brightfield channels are shown white; the first non-brightfield channel is the one checked on open.
            # Colour from the XML (brightfield white, else excitation wavelength) unless picked on the chip; no XML = old order rule
            if c not in self._picked_colors and (c in bf or c in waves):
                self.ch_colors[c] = "#ffffff" if c in bf else wave_color(waves[c])
            self.ch_colors.setdefault(c, "#ffffff" if c in bf else DEFAULT_COLORS[(i - 1) % len(DEFAULT_COLORS)])
            self.ch_vars[c] = tk.BooleanVar(value=(c == first_fl))
            ttk.Checkbutton(self.ch_frame, text=fit(f"C{c} {self.ch_names.get(c, '')}".strip()), variable=self.ch_vars[c],
                            style="Chan.TCheckbutton", command=self._render).grid(row=i, column=0, sticky="w")
            sw = tk.Label(self.ch_frame, width=3, cursor="hand2", bd=0, highlightthickness=1, highlightbackground=T["border"])
            _style_swatch(sw, self.ch_colors[c])
            sw.grid(row=i, column=1, sticky="w", padx=(10, 0), pady=2)
            sw.bind("<Button-1>", lambda e, c=c, sw=sw: self._pick_color(c, sw))
            sv = tk.StringVar(value="–" if c in bf else f"{self.ch_smooth.get(c, 0):g}")
            se = ttk.Entry(self.ch_frame, textvariable=sv, width=4, style="Slim.TEntry", justify="right")
            se.grid(row=i, column=2, sticky="e", padx=(8, 0), pady=1)
            if c in bf:
                se.state(["disabled"])   # brightfield is never smoothed
            else:
                self.ch_smooth_vars[c] = sv
                se.bind("<Return>", lambda e, c=c: self._on_smooth(c))
                se.bind("<FocusOut>", lambda e, c=c: self._on_smooth(c))
        self._refresh_list()
        n_t = max(len(t) for t in index.values()) if index else 0
        what = "raw planes" if self.mode == "raw" else "assembled stacks"
        fast = ", fast MIPs from Projection\\" if self.proj else ""
        self.status_var.set(f"{len(self.keys)} field/well groups ({what}{fast}), channels "
                            f"{['C%d' % c for c in chans]}, up to {n_t} timepoint(s).")
        self._lock_note = self._check_lock_channels()   # shown with the first image (the status line is rewritten)
        self._sync_gamma_entry()   # tone is kept per channel number; a new channel is linear -> the γ entry shows 'mix'
        self._indexed = True
        refs = {k: next((zl[0][1] for td in index[k].values() for zl in td.values() if zl), None) for k in self.keys}
        self._walk_keys = [k for k, r in refs.items() if isinstance(r, tuple) and r[2] is None]
        self._maybe_carry(render=False)                 # the render below shows the carried marks
        if getattr(self, "_loading_msg", None) is not None:
            self._loading_msg.set_text(f"Opening first image ...\nplease wait\n\n{len(self.keys)} fields found")
            self.canvas.draw_idle()
        if self.keys:
            self.listbox.selection_set(0)
            self._maybe_auto_scan(render=False)   # tile scans open stitched (needs the scan info; else it follows later)
            self._render()

    def _cycle_view(self) -> str:
        """Key v: single -> channels -> Ortho -> all images -> tile scan (when the run has one) -> single."""
        modes = ["single", "channels", "ortho", "all"] + (["scan"] if self.scan_info else [])
        cur = self.view_radio_var.get()
        return self._set_view(modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else "single")

    def _on_scan_info(self, info) -> None:
        self.scan_info = info
        self._fill_scan_list()
        if info is not None:
            self.view_radios["scan"].state(["!disabled"])
            n = len(info.grids)
            self.status_var.set(self.status_var.get() + f"   |   {n} tile scan{'s' if n != 1 else ''} found "
                                f"(tab Tile scans, or key s)")
        self._scan_done = True
        self._maybe_carry(render=True)   # tiles <-> mosaics need the scan info (it may arrive after the index)
        self._maybe_auto_scan()

    # ---- marks across sources of the same run (raw tiles <-> Stacks\) ----
    @staticmethod
    def _same_run(a: str, b: str) -> bool:
        """True if folders `a` and `b` are the same, or two views (raw Image\\ / Stacks\\) of the same CQ1 run."""
        if not a or not b:
            return False
        norm = lambda p: os.path.normcase(os.path.abspath(p.rstrip("\\/")))  # noqa: E731
        if norm(a) == norm(b):
            return True
        try:
            ra, rb = tile_scan.find_ome_dir(a), tile_scan.find_ome_dir(b)
        except Exception:
            return False
        return bool(ra and rb and norm(ra) == norm(rb))

    def _carry_snapshot(self) -> dict:
        """What _maybe_carry needs from the source being left: its marks, depths (Z per field/T) and tile scans."""
        return dict(path=self._loaded_path, mode=self.mode, marks=dict(self.marks), sources=dict(self.sources),
                    saved=bool(self.marks) and self.marks == self._saved_marks or not self.marks,
                    scan=self.scan_info,
                    depth={k: {t: max((len(zl) for zl in cd.values()), default=0) for t, cd in td.items()}
                           for k, td in self.index.items()})

    @staticmethod
    def _map_z(z: int, old_n: int, new_n: int) -> Optional[int]:
        """Z plane (1-based; 0 = MIP) of one source in another source of the same field. Same plane count: same plane.
        A stack built with a Z step k has ~old_n / k planes: plane z -> (z - 1) // k + 1 (and back). Else None."""
        if z == 0:
            return 0
        if not old_n or not new_n:
            return None
        if old_n == new_n:
            return z
        if old_n > new_n:
            k = round(old_n / new_n)
            if k >= 2 and abs(old_n - k * new_n) < k:
                return min(new_n, (z - 1) // k + 1)
        else:
            k = round(new_n / old_n)
            if k >= 2 and abs(new_n - k * old_n) < k:
                return min(new_n, (z - 1) * k + 1)
        return None

    def _map_mark(self, mk, view: str, c: dict) -> List[Tuple[tuple, str]]:
        """Marks in the open source that correspond to mark `mk` of the previous source `c` ([] = no match):
        the same (well, field); a raw tile -> the pre-stitched mosaic of its well and area; a mosaic -> every tile of
        that area (view "scan"). T must exist; Z is mapped by plane count (_map_z).

        Mosaics have keys (0, n) and are identified by file name: "A-02_F0001" = plate row A, column 2, area 1
        (mosaic_id; the key's n is NOT the area when several wells repeat it). A mosaic named only "F0003" counts as
        area 3, which is only unambiguous if a single well has an area 3."""
        w, f, t, z = mk
        si = self.scan_info or c["scan"]
        gk = si.field_grid.get((w, f)) if si is not None else None
        if (w, f) in self.index:
            targets, new_view = [(w, f)], view
        elif gk is not None:
            g = si.grids[gk]
            hits = [k for k, src in self.sources.items() if k[0] == 0 and mosaic_id(src) == (g.row, g.col, g.area)]
            if not hits:
                plain = (0, g.area)
                if (plain in self.index and mosaic_id(self.sources.get(plain)) is None
                        and sum(1 for o in si.grids.values() if o.area == g.area) == 1):
                    hits = [plain]
            if len(hits) != 1:   # no mosaic of this area, or two files claim it
                return []
            targets, new_view = hits, "field"
        elif w == 0 and si is not None:
            mid = mosaic_id(c["sources"].get((w, f)))
            grids = [g for g in si.grids.values()
                     if ((g.row, g.col, g.area) == mid if mid else g.area == f)]
            if len(grids) != 1:
                return []
            targets, new_view = [(grids[0].well, tl.f) for tl in grids[0].tiles
                                 if (grids[0].well, tl.f) in self.index], "scan"
        else:
            return []
        out = []
        old_n = c["depth"].get((w, f), {}).get(t, 0)
        for k in targets:
            cd = self.index[k].get(t)
            if not cd:
                continue
            z2 = self._map_z(z, old_n, max(len(zl) for zl in cd.values()))
            if z2 is not None:
                out.append(((k[0], k[1], t, z2), new_view))
        return out

    def _maybe_carry(self, render: bool) -> None:
        """Once index AND scan info of the new source are in: map the previous source's marks onto it, restore marks
        parked for this folder earlier, park what has no match here. Notes the result in the next status line."""
        c = self._carry
        if c is None or not self._indexed or not self._scan_done:
            return
        self._carry = None
        new: Dict[tuple, str] = {}
        back = self._parked.pop(self._loaded_path, None)
        if back:
            new.update({mk: v for mk, v in back["marks"].items() if (mk[0], mk[1]) in self.index})
            still = {mk: v for mk, v in back["marks"].items() if (mk[0], mk[1]) not in self.index}
            if still:   # the folder changed meanwhile: never drop a mark silently, keep it aside (and saved with the rest)
                self._parked[self._loaded_path] = dict(back, marks=still)
        unmatched = {}
        norm = lambda p: os.path.normcase(os.path.abspath(p.rstrip("\\/")))  # noqa: E731
        o = self._origin
        # coming back to the source the marks were carried FROM: a mark that was derived there (e.g. 2 single tiles ->
        # their area's mosaic) returns as the exact original marks, not as every tile of the area
        back_from = o if (o and norm(o["path"]) == norm(self._loaded_path) and norm(o["to"]) == norm(c["path"])) else None
        derived: Dict[tuple, set] = {}
        for mk, view in c["marks"].items():
            if back_from and mk in back_from["derived"]:
                for om in back_from["derived"][mk]:
                    new[om] = back_from["orig"][om]
                continue
            got = self._map_mark(mk, view, c)
            if got:
                new.update(dict(got))
                for nk, _v in got:
                    derived.setdefault(nk, set()).add(mk)
            else:
                unmatched[mk] = view
        self._origin = dict(path=c["path"], to=self._loaded_path, orig=dict(c["marks"]), derived=derived)
        if unmatched and c["path"] != self._loaded_path:
            prev = self._parked.get(c["path"], {"marks": {}, "sources": c["sources"], "saved": True})
            prev["marks"].update(unmatched)
            prev["saved"] = prev["saved"] and c["saved"]
            self._parked[c["path"]] = prev
        self.marks = new
        all_saved = c["saved"] and (back is None or back["saved"])
        self._saved_marks = dict(new) if all_saved else {}
        if c["marks"] or back:
            parts = [f"{len(new)} mark(s) carried over from the other source"]
            if back:
                parts.append(f"{len(back['marks'])} restored")
            if unmatched:
                parts.append(f"{len(unmatched)} without a match here kept aside (back when you return; saved too)")
            self._lock_note = getattr(self, "_lock_note", "") + "   |   " + ", ".join(parts)
        self._refresh_list()
        if render:
            self._render()

    def _maybe_auto_scan(self, render: bool = True) -> None:
        """A dataset made of tile scans opens in the STITCHED view (once per load): the single tiles are only fragments
        of what the user imaged. Needs both the index and the scan info (they arrive in either order), only applies to
        raw tiles whose fields belong to a multi-tile area (not to a Stacks\\ folder of finished mosaics), and never
        overrides a view the user already chose."""
        if (self._auto_scan_done or not getattr(self, "_indexed", False) or self.scan_info is None
                or not any(k in self.scan_info.field_grid for k in self.keys)):
            return
        self._auto_scan_done = True
        # Datasets always open as "Single image"; the stitched view is opt-in (key s / radio button).
        # Set AUTO_OPEN_SCAN = True to restore opening tile-scan datasets stitched.
        if AUTO_OPEN_SCAN and self.view_var.get() == "single":
            self._set_view("scan", render=render)

    def _well_id(self, w: int) -> str:
        """Plate name of CQ1 well number `w` ('C2'), from the plate file of the run; '' for slide runs / no plate data."""
        p = self.plate
        return p.wells[w].name if p is not None and not p.slides and w in p.wells else ""

    def _well_both(self, w: int) -> str:
        """'C2  W0014', or just 'W0014' without a plate name."""
        wid = self._well_id(w)
        return (f"{wid}  " if wid else "") + f"W{w:04d}"

    def _key_text(self, w: int, f: int, well_id: bool = True) -> str:
        """'F0005  W0001  B2' (plate name when known; `well_id=False` for file names, which stay as they were) for raw tiles; for a stack file without a well in its name (e.g. 'A-01_F0001.ome.tif', well 0)
        the file's own name, which is what the user knows it by."""
        src = self.sources.get((w, f))
        if w == 0 and src:
            name = os.path.basename(src)
            for suffix in (".ome.tiff", ".ome.tif", ".tiff", ".tif"):
                if name.lower().endswith(suffix):
                    return name[:-len(suffix)]
        if self.holder is not None:   # slide holder: area inside the slide (W = slide position)
            ar = self.holder.area_of(w, f)
            if ar:
                return f"F{f:04d}  W{w:04d}  A{ar[0]}"
        wid = self._well_id(w) if well_id else ""
        return f"F{f:04d}  W{w:04d}" + (f"  {wid}" if wid else "")

    def _sheet_name(self, w: int, f: int) -> str:
        """Tile label of the all-images sheet, two lines so it fits a small tile; stack files without a well in their
        name keep their file name (a mosaic "A-02_F0001" as "A-02" / "F0001")."""
        if w == 0 and self.sources.get((w, f)):
            text = self._key_text(w, f)
            return "\nF".join(text.rsplit("_F", 1)) if mosaic_id(self.sources[(w, f)]) else text
        return f"F{f:04d}\n" + " ".join(self._well_both(w).split())

    @staticmethod
    def _sibling_source(path: str, mode: str):
        """(button text, folder to open) for the other way to look at the same run, or None:
        raw tiles + a Stacks\\ folder with files -> the pre-stitched stacks; a Stacks\\ folder -> the raw tiles."""
        try:
            run = tile_scan.find_ome_dir(path) if tile_scan else None
            if not run:
                return None
            if mode == "raw":
                stacks = os.path.join(run, "Stacks")
                n = len(_find_stack_files(stacks)) if os.path.isdir(stacks) else 0
                return (f"Stitched Stacks\\ ({n})", stacks) if n else None
            return ("Raw tiles (Image\\)", run) if os.path.isdir(os.path.join(run, "Image")) else None
        except Exception:
            return None

    def _on_source_hint(self, hint) -> None:
        self._alt_path = hint[1] if hint else None
        self.source_btn.configure(text=hint[0] if hint else "Other source: none", state="normal" if hint else "disabled")

    def _switch_source(self) -> None:
        if self._alt_path:
            self.path_var.set(self._alt_path)
            self._load()

    def _set_view(self, mode: str, render: bool = True) -> str:
        """Switch between single image / channels of one image / all images in the folder / stitched tile scan."""
        self._leave_compare()
        if mode == "scan" and self.scan_info is None:
            self.status_var.set("No multi-tile areas found in this dataset (needs MeasurementResult.ome.xml "
                                "with areas of several fields).")
            mode = "single"
        radio = mode
        # Channels (g) from the stitched view stays on the tile scan: one stitched panel per channel (2026-12-10)
        if mode == "channels" and self.view_var.get() == "scan" and self._grid_of(self._current_key()) is not None:
            mode = "scan"
        self.view_var.set(mode)
        self.view_radio_var.set(radio)
        self.grid_var.set(radio == "channels")
        self.overview_var.set(mode == "all")
        self.export_btn.configure(text="Save ortho PNG... (e)" if mode == "ortho" else "Save PNG... (e)")
        if mode == "ortho":
            self.ortho_bar.grid(row=2, column=0, sticky="we", pady=(5, 0))
        else:
            self.ortho_bar.grid_remove()
            self._ortho_geo = None
            self._draw_ortho_lines()
        if render:
            self._render()
        return "break"

    # ---- well map (roi_map.py, cq1map library) ----
    def _on_roi(self, info) -> None:
        self.roi_info = info
        if info is not None and info.fields:
            self.map_btn.state(["!disabled"])
            # (2026-12-06 the well map briefly opened by itself here; replaced the same day by the plate window as the default,
            # see the folder load: the well map opens with `p` / its checkbox only)
        if self.map_var.get():
            self._update_map()
        self._update_plate()   # the Map for the plate window's background starts as soon as the run's Map info is known

    def _toggle_map(self, flip: bool = False) -> str:
        if flip:
            if self.map_btn.instate(["disabled"]):
                self.status_var.set("Well map unavailable: needs MeasurementProtocol.xml and a Map\\ folder "
                                    "in the run folder.")
                return "break"
            self.map_var.set(not self.map_var.get())
        if self.map_var.get():
            if self.map_win is None or not self.map_win.alive():
                self._map_errors.clear()   # opening the map again is a deliberate retry (e.g. after a network hiccup)
                self.map_win = MapWindow(self.root, self._pick_from_map, self._map_closed)
                self.map_win.title_of = lambda well: (f"Slide map - slide {well} of {self.holder.positions}" if self.holder is not None
                                                      else f"Well map - well {well}")
            self._update_map()
        elif self.map_win is not None and self.map_win.alive():
            self.map_win.close()
        return "break"

    # ---- measurement description (MeasurementDescription.xml) ----
    def _toggle_desc(self, flip: bool = False) -> str:
        """Show / hide the description panel above the image (checkbox or key d)."""
        if flip:
            self.desc_var.set(not self.desc_var.get())
        if self.desc_var.get():
            picture = self.compare.frame if self._compare_shown else self.canvas.get_tk_widget()
            self.desc_text.pack(fill="x", pady=(6, 0), before=picture)
            self._fill_desc()
        else:
            self.desc_text.pack_forget()
        return "break"

    def _fill_desc(self) -> None:
        """Write the current folder's description into the panel (also while hidden, so switching on is instant)."""
        d = self._desc
        if d == "loading":
            lines = ["Reading MeasurementDescription.xml ..."]
        elif d is None:
            lines = ["No MeasurementDescription.xml in this folder or its two parent folders."]
        else:
            xml, entries = d
            lines = [f"Measurement description   ({xml})"]
            if not entries or not any(t for _d, _u, t in entries):
                lines.append("(empty: no description was typed for this run)")
            for date, user, text in entries:
                if not text:
                    continue
                if len(entries) > 1 and (date or user):
                    lines.append(f"[{date}{'  ' + user if user else ''}]")
                lines += text.splitlines()
        self.desc_text.configure(state="normal")
        self.desc_text.delete("1.0", "end")
        self.desc_text.insert("1.0", "\n".join(lines))
        self.desc_text.configure(state="disabled", height=max(1, min(len(lines), 10)))

    def _map_closed(self) -> None:
        self.map_win = None
        self.map_var.set(False)

    def _start_map_build(self, well: int) -> None:
        """Stitch the Map overview of `well` in a background thread (result -> `_on_map`); nothing if it is cached / running /
        failed before / has no Map."""
        if (self.roi_info is None or roi_map is None or well in self.well_maps or well in self._map_loading
                or well in self._map_errors or well not in self.roi_info.well_folders):
            return
        self._map_loading.add(well)

        def work(load_no=self._load_no, info=self.roi_info):
            try:
                self._results.put(("load", load_no, ("map", well, roi_map.build_well_map(info, well))))
            except Exception as e:
                self._results.put(("load", load_no, ("map", well, e)))
        threading.Thread(target=work, daemon=True).start()

    def _update_map(self) -> None:
        """Show the current field's well in the map window (stitching it in the background if needed)."""
        if not (self.map_var.get() and self.map_win and self.map_win.alive() and self.roi_info):
            return
        key = self._current_key()
        if key is None:
            return
        well = key[0]
        if self.map_win.well != well:
            wm = self.well_maps.get(well)
            if wm is not None:
                self.map_win.show_map(well, wm)
            else:
                if well in self._map_errors:
                    self.map_win.status.set(f"Well {well} map failed: {self._map_errors[well]}")
                elif well not in self.roi_info.well_folders:
                    self.map_win.status.set(f"Well {well} has no Map.")
                else:
                    self.map_win.status.set(f"Stitching well {well} overview ...")
                    self._start_map_build(well)
                return
        marked = {f for (w, f, _t, _z) in self.marks if w == well}
        present = {f for (w, f) in self.index if w == well}
        self.map_win.update(key[1], present, marked)

    def _on_map(self, well: int, result) -> None:
        self._map_loading.discard(well)
        if isinstance(result, Exception):
            self._map_errors[well] = result
            if self.map_win and self.map_win.alive():
                self.map_win.status.set(f"Well {well} map failed: {result}")
            return
        self.well_maps[well] = result
        if self.plate_win and self.plate_win.alive() and self.plate_win.set_map(well, result):   # Map behind the plate window's fields
            self._update_plate(force=True)
        key = self._current_key()
        if self.map_win and self.map_win.alive() and key and key[0] == well:
            self.map_win.show_map(well, result)
            self._update_map()

    # ---- plate window (plate_view.py) ----
    def _toggle_plate(self, flip: bool = False) -> str:
        """Show / hide the plate window (checkbox or key w)."""
        if flip:
            if self.plate_btn.instate(["disabled"]):
                self.status_var.set("Plate unavailable: needs MeasurementProtocol.xml and the MP_*.xml plate file (slide holder: "
                                    "its 4Slides file) in the run folder (or one of its two parent folders).")
                return "break"
            self.plate_var.set(not self.plate_var.get())
        if self.plate_var.get():
            self._open_plate_window()
        elif self.plate_win is not None and self.plate_win.alive():
            self.plate_win.close()
        return "break"

    def _open_plate_window(self) -> None:
        try:
            self.plate = plate_view.load_plate(self.plate_run)
        except Exception as e:
            self.plate = None
            self.plate_var.set(False)
            self.status_var.set(f"Plate unavailable: {e}")
            if self.plate_win is not None and self.plate_win.alive():
                self.plate_win.close()
            return
        if self.plate_win is None or not self.plate_win.alive():
            self.plate_win = plate_view.PlateWindow(self.root, T, _dark_title_bar, self._pick_from_map, self._plate_closed,
                                                    self._plate_shows, self._pick_well_from_plate)
        self.plate_win.set_plate(self.plate)
        self._update_plate()

    def _plate_shows(self, well: int) -> None:
        """A well was clicked in the plate window: put its Map behind the fields (stitch it if needed)."""
        wm = self.well_maps.get(well)
        if wm is not None:
            self.plate_win.set_map(well, wm)
        else:
            self._start_map_build(well)

    def _pick_well_from_plate(self, well: int) -> None:
        """A well was chosen on the plate map or in its table (user 2026-12-07): the viewer opens that well's first field.
        The well already on screen stays as it is. Stacks\\ mosaics carry the well in their file name ('B-02_F0001')."""
        key = self._current_key()
        info = self.plate.wells.get(well) if self.plate is not None else None

        def of_well(k) -> bool:
            if k[0] == well:
                return True
            mid = mosaic_id(self.sources.get(k)) if k[0] == 0 and info is not None else None
            return mid is not None and mid[:2] == (info.row, info.col)

        if key is not None and of_well(key):
            return
        first = next((k for k in self.keys if of_well(k)), None)
        if first is None:
            name = " ".join(self._well_both(well).split())
            self.status_var.set(f"{name} has no images in the opened folder: the viewer is unchanged.")
            if self.plate_win is not None:
                self.plate_win.status.set(self.status_var.get())
            return
        if self.overview_var.get():
            self._set_view("single", render=False)
        self._select_key(first)
        self._render()

    def _plate_closed(self) -> None:
        self.plate_win = None
        self.plate_var.set(False)

    def _update_plate(self, force: bool = False) -> None:
        if not (self.plate_var.get() and self.plate_win and self.plate_win.alive() and self.plate):
            return
        # Map overview behind the fields of the well on screen (2026-12-06): from the cache, else stitched in the background
        key = self._current_key()
        if key is not None:
            wm = self.well_maps.get(key[0])
            if wm is not None:
                force = self.plate_win.set_map(key[0], wm) or force
            else:
                self._start_map_build(key[0])
        if force:
            self.plate_win._sig = None   # redraw although nothing else changed
        self.plate_win.update(key, set(self.index), {(w, f) for (w, f, _t, _z) in self.marks}, self.seen)

    def _pick_from_map(self, well: int, field: int) -> None:
        key = (well, field)
        if key not in self.keys:
            self.status_var.set(f"F{field:04d} {self._well_both(well)} is in the protocol but not in the opened data.")
            return
        if self.overview_var.get():
            self._set_view("single", render=False)
        self._select_key(key)
        self._render()

    def _pick_color(self, c: int, sw: tk.Label) -> None:
        """Palette popup with napari-style colormap names (PALETTE), plus 'custom...' = the system colour chooser."""
        top = tk.Toplevel(self.root)
        top.title(f"Colour of C{c}")
        top.configure(bg=T["panel"])
        top.transient(self.root)
        top.resizable(False, False)

        def choose(col):
            top.destroy()
            if col == "custom":
                col = colorchooser.askcolor(self.ch_colors[c] if self.ch_colors[c] != GRAY_R else "#ffffff")[1]
            if col:
                self.ch_colors[c] = col
                self._picked_colors.add(c)   # kept over the XML colour when another folder is opened
                _style_swatch(sw, col)
                self._render()

        ui.fill_palette(top, dict(PALETTE), T, _style_swatch, choose, UI_FONT)
        top.bind("<Escape>", lambda e: top.destroy())
        ui.place_popup(top, sw)
        top.grab_set()

    # ---- navigation ----
    def _current_key(self) -> Optional[Tuple[int, int]]:
        sel = self.listbox.curselection()
        return self.shown[sel[0]] if sel and sel[0] < len(self.shown) else None

    def _times(self, key) -> List[int]:
        return sorted(self.index[key].keys())

    def _step_list(self, d: int) -> str:
        sel = self.listbox.curselection()
        i = max(0, min(len(self.shown) - 1, (sel[0] if sel else 0) + d))
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(i)
        self.listbox.see(i)
        self._render()
        return "break"

    def _step_well(self, d: int) -> str:
        """Shift + up / down: first field of the previous / next well (slide) with data; stops at the first and last."""
        wells = sorted({w for w, _f in self.keys})
        key = self._current_key()
        if key is None or key[0] not in wells:
            return "break"
        i = max(0, min(len(wells) - 1, wells.index(key[0]) + d))
        if wells[i] != key[0]:
            self._select_key(next(k for k in self.keys if k[0] == wells[i]))
            self._render()
        return "break"

    def _step(self, var: tk.IntVar, scale: ttk.Scale, d: int) -> str:
        var.set(max(int(float(scale.cget("from"))), min(int(float(scale.cget("to"))), var.get() + d)))
        self._render()
        return "break"

    def _wheel_z(self, event) -> str:
        d = 1 if event.delta < 0 else -1
        lo, hi = int(float(self.z_scale.cget("from"))), int(float(self.z_scale.cget("to")))
        z = max(lo, min(hi, self.z_var.get() + d))
        if z != self.z_var.get():
            self.z_var.set(z)
            self._render(debounce=True)
        return "break"

    def _well_label(self, w: int) -> str:
        n = sum(1 for k in self.keys if k[0] == w)
        m = sum(1 for k in self.marks if k[0] == w)
        if self.holder is not None:   # slide holder: the well number is the slide position
            na = self.holder.n_areas(w)
            head = f"Slide {w} of {self.holder.positions}  W{w:04d}  ({n} fields" + (f", {na} areas)" if na else ")")
        else:
            head = f"{self._well_both(w)}  ({n} fields)"
        return head + (f"  * {m} marked" if m else "")

    def _refresh_list(self, keep_key=None) -> None:
        """Fill the well picker and the Fields list (only the fields of the chosen well). The chosen image stays selected."""
        cur = keep_key if keep_key is not None else self._current_key()
        wells = sorted({w for w, _f in self.keys})
        if cur is not None and cur[0] in wells:
            well = cur[0]
        else:
            m = re.search(r"\bW(\d+)", self.well_var.get() or "")
            well = int(m.group(1)) if m and int(m.group(1)) in wells else (wells[0] if wells else None)
        self.well_cb["values"] = [self._well_label(w) for w in wells]
        self.well_var.set(self._well_label(well) if well is not None else "")
        if not self._well_cb_shown:   # hierarchy is always well -> field, also for one well
            self.well_cb.pack(fill="x", before=self.listbox, pady=(0, 3))
            self._well_cb_shown = True
        self.listbox.delete(0, "end")
        self.shown = [k for k in self.keys if k[0] == well]
        for w, f in self.shown:
            n = sum(1 for k in self.marks if k[:2] == (w, f))
            star = "*" if n else " "
            # marks are per T and per Z plane / MIP: the count says how many views of this field are marked
            self.listbox.insert("end", f"{star} {self._key_text(w, f)}" + (f" ({n})" if n else ""))
            if (w, f) in self.seen:
                self.listbox.itemconfig("end", fg=SEEN_FG)
        if cur in self.shown:
            i = self.shown.index(cur)
            self.listbox.selection_set(i)
            self.listbox.see(i)
        self._fill_scan_list()

    def _select_key(self, key) -> None:
        """Select image `key` in the Fields list; switches the well picker first when it is in another well."""
        if key not in self.shown:
            self._refresh_list(keep_key=key)
        i = self.shown.index(key)
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(i)
        self.listbox.see(i)

    def _on_well_pick(self) -> None:
        m = re.search(r"\bW(\d+)", self.well_var.get() or "")
        if not m:
            return
        w = int(m.group(1))
        first = next((k for k in self.keys if k[0] == w), None)
        if first is not None:
            self._select_key(first)
            self._render()

    # ---- rendering ----
    # ---- what is on screen (2026-11-30: a crop box drawn on one folder's picture was saved under another folder) ----
    def _view_id(self) -> Optional[tuple]:
        """(folder, image, T, Z plane or 0 = MIP) that the controls ask for; None = nothing selected."""
        key = self._current_key()
        if key is None or key not in self.index:
            return None
        times = self._times(key)
        return (self._loaded_path, key, times[min(self.t_var.get(), len(times) - 1)],
                0 if self.mip_var.get() else self.z_var.get() + 1)

    def _picture_is_asked(self) -> bool:
        """True if the picture on screen is the one the controls ask for. Otherwise crop boxes, marks and montage frames
        are refused: their coordinates would come from the picture, their folder / image / T / Z from the controls."""
        if self._screen_view is not None and self._screen_view == self._view_id():
            return True
        self.status_var.set("Not done: the picture of what is selected is not on screen yet. Try again when it is "
                            "(stop Play first).")
        return False

    def _render(self, debounce: bool = False) -> None:
        """Show what the controls say (field, T, Z / MIP, channels, view, contrast). Tk thread: reads every Tk variable, bumps
        `_gen` and starts ONE worker that reads, composes and posts an 'image' message. The all-images sheet and the Ortho
        view branch off to _render_overview / _render_ortho. debounce=True: coalesce slider drags and wheel steps."""
        if debounce:  # coalesce slider drags into one request
            if getattr(self, "_debounce_id", None):
                self.root.after_cancel(self._debounce_id)
            self._debounce_id = self.root.after(120, self._render)
            return
        self._debounce_id = None
        self._sync_tabs()   # Fields | Tile scans tab follows the view
        if self._compare_shown:
            self._render_compare()
            return
        item = self._item_asked()
        if item is not None and item != self._screen_item:
            if self._im is not None:   # another field / scan / the sheet: the old picture goes before the new one is read
                what = "all images" if item[0] == "all" else self._key_text(*self._current_key())
                self._clear_picture(f"Loading ...\n{what}")
            self._screen_item = item
        if self.overview_var.get() and self.keys:
            self._ra_token = None   # stop reading channels ahead: the sheet needs the share
            self._render_overview()
            return
        key = self._current_key()
        if key is None:
            return
        times = self._times(key)
        self.t_scale.configure(from_=0, to=len(times) - 1)
        self.t_scale.state(["disabled" if len(times) < 2 else "!disabled"])  # nothing to slide with one time point
        self.t_var.set(min(self.t_var.get(), len(times) - 1))
        t = times[self.t_var.get()]
        cdict = self.index[key][t]
        chans = [c for c in self.channels if self.ch_vars[c].get() and c in cdict]
        scan_grid = None  # tile_scan.Grid to stitch when the view is "Stitched tile scan"
        if self.view_var.get() == "scan" and self.scan_info is not None:
            gk = self.scan_info.field_grid.get(key)
            if gk is None:
                self.status_var.set("This field is not part of a multi-tile area; showing it on its own.")
            else:
                scan_grid = self.scan_info.grids[gk]
        grid = self.grid_var.get()
        grid_chans = [c for c in self.channels if c in cdict]  # grid: every channel, checked or not
        if not chans and not grid:
            self.status_var.set("No channel selected (or selected channels missing at this T).")
            self._gen += 1   # drop in-flight loads
            self._shown, self._partial = None, False
            if self._blank:            # nothing is on its way: no "Loading" message
                self._show_loading(None)
            if self._im is not None:   # blank the canvas instead of leaving the previous image up
                self._draw_frames()    # removes a montage badge: nothing is shown to keep
                self._im.set_data(np.zeros_like(self._im.get_array()))
                for txt in self._tile_texts:
                    txt.remove()
                self._tile_texts = []
                self.canvas.draw_idle()
            return
        load_chans = grid_chans if grid else chans
        n_z = max(len(cdict[c]) for c in load_chans)
        self.z_scale.configure(from_=0, to=n_z - 1)
        self.z_scale.state(["disabled" if n_z < 2 else "!disabled"])
        self.z_var.set(min(self.z_var.get(), n_z - 1))
        zi = self.z_var.get()
        mip = self.mip_var.get()
        colors = {c: self.ch_colors[c] for c in load_chans}
        grey = self.grey_var.get()
        show_merge = self.merge_var.get()   # read on the Tk thread, used by the worker
        plow, phigh = self.plow_var.get(), self.phigh_var.get()
        rng = self._ranges()
        tones = self._tones()               # tone curve per channel (read on the Tk thread)
        bfs = set(self._bf)                 # brightfield channels: dim underlay in merges
        clean_s = self._clean_settings()    # None = off (read on the Tk thread)
        self._clean_now = clean_s
        smooth = self._smoothing()          # per-channel sigma (read on the Tk thread)
        self._smooth_now = smooth
        if clean_s is None or self.view_var.get() != "ortho":
            self._ortho_cleaner.clear()     # cleaned Ortho planes are only kept while they are in use (~1 GB)
        playing_t = self.play_axis == "t"   # Play T: the in-focus window stays that of the first frame
        play_win = self._play_win
        # 2026-12-03 (user: "yes, i think that would be good!"): Play T of a tile scan keeps ONE set of tile positions,
        # those of the time point where it started, as the video does (steady seams). Stopped: per time point again.
        place_t = None
        if playing_t and scan_grid is not None:
            gid = (self._loaded_path, scan_grid.well, scan_grid.area)
            if self._play_place is None or self._play_place[0] != gid:
                self._play_place = (gid, t)
            place_t = self._play_place[1]
        follow_k = self._follow_k()         # 'follow ±k' (None = off or locked); single image view only

        self._gen += 1
        gen = self._gen
        self._asked = (gen, self._view_id())   # what the picture of this generation will show
        self._view_info = None if scan_grid is not None and len(times) < 2 else (key, t)
        self.cache.cancel_prefetch()   # reads queued for the previous position must not delay this one
        canvas_w = self.canvas.get_tk_widget()
        disp_px = max(400, canvas_w.winfo_width(), canvas_w.winfo_height())   # on the Tk thread; used by the worker
        w, f = key
        fast_mip = mip and all(self._proj_entry(key, t, c) for c in load_chans)
        mode_txt = ("MIP (Projection)" if fast_mip else "MIP") if mip else f"Z {zi + 1}/{n_z}"
        if mip and scan_grid is None and clean_s is not None and clean_s.focus_planes > 0:
            mode_txt = "MIP of in-focus planes (clean)"   # the image is NOT the CQ1 Projection then (cq1map session report 2026-11-27)
        if scan_grid is not None:
            label = (f"Tile scan {self._well_both(w)} A{scan_grid.area} ({len(scan_grid.tiles)} tiles)  "
                     f"T{t:04d}  {mode_txt}  "
                     + ("one panel per channel" if grid else "+".join(f"C{c}" for c in chans)))
        else:
            label = (f"{self._key_text(w, f)}  T{t:04d} ({self.t_var.get() + 1}/{len(times)})  " + mode_txt + "  "
                     + ("channels of this image" if grid else "+".join(f"C{c}" for c in chans)))
        self.status_var.set(f"Loading {label} ...")
        # a read-ahead of unticked channels goes on while this stays the same (e.g. a contrast change), else it gives way
        ra_token = (key, t, mip, None if mip else zi, tuple(load_chans), self.view_var.get(), clean_s is not None)
        self._ra_token = ra_token
        if self.view_var.get() == "ortho" and scan_grid is None:
            self._render_ortho(key, t, chans, cdict, colors, plow, phigh, rng, tones, bfs, label, gen, disp_px, mip, zi,
                               smooth)
            return

        def work():
            try:
                if scan_grid is not None:
                    lay: list = []   # the click layout of this picture (installed by _show together with it)
                    panels = dict(ticked=chans, grey=grey, merge=show_merge) if grid else None
                    rgb, tile_labels, note, um = self._scan_rgb(scan_grid, w, t, load_chans, mip, zi, colors, plow, phigh,
                                                                rng, gen, clean=clean_s, tones=tones, bfs=bfs, lay_out=lay,
                                                                smooth=smooth, place_t=place_t, panels=panels)
                    if gen == self._gen:
                        self._results.put(("image", gen, rgb, f"{label}   |   {note}", tile_labels, um, None, None, None,
                                           lay[0] if lay else None))
                    return
                planes = {}
                geom = None   # (full h, full w, display step) of a single image: the crop picker maps clicks with it
                short: Dict[int, int] = {}   # channel -> its Z count, for stacks that end before this plane: shown blank
                if not mip:   # the channels of one plane are read side by side (faster on a share, and for stacks)
                    want = [c for c in load_chans if zi < len(cdict[c])]
                    got = dict(zip(want, self.cache.get_now([cdict[c][zi][1] for c in want])))
                focus = None   # 'clean' + MIP: projection of the in-focus planes only (2026-11-27, user's choice)
                pkey = (key, tuple(sorted(load_chans)), clean_s.focus_planes if clean_s is not None else 0)
                if mip and clean_s is not None and clean_s.focus_planes > 0:
                    # Play T: ONE window for the whole playback (chosen at its first frame, as in the video export): no energy pass
                    # per frame and no jumping planes; the next frames are read ahead (2026-11-27, "it was lagging")
                    fixed = play_win.get(pkey) if playing_t else None
                    focus = self._focus_planes(key, t, load_chans, cdict, clean_s.focus_planes, gen, window=fixed)
                    if focus and playing_t:
                        win0 = (focus[1][0] - 1, focus[1][1] - 1)
                        play_win.setdefault(pkey, win0)
                        self._prefetch_focus(key, t, load_chans, lambda tt: self.index[key].get(tt, {}), win0)
                # single image, MIP: show the picture with the channels there so far before each whole stack that has to be
                # read (2026-11-28, "show each channel as soon as it arrives"). Not with in-focus clean (needs all channels
                # first), follow ±k (its ranges read other time points) or while playing (frames would flicker)
                progressive = mip and not grid and not focus and follow_k is None and not self.play_axis

                def stack_to_read(c):
                    return (not self._proj_entry(key, t, c)
                            and not self.cache.has(self.cache.mip_key([p for _z, p in cdict[c]])))
                order = sorted(load_chans, key=stack_to_read) if progressive else load_chans   # what is there comes first
                for c in order:
                    if gen != self._gen:   # superseded while reading: stop at once (saves reads on slow shares)
                        return
                    zl = cdict[c]
                    if progressive and planes and stack_to_read(c):
                        self._post_partial(gen, label, planes, chans, colors, plow, phigh, rng, tones, bfs, clean_s, disp_px,
                                           smooth)
                    if mip:
                        planes[c] = focus[0][c] if focus and c in focus[0] else self._mip_plane(key, t, c, zl)
                    elif c in got:
                        planes[c] = got[c]
                    else:
                        planes[c] = None
                        short[c] = len(zl)
                if gen != self._gen:
                    return
                ref_plane = next((p for p in planes.values() if p is not None), None)
                if ref_plane is None:
                    raise ValueError(f"no plane at Z {zi + 1} in the shown channels")
                for c in planes:
                    if planes[c] is None:
                        planes[c] = np.zeros(ref_plane.shape, ref_plane.dtype)
                planes = smooth_planes(planes, smooth)   # full resolution, before any resizing / 'clean'
                label_now = label + _short_note(short, zi)
                if focus:
                    label_now += (f"   |   in-focus Z {focus[1][0]}-{focus[1][1]} of {focus[1][2]}"
                                  + (" (kept from the first played frame)" if playing_t else ""))
                if grid:
                    first = planes[load_chans[0]]
                    step = max(1, int(np.ceil(max(first.shape) / GRID_TILE_PX)))
                    small = {c: p[::step, ::step] for c, p in planes.items()}
                    small = clean_planes(small, self.voxel[2] * step if self.voxel else None, clean_s)
                    tiles = [composite([small[c]], ["#FFFFFF" if grey else colors[c]], plow, phigh,
                                       ranges=[rng.get(c)], tones=[tones.get(c)]) for c in load_chans]
                    names = [f"C{c} {self.ch_names.get(c, '')}".strip()
                             + (f"  (only {short[c]} z: blank)" if c in short else "") for c in load_chans]
                    if len(chans) >= 2 and show_merge:  # merge of the checked channels as an extra panel
                        tiles.append(composite([small[c] for c in chans], [colors[c] for c in chans], plow, phigh,
                                               ranges=[rng.get(c) for c in chans], tones=[tones.get(c) for c in chans],
                                               underlay=[c in bfs for c in chans]))
                        names.append("Merge " + "+".join(f"C{c}" for c in chans))
                    shown = small
                    rgb, tile_labels = grid_mosaic(tiles, names)
                    rgb = _to_u8(rgb)
                    um = self.voxel[2] * step if self.voxel else None  # panels are downsampled by `step`
                else:
                    use, geom = self._display_planes(planes, chans, disp_px, clean_s)
                    step = geom[2]
                    if gen == self._gen:
                        self._disp_step = step   # "Auto T/Z" measures at the same size as the screen
                    rng_show = rng
                    if follow_k is not None:   # 'follow ±k': median of the own ranges of T-k .. T+k (neighbours read in this view)
                        fwin = (focus[1][0] - 1, focus[1][1] - 1) if focus else None
                        frng = self._follow_ranges(key, t, chans, mip, zi, clean_s, fwin, step, plow, phigh, follow_k,
                                                   {c: use[c] for c in chans if c not in short}, gen, smooth=smooth)
                        if frng is None:
                            return
                        rng_show = {**rng, **frng}
                        label_now += "   |   contrast follows ±%d T: " % follow_k + ", ".join(
                            f"C{c} {a:.0f}-{b:.0f}" for c, (a, b) in frng.items())
                    rgb = composite([use[c] for c in chans], [colors[c] for c in chans], plow, phigh, as_uint8=True,
                                    ranges=[rng_show.get(c) for c in chans], tones=[tones.get(c) for c in chans],
                                    underlay=[c in bfs for c in chans])
                    tile_labels = []
                    um = self.voxel[2] * step if self.voxel else None
                    shown = use
                if gen == self._gen:
                    # what "Auto" measures (a blanked short channel would give a 0..1 range: leave it out)
                    self._last_planes = {c: a for c, a in shown.items() if c not in short}
                made_of = None   # the single image: what a montage frame records (planes = what was composed)
                if not grid:
                    made_of = dict(key=key, t=t, z=0 if mip else zi + 1, chans=list(chans), planes=dict(use),
                                   short=dict(short), colors=[colors[c] for c in chans], ranges=dict(rng_show),
                                   plow=plow, phigh=phigh, tones={c: tones[c] for c in chans if c in tones},
                                   bf=[c for c in chans if c in bfs],
                                   smooth={c: smooth[c] for c in chans if c in smooth},
                                   n_z=max(len(cdict[c]) for c in chans), files={
                                       c: [] if c in short else
                                       [cdict[c][zi][1]] if not mip else
                                       [self._proj_entry(key, t, c)] if self._proj_entry(key, t, c) else
                                       [r for _z, r in cdict[c]] for c in chans})
                self._results.put(("image", gen, rgb, label_now, tile_labels, um, geom, made_of))
                if self._preload is not None:
                    pass   # 'Load all' is reading the whole time course: no other reads beside it
                elif not focus and playing_t:
                    self._prefetch_play(key, t, load_chans, mip, zi, ref_plane.nbytes)
                elif not focus:   # the in-focus MIP does not use the CQ1 Projection planes: guessing them would only take bandwidth
                    self._prefetch_neighbours(key, t, load_chans, mip, zi)
                elif not playing_t:   # stepping T by hand with clean: read the Z planes of the next / previous T ahead
                    self._prefetch_focus_near(key, t, load_chans, follow_k,
                                              (focus[1][0] - 1, focus[1][1] - 1), ref_plane.nbytes)
                if scan_grid is None and not grid and not focus and not self.play_axis and self._preload is None:
                    self._read_ahead_channels(ra_token, key, t, load_chans, cdict, mip, zi)
            except Exception as e:
                self._results.put(("error", f"{label}: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def _display_planes(self, planes: Dict[int, np.ndarray], chans: List[int], disp_px: int, clean_s):
        """Single image: the planes of `chans` at about the display size (a 2000 px plane shown in a ~900 px canvas is
        composed at ~1100 px, ~3x less work per Z step / field change), cleaned if 'clean' is on.
        -> ({channel: plane}, (full height, full width, display step))."""
        first = planes[chans[0]]
        step = max(1, int(round(max(first.shape) / (DISPLAY_OVERSAMPLE * disp_px))))
        use = {c: (tile_scan.downsample(planes[c], step) if step > 1 and tile_scan else planes[c]) for c in chans}
        if step == 1 or not tile_scan:
            step = 1
        use = clean_planes(use, self.voxel[2] * step if self.voxel else None, clean_s)
        return use, (int(first.shape[0]), int(first.shape[1]), int(step))

    def _post_partial(self, gen, label, planes, chans, colors, plow, phigh, rng, tones, bfs, clean_s, disp_px,
                      smooth=None) -> None:
        """Worker side: post the single image with the ticked channels that are there so far, while the next stack is read.
        The status line starts with 'Loading' and names what is shown and what is still to come; such a picture cannot be
        kept as a montage frame (`_show(partial=True)`)."""
        have = [c for c in chans if c in planes]
        if not have or gen != self._gen:
            return
        use, geom = self._display_planes(smooth_planes(planes, smooth), have, disp_px, clean_s)
        rgb = composite([use[c] for c in have], [colors[c] for c in have], plow, phigh, as_uint8=True,
                        ranges=[rng.get(c) for c in have], tones=[tones.get(c) for c in have],
                        underlay=[c in bfs for c in have])
        text = (f"Loading {label}   |   shown so far: " + "+".join(f"C{c}" for c in have) + ", still to come: "
                + "+".join(f"C{c}" for c in chans if c not in planes))
        if gen != self._gen:
            return
        self._disp_step = geom[2]
        self._last_planes = dict(use)   # "Auto" measures what is on screen
        um = self.voxel[2] * geom[2] if self.voxel else None
        self._results.put(("image", gen, rgb, text, [], um, geom, None, None, None, None, True))

    def _scan_rgb(self, grid, well: int, t: int, chans: List[int], mip: bool, zi: int, colors: Dict[int, str],
                  plow: float, phigh: float, rng: Optional[Dict[int, tuple]] = None, gen: Optional[int] = None, clean=None,
                  tones: Optional[Dict[int, tuple]] = None, bfs=None, lay_out: Optional[list] = None, smooth=None,
                  place_t: Optional[int] = None, panels: Optional[dict] = None):
        """Stitch one tile-scan grid for the checked channels (runs in a worker thread).

        Each tile's plane (Projection/MIP or the chosen Z plane) is block-averaged while loading, the
        placement is measured once per grid/T from the first channel's overlaps and cached, and all
        channels are feather-blended with that shared geometry. Returns (rgb, tile labels, note, um per px).
        The click layout (well, {field: box}) is appended to `lay_out`: the caller sends it with the picture.
        `panels` (ticked, grey, merge): `chans` are all channels, shown as one stitched panel each plus the merge of the
        ticked ones; the layout then has a third entry (panel width, panel height, mosaic px per panel px).
        """
        step = tile_scan.choose_step(grid)
        fields = [tl.f for tl in grid.tiles]

        short: Dict[int, int] = {}   # channel -> shortest Z count among its tiles, if a tile ends before this plane

        def small(job, raw=False):
            f, c = job
            k = (well, f)
            zl = self.index.get(k, {}).get(t, {}).get(c)
            if not zl:
                return None
            if not mip and zi >= len(zl):   # this tile's stack of this channel ends earlier: leave the tile out
                short[c] = min(short.get(c, len(zl)), len(zl))
                return None
            plane = self._mip_plane(k, t, c, zl) if mip else self.cache.get(zl[zi][1])
            return tile_scan.downsample(plane if raw else smooth_plane(plane, (smooth or {}).get(c)), step)

        smalls: Dict[int, Dict[int, np.ndarray]] = {}
        with ThreadPoolExecutor(max_workers=IO_THREADS) as ex:  # separate from the cache's own pool (no nested waits)
            for c in chans:
                smalls[c] = {f: s for f, s in zip(fields, ex.map(small, [(f, c) for f in fields])) if s is not None}
        if not any(smalls.values()):
            raise ValueError("none of this scan's tiles has the selected channels at this T")

        gkey = (well, grid.area, t, step)
        geo = self._scan_geo.get(gkey)
        ticked = panels["ticked"] if panels else chans
        ref_order = list(ticked) + [c for c in chans if c not in ticked]   # panels: same tile positions as the merged view
        if place_t is not None:   # Play T: the positions of the time point where it started
            geo = self._scan_geo_at(grid, place_t, ref_order, mip, zi, step)
        if geo is None:
            ref_c = next(c for c in ref_order if smalls[c])
            ref = smalls[ref_c]
            if (smooth or {}).get(ref_c):   # placement is measured on the raw tiles: smoothing must not move them
                ref = {f: small((f, ref_c), raw=True) for f in ref}
            geo = tile_scan.plan(grid, step, ref)
            if geo.measured:  # don't cache a stage-only fallback: a different plane may measure better
                self._scan_geo[gkey] = geo
        um_t = self.voxel[2] * geo.step if self.voxel else None
        if clean is not None and CLEAN_PER_TILE:   # placement above was measured on the raw tiles; clean each tile, then blend
            smalls = {c: {f: clean_planes({c: s}, um_t, clean)[c] for f, s in d.items()} for c, d in smalls.items()}
        mosaics = [tile_scan.blend(geo, smalls[c]) for c in chans]
        if clean is not None and not CLEAN_PER_TILE:   # old way: per channel on the stitched mosaic (keyed by channel, not list index)
            cm = clean_planes({c: m for c, m in zip(chans, mosaics)}, um_t, clean)
            mosaics = [cm[c] for c in chans]
        rng = rng or {}
        tones = tones or {}
        bfs = self._bf if bfs is None else bfs
        if panels is None:
            rgb = composite(mosaics, [colors[c] for c in chans], plow, phigh, as_uint8=True,
                            ranges=[rng.get(c) for c in chans], tones=[tones.get(c) for c in chans],
                            underlay=[c in bfs for c in chans])
        else:   # one panel per channel, made like the Channels view of a single field
            shrink = max(1, int(np.ceil(max(mosaics[0].shape) / GRID_TILE_PX)))
            if shrink > 1:
                mosaics = [tile_scan.downsample(m, shrink) for m in mosaics]
            by_c = dict(zip(chans, mosaics))
            pics = [composite([by_c[c]], ["#FFFFFF" if panels["grey"] else colors[c]], plow, phigh,
                              ranges=[rng.get(c)], tones=[tones.get(c)]) for c in chans]
            names = [f"C{c} {self.ch_names.get(c, '')}".strip() for c in chans]
            if len(ticked) >= 2 and panels["merge"]:
                pics.append(composite([by_c[c] for c in ticked], [colors[c] for c in ticked], plow, phigh,
                                      ranges=[rng.get(c) for c in ticked], tones=[tones.get(c) for c in ticked],
                                      underlay=[c in bfs for c in ticked]))
                names.append("Merge " + "+".join(f"C{c}" for c in ticked))
            rgb, name_labels = grid_mosaic(pics, names)
            rgb = _to_u8(rgb)
        if gen is None or gen == self._gen:
            self._last_planes = {c: m for c, m in zip(chans, mosaics) if c not in short}   # what "Auto" measures
        zm = 0 if mip else zi + 1
        shrink = 1 if panels is None else shrink
        boxes = geo.boxes if shrink == 1 else {f: tuple(v / shrink for v in b) for f, b in geo.boxes.items()}
        labels = [((x0 + x1) / 2, (y0 + y1) / 2, ("* " if (well, f, t, zm) in self.marks else "") + f"F{f}", "center")
                  for f, (x0, y0, x1, y1) in boxes.items()]
        if panels is not None:   # no tile numbers on the small panels (they covered the first one), only marks
            labels = [lab for lab in labels if lab[2].startswith("*")] + name_labels
        if lay_out is not None:   # not set here: a click would map through it before the picture is shown
            ph, pw = mosaics[0].shape[:2]
            lay_out.append((well, boxes) if panels is None else (well, boxes, (pw, ph, shrink)))
        missing = [f for f in fields if not any(f in s for s in smalls.values())]   # no channel has this tile
        note = (geo.note + (f"; missing tiles: {missing}" if missing else "") + _short_note(short, zi)
                + ("; clean applied to each tile before blending" if clean is not None and CLEAN_PER_TILE else "")
                + (f"; Play: the tile positions of T{place_t:04d} for every time point" if place_t is not None else ""))
        return rgb, labels, note, (self.voxel[2] * geo.step * shrink if self.voxel else None)

    def _scan_geo_at(self, grid, t: int, chans: List[int], mip: bool, zi: int, step: int):
        """Tile positions of time point `t` at display step `step` (kept in `_scan_geo`, also a stage-only result, so
        that Play / Load all / the video use ONE set): measured on the raw tiles of the first channel that has them."""
        well = grid.well
        gkey = (well, grid.area, t, step)
        geo = self._scan_geo.get(gkey)
        if geo is not None:
            return geo

        def raw(job):
            f, c = job
            zl = self.index.get((well, f), {}).get(t, {}).get(c)
            if not zl or (not mip and zi >= len(zl)):
                return None
            plane = self._mip_plane((well, f), t, c, zl) if mip else self.cache.get(zl[zi][1])
            return tile_scan.downsample(plane, step)

        fields = [tl.f for tl in grid.tiles]
        for c in chans:
            with ThreadPoolExecutor(max_workers=IO_THREADS) as ex:
                ref = {f: s for f, s in zip(fields, ex.map(raw, [(f, c) for f in fields])) if s is not None}
            if ref:
                geo = tile_scan.plan(grid, step, ref)
                self._scan_geo[gkey] = geo
                return geo
        raise ValueError(f"no tile of this scan has the selected channels at T{t:04d}")

    def _proj_entry(self, key, t, c):
        """Path of CQ1's own max-projection plane for (field, T, channel), or None if unavailable."""
        lst = self.proj.get(key, {}).get(t, {}).get(c)
        return lst[0][1] if lst else None

    def _focus_planes(self, key, t, chans, cdict, n: int, gen=None, window=None):
        """'clean' MIP: maximum over the n consecutive in-focus planes (rule of cq1map.pretty.focus_window: highest summed fine-detail energy of
        the marker channels = all shown channels except DAPI). -> ({channel: plane}, (z_first, z_last, n_z)) 1-based, or None (single plane,
        or superseded). The window per (field, T, channels) is remembered. `window` = (z0, z1) 0-based: use it, no energy pass (Play T keeps
        the window of its first frame, like the video export; 2026-11-27 "it was lagging").
        Speed (2026-11-27, internal test): planes are read in parallel (was one after another: ~1.5-2.8 s per frame on a network share),
        and the window's MIP is cached like the CQ1 MIP (`PlaneCache.get_mip` key), so Play T can read it ahead (`_prefetch_focus`)."""
        p = _pretty()
        zl = {c: [path for _z, path in cdict[c]] for c in chans if cdict.get(c)}
        if not zl:
            return None
        nz = min(len(v) for v in zl.values())
        if nz < 2:
            return None
        wkey = (key, t, tuple(sorted(zl)), n, zl[min(zl)][0])   # first plane = which folder (another run can have the same key)
        win = getattr(self, "_focus_win", {}).get(wkey)
        if window is not None:
            z0 = max(0, min(int(window[0]), nz - 1))
            win = (z0, max(z0, min(int(window[1]), nz - 1)))
        if win is None:   # kept with 'Keep for fast reopening': the same choice, without reading every plane
            saved = keep_mips.window_load(zl, n)
            if saved is not None and 0 <= saved[0] <= saved[1] < nz:
                win = saved
                self._focus_win = getattr(self, "_focus_win", {})
                self._focus_win[wkey] = win
        if win is None:
            # marker channels only: no DAPI, and no brightfield (its texture would pick the window; 2026-11-27)
            sig = [c for c in zl if not p.is_dapi(self.ch_names.get(c, "")) and c not in self._bf] or list(zl)
            energy = np.zeros(nz)
            for c in sig:
                if gen is not None and gen != self._gen:
                    return None
                for z, arr in enumerate(self.cache.get_now(zl[c][:nz])):   # parallel reads (network shares)
                    energy[z] += p.hp_energy(arr[::4, ::4])
            win = p.focus_window(energy, n)
            self._focus_win = getattr(self, "_focus_win", {})
            self._focus_win[wkey] = win
        z0, z1 = win
        out = {}
        for c, paths in zl.items():
            if gen is not None and gen != self._gen:
                return None
            out[c] = self.cache.get_mip(paths[z0:z1 + 1])   # parallel; result cached (same key as a prefetched one)
        return out, (z0 + 1, z1 + 1, nz)

    def _prefetch_focus(self, key, t, chans, cdict_fn, win, ahead: int = 3) -> None:
        """Play T with 'clean' + MIP: compute the in-focus MIPs (fixed window `win`, 0-based) of the next `ahead` time points in the
        background, one at a time, so the next frame is mostly ready when the timer asks for it. Skips what is cached or in flight."""
        times = self._times(key)
        if t not in times:
            return
        ti = times.index(t)
        if not hasattr(self, "_focus_pool"):
            self._focus_pool = ThreadPoolExecutor(max_workers=1)   # one MIP at a time: it uses the cache's read threads itself
            self._focus_busy = set()
        z0, z1 = win
        for j in range(1, min(ahead, len(times) - 1) + 1):
            tt = times[(ti + j) % len(times)]
            cd = cdict_fn(tt)
            for c in chans:
                zl = cd.get(c, [])
                if len(zl) <= z1:
                    continue
                refs = [r for _z, r in zl][z0:z1 + 1]
                mkey = ("mip", refs[0], refs[-1], len(refs))
                if not self.cache.ready(mkey) and keep_mips.exists(mkey):   # kept copy: into memory ahead
                    self.cache.load_ahead([refs], lambda: self.play_axis == "t")
                    continue
                if mkey in self._focus_busy or self.cache.has(mkey):
                    continue
                self._focus_busy.add(mkey)

                def job(refs=refs, mkey=mkey):
                    try:
                        if self.play_axis == "t":   # play stopped meanwhile: do not read any more
                            self.cache.get_mip(refs)
                    except Exception:
                        pass
                    finally:
                        self._focus_busy.discard(mkey)
                self._focus_pool.submit(job)

    # ---- Ortho view (2026-11-28, ported from the sibling browser; drag + PNG export as there) ----
    def _ortho_half(self) -> int:
        """Half width of the Ortho cut band in px from the thickness box (thickness n -> rows / columns centre-half..centre+half)."""
        try:
            n = int(float(self.ortho_thick_var.get()))
        except (tk.TclError, ValueError):
            n = 1
        return max(0, (max(1, n) - 1) // 2)

    def _ortho_z(self, key) -> Tuple[float, str, Optional[float]]:
        """(z step / pixel size, how it is known, pixel size um or None). CQ1: PhysicalSizeZ / PhysicalSizeX of THIS field in the
        OME xml (field_z_steps; the stage PositionZ is not the z step). Unknown = 1 plane per pixel row, said in the note."""
        if self._ortho_zsteps is None:
            try:
                self._ortho_zsteps = field_z_steps(self._loaded_path, self.index)
            except Exception as e:
                self._ortho_zsteps = ({}, f"could not read: {e}")
        steps, src = self._ortho_zsteps
        v = steps.get(key)
        if not v or not v[1]:
            return 1.0, f"z step unknown for this field ({src}): 1 plane drawn as 1 pixel row, NOT to scale", None
        return v[0] / v[1], f"Z to scale: z step {v[0]:.4g} µm, pixel {v[1]:.4g} µm ({src})", v[1]

    def _ortho_build(self, key, t, chans, cdict, colors, plow, phigh, rng, tones, bfs, mip, zi, xy_pos, half, step=None,
                     disp_px=None, gen=None, box=None, clean_s=None, smooth=None):
        """Worker side: read all Z planes of the checked channels (through the plane cache), cut XZ / YZ, compose the ortho
        layout. step None = chosen from disp_px (screen). box = zoomed XY region (x0, y0, x1, y1) full-res px, None = whole.
        -> (rgb, layout, note, um per display px) or None if superseded."""
        pages = {}
        for c in chans:
            pages[c] = self.cache.get_now([r for _z, r in cdict[c]])
            if gen is not None and gen != self._gen:
                return None
        c0 = chans[0]
        H, W = pages[c0][0].shape
        n_z = max(len(p) for p in pages.values())
        x, y = (xy_pos if xy_pos else (W // 2, H // 2))
        x, y = int(min(max(x, 0), W - 1)), int(min(max(y, 0), H - 1))
        zi = min(zi, n_z - 1)
        if clean_s is not None:   # 'clean': XY planes cleaned, sections cut from them (ortho_clean.py)
            clean_s.pre_smooth = dict(smooth or {})   # per-channel smoothing of each plane before it is cleaned
            r =ortho_clean.build(self, sys.modules[__name__], key, t, chans, cdict, colors, plow, phigh, rng, tones, bfs,
                                  mip, zi, x, y, half, pages, n_z, step, disp_px, gen, box, clean_s)
            return r
        xz, yz, xy, short = {}, {}, {}, []
        for c in chans:
            a, b = smoothed_sections(pages[c], x, y, half, (smooth or {}).get(c))
            if a.shape[0] < n_z:  # this channel's stack ends earlier: its missing planes are blank (as in the Z view)
                short.append(c)
                a = np.concatenate([a, np.zeros((n_z - a.shape[0], a.shape[1]), a.dtype)])
                b = np.concatenate([b, np.zeros((b.shape[0], n_z - b.shape[1]), b.dtype)], axis=1)
            xz[c], yz[c] = a, b
            if mip:
                xy[c] = self._mip_plane(key, t, c, cdict[c])
            else:
                xy[c] = pages[c][zi] if zi < len(pages[c]) else np.zeros((H, W), pages[c][0].dtype)
            xy[c] = smooth_plane(xy[c], (smooth or {}).get(c))
        ratio, z_note, px_um = self._ortho_z(key)
        # zoom (user 2026-11-28: "when i zoom in the ortho disappears", sibling-browser fix): as in ZEN, zooming shows a REGION of
        # XY and the sections follow it (XZ over the same x range, YZ over the same y range); the layout is recomputed, so
        # zooming in also shows more detail. Zooming the axes instead pushed XZ / YZ out of the window.
        bx0, by0, bx1, by1 = box if box else (0, 0, W, H)
        bx0, by0 = max(0, int(bx0)), max(0, int(by0))
        bx1, by1 = min(W, int(bx1)), min(H, int(by1))
        if box:
            xy = {c: a[by0:by1, bx0:bx1] for c, a in xy.items()}
            xz = {c: a[:, bx0:bx1] for c, a in xz.items()}
            yz = {c: a[by0:by1, :] for c, a in yz.items()}
        if step is None:
            total = max(by1 - by0, bx1 - bx0) + n_z * ratio + ORTHO_GAP
            step = max(1, int(round(total / (DISPLAY_OVERSAMPLE * max(400, disp_px or 900)))))
        rgb, lay = ortho_figure(xy, xz, yz, chans, colors, plow, phigh, rng, tones, bfs, step, ratio, T["image_bg"])
        lay.update(x=x, y=y, z=zi, half=half, H=H, W=W, key=key, mip=mip, shape=rgb.shape[:2],
                   ox=bx0, oy=by0, box=(bx0, by0, bx1, by1) if box else None)
        band = 2 * half + 1
        note = (f"ORTHO  XY {'MIP' if mip else f'Z {zi + 1}/{n_z}'}  |  XZ at y={y} (green)  |  YZ at x={x} (red)  |  "
                + ("" if mip else f"blue = Z {zi + 1}  |  ") + f"thickness {band} px" + (" (MIP over the band)" if band > 1 else "")
                + (f"  |  zoom: x {bx0}-{bx1}, y {by0}-{by1} (r = whole image)" if box else "")
                + f"  |  {z_note}" + (f"  |  C{', C'.join(map(str, short))}: shorter stack, missing planes blank"
                                      if short else ""))
        px = px_um if px_um else (self.voxel[2] if self.voxel else None)
        return rgb, lay, note, (px * step if px else None)

    def _render_ortho(self, key, t, chans, cdict, colors, plow, phigh, rng, tones, bfs, label, gen, disp_px, mip, zi,
                      smooth=None):
        """Ortho view, Tk-thread side: read cut position, zoom region and thickness, then build the layout in a worker
        (_ortho_build) and post it with its image ('image' message, 9th item = layout)."""
        if not chans:
            self.status_var.set("Ortho: tick at least one channel.")
            return
        half = self._ortho_half()
        pos = self._ortho_xy.get(key)
        box = self._ortho_box.get(key)
        clean_s = self._clean_settings()   # read on the Tk thread
        if clean_s is not None:
            self.status_var.set(f"{label}   |   Ortho with clean: the first picture of a field reads and cleans every plane "
                                "(up to a minute on large stacks; a newly zoomed area again, shorter); moving the cuts "
                                "afterwards is immediate ...")

        def work():
            try:
                res = self._ortho_build(key, t, chans, cdict, colors, plow, phigh, rng, tones, bfs, mip, zi, pos, half,
                                        disp_px=disp_px, gen=gen, box=box, clean_s=clean_s, smooth=smooth)
                if res is None or gen != self._gen:
                    return
                rgb, lay, note, um = res
                # the layout travels WITH its image and is set in _show on the Tk thread (sibling-browser timing fix 2026-11-28): setting
                # it here let a click / redraw map through the new region while the old image was still on screen
                self._last_planes = dict(lay.pop("xy"))   # what "Auto" measures: the XY panel ...
                self._ortho_side = lay.pop("side")        # ... and, for the maximum, XZ + YZ
                g, zr, h, w = lay["g"], lay["z_rows"], lay["h"], lay["w"]
                labels = [(3, zr - 3, "XZ"), (3, zr + g + h - 3, "XY"), (w + g + 2, zr + g + h - 3, "YZ")]
                self._results.put(("image", gen, rgb, f"{label}   |   {note}", labels, um, None, None, lay))
            except Exception as e:
                self._results.put(("error", f"{label}: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def _draw_ortho_lines(self) -> None:
        """Cut lines of the Ortho view (ZEN colours: green = XZ cut, red = YZ cut, blue = the Z plane)."""
        for a in self._ortho_artists:
            try:
                a.remove()
            except Exception:
                pass
        self._ortho_artists = []
        g = self._ortho_geo
        if (self.view_var.get() != "ortho" or not g or self._im is None
                or tuple(self._im.get_array().shape[:2]) != tuple(g["shape"])):
            return
        from matplotlib.patches import Rectangle
        xlim, ylim = self.ax.get_xlim(), self.ax.get_ylim()   # lines must not change the view (zoom stays as it is)
        s, gap, zr, h, w = g["step"], g["g"], g["z_rows"], g["h"], g["w"]
        ox, oy = g.get("ox", 0), g.get("oy", 0)   # zoomed region origin (full-res px)
        xd, yd = (g["x"] - ox + 0.5) / s - 0.5, (g["y"] - oy + 0.5) / s - 0.5
        x_in, y_in = -0.5 <= xd <= w - 0.5, -0.5 <= yd <= h - 0.5   # a cut outside the zoomed region: its line is hidden
        zd = (g["z"] + 0.5) * zr / g["n_z"] - 0.5
        y_xy, x_yz = zr + gap + yd, w + gap + zd
        segs = [((xd, xd), (zr + gap - 0.5, zr + gap + h - 0.5), "yz", x_in),   # XY: YZ cut (vertical, red)
                ((-0.5, w - 0.5), (y_xy, y_xy), "xz", y_in),                   # XY: XZ cut (horizontal, green)
                ((xd, xd), (-0.5, zr - 0.5), "yz", x_in),                      # XZ: x of the YZ cut
                ((-0.5, w - 0.5), (zd, zd), "z", True),                        # XZ: Z plane
                ((w + gap - 0.5, w + gap + zr - 0.5), (y_xy, y_xy), "xz", y_in),   # YZ: y of the XZ cut
                ((x_yz, x_yz), (zr + gap - 0.5, zr + gap + h - 0.5), "z", True)]   # YZ: Z plane
        for xs, ys, kind, inside in segs:
            if (kind == "z" and g["mip"]) or not inside:
                continue   # XY shows the MIP: no single Z plane to mark
            self._ortho_artists += self.ax.plot(xs, ys, color=ORTHO_LINE[kind], linewidth=1.0, alpha=0.9,
                                                scalex=False, scaley=False)
        band = (2 * g["half"] + 1) / s
        if band >= 2:   # thickness: the band the sections are projected over
            for (x0, y0, bw, bh, kind, inside) in [(-0.5, y_xy - band / 2, w, band, "xz", y_in),
                                                   (xd - band / 2, zr + gap - 0.5, band, h, "yz", x_in)]:
                if inside:
                    self._ortho_artists.append(self.ax.add_patch(Rectangle((x0, y0), bw, bh, facecolor=ORTHO_LINE[kind],
                                                                           alpha=0.15, edgecolor="none")))
        self.ax.set_xlim(xlim)
        self.ax.set_ylim(ylim)

    def _ortho_panel(self, xd: float, yd: float) -> Optional[str]:
        """Which Ortho panel the display point is in: "xy", "xz", "yz" or None (gap / corner / no layout)."""
        g = self._ortho_geo
        if not g:
            return None
        gap, zr, w = g["g"], g["z_rows"], g["w"]
        col, row = int(round(xd)), int(round(yd))
        if col < w and row >= zr + gap:
            return "xy"
        if col < w and row < zr:
            return "xz"
        if col >= w + gap and row >= zr + gap:
            return "yz"
        return None

    def _ortho_set(self, xd: float, yd: float, panel: Optional[str] = None) -> bool:
        """Move the cut lines to the display point (XY: x and y; XZ: x and Z; YZ: y and Z). `panel` given (drag): the point is
        clamped into that panel, so a drag past its edge keeps moving the same lines. Updates the shown layout in place, so
        the lines can be redrawn before the sections are recomputed. False = not in a panel."""
        g = self._ortho_geo
        key = self._current_key()
        if not g or key != g["key"]:
            return False
        panel = panel or self._ortho_panel(xd, yd)
        if panel is None:
            return False
        s, gap, zr, h, w = g["step"], g["g"], g["z_rows"], g["h"], g["w"]
        col, row = int(round(xd)), int(round(yd))
        cx = min(max(col, 0), w - 1)
        ry = min(max(row - zr - gap, 0), h - 1)
        x, y, z = g["x"], g["y"], None
        ox, oy = g.get("ox", 0), g.get("oy", 0)   # zoomed region origin
        zidx = _z_index(g["n_z"], zr)
        if panel == "xy":
            x, y = ox + cx * s + s // 2, oy + ry * s + s // 2
        elif panel == "xz":
            x, z = ox + cx * s + s // 2, int(zidx[min(max(row, 0), zr - 1)])
        else:
            y, z = oy + ry * s + s // 2, int(zidx[min(max(col - w - gap, 0), zr - 1)])
        x, y = int(min(max(x, 0), g["W"] - 1)), int(min(max(y, 0), g["H"] - 1))
        self._ortho_xy[key] = [x, y]
        g["x"], g["y"] = x, y
        if z is not None:
            if self.mip_var.get():
                self.mip_var.set(False)   # a Z chosen in a section: show that plane in XY
                g["mip"] = False
            self.z_var.set(z)
            g["z"] = z
        return True

    def _ortho_click(self, xd: float, yd: float) -> None:
        """Click in a panel moves the cut lines there (as in ZEN)."""
        if self._ortho_set(xd, yd):
            self._render()

    def _ortho_drag_to(self, xd: float, yd: float) -> None:
        """Left drag in the Ortho view (user 2026-11-28: "add dragging the crosshair"): the lines follow the mouse at once;
        the sections are recomputed as fast as they come back (at most one render in flight, the latest position wins), and
        once more on release."""
        if not self._ortho_set(xd, yd, panel=self._ortho_drag):
            return
        self._draw_ortho_lines()
        self.canvas.draw_idle()
        self._ortho_request()

    def _ortho_request(self) -> None:
        """Re-render the Ortho view during a drag / pan / zoom: at most one render in flight, the latest state wins."""
        if self._ortho_inflight and time.time() - self._ortho_inflight < 2.0:
            self._ortho_pending = True
        else:
            self._ortho_inflight = time.time()
            self._render()

    def _ortho_full_point(self, xd: float, yd: float) -> Optional[Tuple[float, float]]:
        """Full-res (x, y) under a display point: XY gives both, XZ gives x (y = region centre), YZ gives y."""
        g = self._ortho_geo
        panel = self._ortho_panel(xd, yd)
        if not g or panel is None:
            return None
        s, gap, zr = g["step"], g["g"], g["z_rows"]
        bx0, by0, bx1, by1 = g["box"] or (0, 0, g["W"], g["H"])
        fx = g["ox"] + (xd + 0.5) * s if panel in ("xy", "xz") else (bx0 + bx1) / 2
        fy = g["oy"] + (yd - zr - gap + 0.5) * s if panel in ("xy", "yz") else (by0 + by1) / 2
        return fx, fy

    def _ortho_set_box(self, key, box) -> None:
        """Store a zoom region (clamped into the image, aspect kept); the whole image or more = no zoom."""
        g = self._ortho_geo
        W, H = g["W"], g["H"]
        x0, y0, x1, y1 = box
        bw, bh = x1 - x0, y1 - y0
        if bw >= W and bh >= H:
            self._ortho_box.pop(key, None)
            return
        bw, bh = min(bw, W), min(bh, H)
        x0 = min(max(x0, 0), W - bw)
        y0 = min(max(y0, 0), H - bh)
        self._ortho_box[key] = (int(round(x0)), int(round(y0)), int(round(x0 + bw)), int(round(y0 + bh)))

    def _ortho_zoom(self, xd: float, yd: float, k: float) -> None:
        """Wheel in the Ortho view: zoom the XY region about the point under the mouse; XZ / YZ follow (as in ZEN)."""
        g = self._ortho_geo
        key = self._current_key()
        if not g or key != g["key"]:
            return
        # size from the region last ASKED for (quick wheel steps add up even while a render is still running); the mouse
        # point maps through the layout on screen (sibling-browser timing fix 2026-11-28)
        before = self._ortho_box.get(key)
        x0, y0, x1, y1 = before or (0, 0, g["W"], g["H"])
        p = self._ortho_full_point(xd, yd) or ((x0 + x1) / 2, (y0 + y1) / 2)
        bw, bh = (x1 - x0) * k, (y1 - y0) * k
        if min(bw, bh) < 32:   # stop at ~32 camera px across
            return
        nx0, ny0 = p[0] - (p[0] - x0) * k, p[1] - (p[1] - y0) * k
        self._ortho_set_box(key, (nx0, ny0, nx0 + bw, ny0 + bh))
        if self._ortho_box.get(key) != before:
            self._ortho_request()

    def _ortho_centre(self) -> None:
        """Button 'Centre': put the cuts of this field back to the middle of the image."""
        key = self._current_key()
        if key is not None:
            self._ortho_xy.pop(key, None)
        self._render()

    def _export_ortho(self, key) -> str:
        """Save the Ortho view as shown (same cut lines, thickness, channels, colours, contrast, tone) at full resolution
        (1 image px = 1 camera px in XY; Z to the same scale when the z step is known). Cut lines drawn in, 1 px. + .txt."""
        g = self._ortho_geo
        if not g or g["key"] != key:
            messagebox.showinfo("Save PNG", "Wait until the Ortho view is on screen.")
            return "break"
        times = self._times(key)
        t = times[min(self.t_var.get(), len(times) - 1)]
        cdict = self.index[key][t]
        chans = [c for c in self.channels if self.ch_vars[c].get() and c in cdict]
        if not chans:
            return "break"
        name = re.sub(r"[^\w.-]+", "_", self._key_text(*key, well_id=False))
        box = g.get("box")   # the area on screen (None = whole image); saved as shown (user 2026-11-29, as in sibling-browser)
        region = f"_zoom_x{box[0]}-{box[2]}_y{box[1]}-{box[3]}" if box else ""
        path = filedialog.asksaveasfilename(
            title="Save Ortho view as PNG" + (" (zoomed area)" if box else ""), defaultextension=".png",
            initialdir=self._export_dir,
            initialfile=f"{name}_T{t:04d}_ortho_x{g['x']}_y{g['y']}_" + ("MIP" if g["mip"] else f"z{g['z'] + 1}") + "_"
                        + "+".join(f"C{c}" for c in chans) + region + ".png", filetypes=[("PNG", "*.png")])
        if not path:
            return "break"
        self._export_dir = os.path.dirname(path)
        colors = {c: self.ch_colors[c] for c in chans}
        plow, phigh, tones, bfs = self.plow_var.get(), self.phigh_var.get(), self._tones(), set(self._bf)
        rng = {c: g["ranges"][c] for c in chans if c in g["ranges"]}   # the contrast on screen (also when not locked)
        mip, zi, half, pos = g["mip"], g["z"], g["half"], (g["x"], g["y"])
        files = {c: [r if isinstance(r, str) else f"{r[0]} page {r[1]}" for _z, r in cdict[c]] for c in chans}
        self._exporting = True
        self.status_var.set("Saving the Ortho view (full resolution) ...")

        cs_x = self._clean_now   # 'clean' as on screen (read on the Tk thread)
        smooth = dict(self._smooth_now)
        snap = self._frozen_for_export()

        def work():
            try:
                rgb, lay, note, um = snap._ortho_build(key, t, chans, cdict, colors, plow, phigh, rng, tones, bfs, mip, zi,
                                                       pos, half, step=1, box=box, clean_s=cs_x, smooth=smooth)
                zr, gap, h, w = lay["z_rows"], lay["g"], lay["h"], lay["w"]
                x, y = lay["x"] - lay["ox"], lay["y"] - lay["oy"]   # cut position inside the saved area
                zrow = int((lay["z"] + 0.5) * zr / lay["n_z"])
                col = {k: (_hex_to_rgb(v) * 255 + 0.5).astype(np.uint8) for k, v in ORTHO_LINE.items()}
                if 0 <= x < w:   # a cut outside the zoomed area has no line (as on screen)
                    rgb[zr + gap:, x] = col["yz"]; rgb[:zr, x] = col["yz"]                         # YZ cut (red)
                if 0 <= y < h:
                    rgb[zr + gap + y, :w] = col["xz"]; rgb[zr + gap + y, w + gap:] = col["xz"]     # XZ cut (green)
                if not mip:
                    rgb[zrow, :w] = col["z"]; rgb[zr + gap:, w + gap + zrow] = col["z"]       # Z plane (blue)
                note = note.replace(" (r = whole image)", "")
                saved = (f"saved area: zoomed, x {box[0]}-{box[2]}, y {box[1]}-{box[3]} of {lay['W']} x {lay['H']} px"
                         if box else "saved area: whole image")
                desc = (f"CQ1 StackBrowser Ortho view: {snap._loaded_path} | {snap._key_text(*key)} T{t}; {saved}; {note}; "
                        f"layout as ZEN "
                        f"Ortho: XZ above XY, YZ right of XY, {ORTHO_GAP} px gaps; cut lines drawn in (1 px; green XZ, red YZ"
                        + ("" if mip else ", blue Z") + "); channels "
                        + ", ".join(f"C{c} {snap.ch_names.get(c, '')} {colors[c]} range {lay['ranges'][c][0]:.0f}-"
                                    f"{lay['ranges'][c][1]:.0f}" + (f" tone {tones[c]}" if tones.get(c) else "") for c in chans)
                        + "; Z planes repeated to scale (nearest plane, no interpolation); XY "
                        + ("= MIP of all Z (CQ1 Projection plane when present)" if mip else f"= Z {zi + 1}")
                        + "; source planes: " + "; ".join(f"C{c}: {', '.join(v)}" for c, v in files.items()))
                if smooth_text(smooth, chans):
                    desc += " | " + smooth_text(smooth, chans) + ", XY planes smoothed, XZ / YZ cut from them; display only"
                save_png(path, rgb, um, desc)
                if cs_x is not None:
                    desc += (" | CLEAN display, XY planes cleaned at full resolution and XZ / YZ cut from them: "
                             + clean_legend(cs_x, haze=bool(um), nonlinear=bool(tones)))
                    save_png(path, rgb, um, desc)
                with open(os.path.splitext(path)[0] + ".txt", "w", encoding="utf-8") as fh:
                    fh.write(desc + "\n")
                self._results.put(("export", f"Saved Ortho view: {path} ({rgb.shape[1]} x {rgb.shape[0]} px) + .txt"))
            except Exception as e:
                self._results.put(("error", f"Ortho PNG: {e}"))
            finally:
                self._exporting = False
        threading.Thread(target=work, daemon=True).start()
        return "break"

    def _prefetch_focus_near(self, key, t, chans, follow_k, win, plane_bytes: int) -> None:
        """Stepping T by hand with 'clean' + MIP (not playing): read ahead, while this frame is on screen, all Z planes of T+1 and
        T-1 (the next frame's in-focus search reads every Z) and, with 'follow ±k', the window planes of T+k+1 and T-k-1 (the one
        new neighbour after a step). Speed survey 2026-11-28 (internal test): a clean frame was ~1 s of
        opening its 52 small files on a network share, the computing < 0.1 s. At most a quarter of the cache; dropped when the user moves on."""
        times = self._times(key)
        if t not in times:
            return
        ti = times.index(t)
        paths: List = []

        n_focus = getattr(self._clean_now, "focus_planes", 0)

        def add(j, z0=None, z1=None):
            if 0 <= ti + j < len(times):
                cd = self.index[key].get(times[ti + j], {})
                if n_focus and self._is_kept(key, times[ti + j], cd, chans, n_focus):
                    return   # kept in-focus MIP: its planes are not needed
                for c in chans:
                    refs = [r for _z, r in cd.get(c, [])]
                    paths.extend(refs if z0 is None else refs[z0:z1 + 1])
        add(1); add(-1)
        if follow_k:
            add(follow_k + 1, *win); add(-follow_k - 1, *win)
        fit = max(1, self.cache.max_bytes // 4 // max(1, plane_bytes))
        self.cache.prefetch(paths[:fit])

    def _read_ahead_channels(self, token, key, t, shown_chans, cdict, mip: bool, zi: int) -> None:
        """Worker side, after a single image is up: read the UNTICKED channels of this field / T, so ticking one shows it at
        once (2026-11-28, "after ticking the channels didnt immediately show"; internal test).
        Single Z: their plane at this Z. MIP: CQ1's Projection plane, else their MIP, one channel after another (a whole
        stack each). Starts only if nothing changed for 0.4 s (not while stepping quickly) and gives way as soon as `token`
        changes; a channel the user has just ticked is finished, not started again. Not for compressed stacks (20-80 MB per
        plane), and no MIPs read ahead in the lite profile."""
        time.sleep(0.4)
        if token != self._ra_token:
            return
        mips = []
        planes = []
        for c in sorted(cdict):
            zl = cdict[c]
            if c in shown_chans or not zl:
                continue
            first = zl[0][1]
            if isinstance(first, tuple) and first[2] is None:
                continue
            if not mip:
                if zi < len(zl):
                    planes.append(zl[zi][1])
            elif self._proj_entry(key, t, c):
                planes.append(self._proj_entry(key, t, c))
            elif not LITE:
                mips.append([p for _z, p in zl])
        try:
            if planes:
                self.cache.prefetch(planes)
            with self._ra_lock:
                for refs in mips:
                    if token != self._ra_token:
                        return
                    self.cache.get_mip(refs, stop=lambda: token != self._ra_token)
        except Exception:
            pass   # only a head start: reading the channel when it is ticked reports real problems

    def _mip_plane(self, key, t, c, zl) -> np.ndarray:
        """MIP over Z of one channel: the single Projection plane if present, else a max over all Z planes."""
        pe = self._proj_entry(key, t, c)
        if pe:
            return self.cache.get(pe)
        return self.cache.get_mip([p for _z, p in zl])   # running max, planes not cached (see PlaneCache.get_mip)

    def _prefetch_play(self, key, t, chans, mip: bool, zi: int, shown_bytes: int) -> None:
        """Play T: read the coming time points ahead, as many as fit into 3/4 of the cache (so a loop that fits stays in memory).
        Single Z: only the plane on screen of each T (no Z neighbours: they took most of the share's bandwidth and pushed finished
        frames out of the cache). MIP: CQ1's Projection plane where there is one, else the MIP itself is computed here, one time
        point at a time (before: the raw planes of 7 time points, read a second time by the frame on screen, and ~120 MB per time
        point that pushed the finished MIPs out). 2026-11-29, "the video is still lagging", internal test"""
        times = self._times(key)
        if t not in times:
            return
        ti = times.index(t)
        n = len(times)
        fit = max(1, self.cache.max_bytes * 3 // 4 // max(1, shown_bytes * max(1, len(chans))))   # time points that fit
        planes: List = []
        mips: List = []
        kept: List = []   # MIPs with a copy kept on this computer: loaded ahead, not computed
        have = 0   # time points of this loop that are in memory (status line)
        for j in range(n):
            tt = times[(ti + j) % n]
            cd = self.index[key].get(tt, {})
            ready = True
            for c in chans:
                zl = cd.get(c, [])
                if not zl:
                    continue
                pe = self._proj_entry(key, tt, c) if mip else None
                if mip and not pe:
                    refs = [r for _z, r in zl]
                    mkey = self.cache.mip_key(refs)
                    ready = ready and self.cache.ready(mkey)
                    if 0 < j < fit:
                        if not self.cache.ready(mkey) and keep_mips.exists(mkey):
                            kept.append(refs)
                        else:
                            mips.append(refs)
                elif pe or zi < len(zl):
                    ref = pe or zl[zi][1]
                    ready = ready and self.cache.has(ref)
                    if 0 < j < fit:
                        planes.append(ref)
            have += ready
        self._play_have = (have, n)
        first =next((zl[0][1] for zl in self.index[key].get(t, {}).values() if zl), None)
        if isinstance(first, tuple) and first[2] is None:   # compressed stacks (20-80 MB reads): never queue more than before
            planes, mips = planes[:7 * len(chans)], mips[:3 * len(chans)]
        self.cache.prefetch(planes)
        if kept:
            self.cache.load_ahead(kept, lambda: self.play_axis == "t")
        # one background thread; a newer frame replaces the list, so it always works on what comes next
        self._play_ahead = (key, tuple(chans), mips)
        if mips and not getattr(self, "_play_ahead_running", False):
            self._play_ahead_running = True
            threading.Thread(target=self._play_ahead_work, daemon=True).start()

    def _play_ahead_work(self) -> None:
        """Compute the MIPs listed in `_play_ahead` (nearest time point first) while Play T runs, then end."""
        failed = set()
        try:
            while self.play_axis == "t":
                todo = False
                for refs in self._play_ahead[2]:
                    mkey = self.cache.mip_key(refs)
                    if mkey in failed or self.cache.has(mkey):
                        continue
                    todo = True
                    try:
                        if self.cache.get_mip(refs, stop=lambda: self.play_axis != "t") is None:
                            continue   # the frame on screen is computing this one: take the one after it
                    except Exception:
                        failed.add(mkey)   # reading it for the screen reports the problem
                    break   # start again from the newest list (its first entry is the next picture)
                else:
                    if not todo:
                        return
                    time.sleep(0.05)
        finally:
            self._play_ahead_running = False

    def _prefetch_neighbours(self, key, t, chans, mip, zi) -> None:
        """Warm the cache for what you're likely to look at next: next field and next T (not used during Play T: `_prefetch_play`)."""
        paths: List = []
        targets = []
        first = next((zl[0][1] for zl in self.index[key][t].values() if zl), None)
        compressed = isinstance(first, tuple) and first[2] is None   # 20-80 MB reads: guess less far ahead
        # the next line of the list (one well since 2026-12-06; until 2026-12-07 the position among ALL fields was compared
        # here, so nothing was read ahead in any well but the first)
        if key in self.shown and self.shown.index(key) + 1 < len(self.shown):
            nk = self.shown[self.shown.index(key) + 1]
            if t in self.index[nk]:
                targets.append((nk, t))
        times = self._times(key)
        ti = times.index(t)
        if ti + 1 < len(times):
            targets.append((key, times[ti + 1]))
        for k, tt in targets:
            cd = self.index[k][tt]
            for c in chans:
                zl = cd.get(c, [])
                if not zl:
                    continue
                if mip:
                    pe = self._proj_entry(k, tt, c)
                    if not pe and self.cache.has(self.cache.mip_key([p for _z, p in zl])):
                        continue   # the MIP is there or kept: its planes are not needed (2026-11-29)
                    paths += [pe] if pe else [p for _z, p in zl]
                else:
                    paths.append(zl[min(zi, len(zl) - 1)][1])
        if not mip:
            # scrubbing through Z: the planes next to the current one are what the next key press needs
            reach = 1 if (LITE or compressed) else 2
            near = []
            for dz in range(1, reach + 1):
                for sign in (1, -1):
                    for c in chans:
                        zl = self.index[key][t].get(c, [])
                        if 0 <= zi + sign * dz < len(zl):
                            near.append(zl[zi + sign * dz][1])
            paths = near + paths
        if compressed:   # never guess more than half the cache: large mosaic planes would push out what is on screen
            fit = max(1, self.cache.max_bytes // 2 // (first[3][0] * first[3][1] * np.dtype(first[4]).itemsize))
            paths = paths[:fit]
        self.cache.prefetch(paths)

    # ---- compressed stacks: find the page positions in the background ----
    def _start_page_walk(self) -> None:
        """Once the first image of a folder of compressed stacks is up: walk each file's page headers in the background
        (the current file first), so a later Z plane / channel / file does not have to wait for it."""
        keys = self._walk_keys
        self._walk_keys = None
        if not keys:
            return
        i = max(0, keys.index(self._current_key())) if self._current_key() in keys else 0
        todo: "queue.Queue" = queue.Queue()
        for k in keys[i:] + keys[:i]:
            todo.put(self.sources[k])
        stop = self._walk_stop

        def work():
            while not stop.is_set():
                try:
                    path = todo.get_nowait()
                except queue.Empty:
                    return
                try:
                    find_pages(path, stop=stop)
                except Exception:
                    pass   # only a head start: reading the plane reports real problems
        for _ in range(2 if LITE else 4):   # latency-bound small reads: a few files side by side
            threading.Thread(target=work, daemon=True).start()

    def _render_overview(self) -> None:
        """Contact sheet: one small tile per field at the current T, built in the background.

        Follows the MIP checkbox: single Z plane (the Z slider's plane) by default; with MIP on, CQ1's
        Projection planes (1 read per field/channel) when available, else the middle Z plane.
        Thumbnails are kept in RAM only, so toggling channels/colours/contrast re-renders instantly
        after the first load.
        """
        key = self._current_key() or self.keys[0]
        times = self._times(key)
        self.t_scale.configure(from_=0, to=len(times) - 1)
        self.t_scale.state(["disabled" if len(times) < 2 else "!disabled"])  # nothing to slide with one time point
        self.t_var.set(min(self.t_var.get(), len(times) - 1))
        t = times[self.t_var.get()]
        chans = [c for c in self.channels if self.ch_vars[c].get()]
        if not chans:
            self.status_var.set("All images: tick at least one channel.")
            if self._blank:   # nothing is on its way: no "Loading" message
                self._show_loading(None)
            return
        colors = {c: self.ch_colors[c] for c in chans}
        plow, phigh = self.plow_var.get(), self.phigh_var.get()
        rng = self._ranges()
        tones = self._tones()
        bfs = set(self._bf)
        keys = list(self.keys)
        mip, zi = self.mip_var.get(), self.z_var.get()
        zsel = "mip" if mip else zi  # part of the thumbnail key: MIP and each Z plane are separate thumbnails

        self._gen += 1
        gen = self._gen
        self._view_info = None   # no time stamp on the all-images sheet
        label = (f"All {len(keys)} images in folder  T{t:04d}  " + ("MIP" if mip else f"Z {zi + 1}") + "  "
                 + "+".join(f"C{c}" for c in chans) + "  - click one to open it")

        def work():
            try:
                need = [(k, c) for k in keys if t in self.index[k] for c in chans
                        if c in self.index[k][t] and (k, t, c, zsel) not in self._thumbs]
                done = [0]
                used_fallback = [False]

                def load(kc):
                    k, c = kc
                    if gen != self._gen:
                        return
                    zl = self.index[k][t][c]
                    pe = self._proj_entry(k, t, c) if mip else None
                    if not mip and zi >= len(zl):   # this channel's stack ends earlier (camera dropout): blank
                        self._thumbs[(k, t, c, zsel)] = None
                        done[0] += 1
                        return
                    if pe:
                        plane = _read_plane(pe)  # bypass the plane cache: only the thumbnail is kept
                    else:
                        if mip:  # no Projection plane for this field: show its middle Z plane instead
                            used_fallback[0] = True
                        plane = _read_plane(zl[len(zl) // 2 if mip else zi][1])
                    step = max(1, int(np.ceil(max(plane.shape) / THUMB_PX)))
                    self._thumbs[(k, t, c, zsel)] = plane[::step, ::step].copy()
                    done[0] += 1
                    if done[0] % 4 == 0 or done[0] == len(need):
                        self._results.put(("status", gen, f"All images: loading thumbnails {done[0]}/{len(need)} ..."))

                if need:
                    with ThreadPoolExecutor(max_workers=max(4, IO_THREADS * 2)) as ex:
                        list(ex.map(load, need))
                if gen != self._gen:
                    return
                order, per_tile = [], []
                for k in keys:
                    arrs = [self._thumbs[(k, t, c, zsel)] for c in chans if (k, t, c, zsel) in self._thumbs]
                    if (arrs and any(a is not None for a in arrs)
                            and len(arrs) == sum(1 for c in chans if c in self.index[k].get(t, {}))):
                        order.append(k)
                        per_tile.append(arrs)
                if not order:
                    self._results.put(("error", "All images: no thumbnails available at this T."))
                    return
                # images can differ in size and shape (stitched mosaics): every tile is shown WHOLE, centred in a
                # cell as large as the largest one (cropping all to the smallest cut mosaics off)
                sizes = [(min(a.shape[0] for a in arrs if a is not None), min(a.shape[1] for a in arrs if a is not None))
                         for arrs in per_tile]
                h, w = max(s[0] for s in sizes), max(s[1] for s in sizes)
                n_short = sum(1 for arrs in per_tile if any(a is None for a in arrs))
                tiles, names = [], []
                for k, arrs, (th, tw) in zip(order, per_tile, sizes):
                    cs = [c for c in chans if (k, t, c, zsel) in self._thumbs]
                    blank = np.zeros((th, tw), np.float32)   # a channel whose stack ends before this Z
                    img = composite([blank if a is None else a[:th, :tw] for a in arrs], [colors[c] for c in cs],
                                    plow, phigh, ranges=[rng.get(c) for c in cs], tones=[tones.get(c) for c in cs],
                                    underlay=[c in bfs for c in cs])
                    cell = np.full((h, w, 3), 0.09, np.float32)   # padded AFTER composing: padding must not shift contrast
                    y0, x0 = (h - th) // 2, (w - tw) // 2
                    cell[y0:y0 + th, x0:x0 + tw] = img
                    tiles.append(cell)
                    star = "* " if (k[0], k[1], t, 0 if mip else zi + 1) in self.marks else ""
                    names.append(star + self._sheet_name(*k))
                rgb, tile_labels = grid_mosaic(tiles, names)
                rgb = _to_u8(rgb)
                cols = int(np.ceil(np.sqrt(len(tiles))))
                note = "  (middle Z plane: no Projection plane)" if used_fallback[0] else ""
                if n_short:
                    note += (f"   |   ⚠ {n_short} image(s) have a channel with fewer Z planes: "
                             f"that channel is blank at Z {zi + 1}")
                self._results.put(("image", gen, rgb, label + note, tile_labels, None, None, None, None, None,
                                   (cols, h, w, order)))   # the sheet's click layout travels with the picture
            except Exception as e:
                self._results.put(("error", f"All images: {e}"))
        self.status_var.set("All images: loading ...")
        threading.Thread(target=work, daemon=True).start()

    # ---- zoom / pan of the main image ----
    def _reset_zoom(self) -> None:
        """Key r: whole image again. Ortho view: drop the zoom region of this field and rebuild the layout."""
        if self._compare_shown:
            self.compare.reset_zoom()
            return
        if self._im is None:
            return
        if self.view_var.get() == "ortho":   # Ortho: back to the whole image (the layout is recomputed)
            key = self._current_key()
            if key is not None and self._ortho_box.pop(key, None) is not None:
                self._render()
        h, w = self._im.get_array().shape[:2]
        self.ax.set_xlim(-0.5, w - 0.5)
        self.ax.set_ylim(h - 0.5, -0.5)
        self._redraw_bar()
        self.canvas.draw_idle()

    def _zoom_scroll(self, e) -> None:
        """Mouse wheel: zoom the image at the cursor (axes limits). Ortho view: zoom an XY region instead (_ortho_zoom)."""
        if self._im is None or self._blank or e.inaxes is not self.ax or e.xdata is None:
            return
        if self.view_var.get() == "ortho" and self._ortho_geo:   # zoom a region; the sections stay in view
            self._ortho_zoom(e.xdata, e.ydata, 0.8 if e.button == "up" else 1.25)
            return
        k = 0.8 if e.button == "up" else 1.25
        h, w = self._im.get_array().shape[:2]
        x0, x1 = self.ax.get_xlim()
        y1, y0 = self.ax.get_ylim()
        nx0, nx1 = e.xdata - (e.xdata - x0) * k, e.xdata + (x1 - e.xdata) * k
        ny0, ny1 = e.ydata - (e.ydata - y0) * k, e.ydata + (y1 - e.ydata) * k
        if nx1 - nx0 >= w or ny1 - ny0 >= h:      # zoomed out to the whole image: back to the full view
            self._reset_zoom()
            return
        if nx1 - nx0 < 20 or ny1 - ny0 < 20:      # stop at ~20 px across
            return
        self.ax.set_xlim(nx0, nx1)
        self.ax.set_ylim(ny1, ny0)
        self._redraw_bar()
        self.canvas.draw_idle()

    def _is_zoomed(self) -> bool:
        if self._im is None:
            return False
        h, w = self._im.get_array().shape[:2]
        x0, x1 = self.ax.get_xlim()
        y1, y0 = self.ax.get_ylim()
        return x1 - x0 < w - 0.01 or y1 - y0 < h - 0.01

    def _pan_press(self, e) -> None:
        """Start of a press on the image: remember it (drag = pan, no drag = click). Ortho view: a left press in a panel grabs
        the crosshair; right / middle press remembers the zoom region to move."""
        if e.button in (1, 2, 3) and not self._blank and e.inaxes is self.ax and e.xdata is not None:
            self._pan = (e.xdata, e.ydata, e.x, e.y, e.button)
            self._pan_moved = False
            # Ortho view: a left press in a panel grabs the crosshair (left drag moves the cuts, not the image;
            # right / middle drag still moves the image)
            self._ortho_drag = (self._ortho_panel(e.xdata, e.ydata)
                                if e.button == 1 and self.view_var.get() == "ortho" else None)
            g = self._ortho_geo
            self._ortho_pan0 = None
            if e.button in (2, 3) and self.view_var.get() == "ortho" and g and self._ortho_box.get(g["key"]):
                x0, x1 = self.ax.get_xlim()   # full-res px per screen px; start = the region last asked for
                self._ortho_pan0 = (self._ortho_box[g["key"]], g["step"] * (x1 - x0) / max(1.0, self.ax.bbox.width),
                                    e.x, e.y)

    def _pan_motion(self, e) -> None:
        """Drag: Ortho left = move the crosshair, Ortho right / middle = move the zoom region, other views = pan the image."""
        if self._pan is None or e.inaxes is not self.ax or e.xdata is None:
            return
        xd, yd, xp, yp, button = self._pan
        if button == 1 and self._ortho_drag:
            if not self._pan_moved and abs(e.x - xp) < PAN_DRAG_PX and abs(e.y - yp) < PAN_DRAG_PX:
                return   # a shaky click stays a click
            self._pan_moved = True
            self._ortho_drag_to(e.xdata, e.ydata)
            return
        if self.view_var.get() == "ortho":   # right / middle drag moves the zoomed region (sections follow)
            if self._ortho_pan0 is not None and button in (2, 3):
                (bx0, by0, bx1, by1), per_px, px0, py0 = self._ortho_pan0
                if not self._pan_moved and abs(e.x - px0) < PAN_DRAG_PX and abs(e.y - py0) < PAN_DRAG_PX:
                    return
                self._pan_moved = True
                dx, dy = (e.x - px0) * per_px, (e.y - py0) * per_px   # screen y points up
                self._ortho_set_box(self._current_key(), (bx0 - dx, by0 + dy, bx1 - dx, by1 + dy))
                self._ortho_request()
            return
        if not self._pan_moved:
            if button == 1 and not self._is_zoomed():   # whole image in view: nothing to move, it stays a click
                return
            if abs(e.x - xp) < PAN_DRAG_PX and abs(e.y - yp) < PAN_DRAG_PX:   # a shaky click is not a drag
                return
            self._pan_moved = True
        dx, dy = xd - e.xdata, yd - e.ydata
        x0, x1 = self.ax.get_xlim()
        y1, y0 = self.ax.get_ylim()
        self.ax.set_xlim(x0 + dx, x1 + dx)
        self.ax.set_ylim(y1 + dy, y0 + dy)
        self._redraw_bar()
        self.canvas.draw_idle()

    def _pan_release(self, e) -> None:
        """End of a press on the image: a left press that did not drag is a click (opens a tile / puts or removes a crop box)."""
        pan, moved = self._pan, self._pan_moved
        self._pan, self._pan_moved = None, False
        drag, self._ortho_drag = self._ortho_drag, None
        pan0, self._ortho_pan0 = self._ortho_pan0, None
        if (drag or pan0) and moved:   # end of a crosshair drag / region pan: the sections of the final position
            if drag and e.inaxes is self.ax and e.xdata is not None:
                self._ortho_set(e.xdata, e.ydata, panel=drag)   # the release point counts, also if its move event was lost
            self._ortho_pending = False
            self._ortho_inflight = 0.0
            self._render()
            return
        if pan is not None and pan[4] == 1 and e.button == 1 and not moved:
            self._on_canvas_click(e)

    def _track_hover(self, e) -> None:
        self._hover = (e.xdata, e.ydata) if (e.inaxes is self.ax and e.xdata is not None) else None

    def _tile_at(self, x: float, y: float):
        """(well, field) of the all-images tile at image position (x, y), or None (gap / outside / no sheet)."""
        if not (self.overview_var.get() and self._ov_layout):
            return None
        cols, h, w, order = self._ov_layout
        col, row = int(x // (w + GRID_GAP)), int(y // (h + GRID_GAP))
        if x < 0 or y < 0 or x % (w + GRID_GAP) >= w or y % (h + GRID_GAP) >= h or not 0 <= col < cols:
            return None
        i = row * cols + col
        return order[i] if 0 <= i < len(order) else None

    def _on_canvas_click(self, event) -> None:
        """A click on a tile (all-images sheet or stitched tile scan) opens that field in the single view."""
        if event.button != 1:
            return
        if not (event.inaxes is self.ax and event.xdata is not None and event.ydata is not None):
            return
        if self._crop_active():   # crop mode: a click puts / removes a box (the single view has no other click action)
            self._crop_click(event)
            return
        if self.view_var.get() == "ortho" and self._ortho_geo:
            self._ortho_click(event.xdata, event.ydata)
            return
        if self.view_var.get() == "scan" and self._scan_layout:
            well, boxes = self._scan_layout[:2]
            x, y = event.xdata, event.ydata
            if len(self._scan_layout) > 2:   # channel panels: the same place in whichever panel was clicked
                pw, ph, _ = self._scan_layout[2]
                x, y = x % (pw + GRID_GAP), y % (ph + GRID_GAP)
            hits = [(abs(x - (x0 + x1) / 2) + abs(y - (y0 + y1) / 2), f)
                    for f, (x0, y0, x1, y1) in boxes.items()
                    if x0 <= x < x1 and y0 <= y < y1 and (well, f) in self.keys]
            if hits:  # nearest tile centre wins in the overlap strips
                key = (well, min(hits)[1])
                self._set_view("single", render=False)
                self._select_key(key)
                self._render()
            return
        if not (self.overview_var.get() and self._ov_layout):
            return
        cols, h, w, order = self._ov_layout
        col, row = int(event.xdata // (w + GRID_GAP)), int(event.ydata // (h + GRID_GAP))
        i = row * cols + col
        if not (0 <= col < cols and 0 <= i < len(order)):
            return
        self._set_view("single", render=False)
        self._select_key(order[i])
        self._render()

    def _draw_scale_bar(self, rgb: np.ndarray, um_per_px) -> None:
        """White scale bar with its length, bottom-right of the image. Length: the 'nice' value (1, 2, 5, 10 ...) closest
        to a fifth of the image width. `um_per_px` is the pixel size of what is on screen (None: no bar, e.g. the
        all-images sheet whose tiles have different downsampling, or an unknown voxel size)."""
        for a in self._bar_artists:
            try:
                a.remove()
            except Exception:
                pass
        self._bar_artists = []
        if not (self.scale_var.get() and um_per_px):
            return
        x_left, x_right = self.ax.get_xlim()       # the visible part: the bar stays in the corner when zoomed
        y_bottom, y_top = self.ax.get_ylim()
        keep = (x_left, x_right, y_bottom, y_top)
        xy = self._ortho_xy_rect(rgb)
        if xy:                                      # Ortho view: the bar sits inside the XY panel, not across the sections
            x_left, x_right, y_top, y_bottom = xy
        w, h = x_right - x_left, y_bottom - y_top
        nice = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000]
        length = min(nice, key=lambda v: abs(v - w * um_per_px / 5))
        px = length / um_per_px
        x1, y = x_left + w * 0.97, y_top + h * 0.965
        self._bar_artists = [
            self.ax.plot([x1 - px, x1], [y, y], color="white", lw=3, solid_capstyle="butt")[0],
            self.ax.text(x1 - px / 2, y - h * 0.012, f"{length:g} µm" if length < 1000 else f"{length / 1000:g} mm",
                         color="white", fontsize=9, ha="center", va="bottom",
                         bbox=dict(boxstyle="round,pad=0.2", facecolor=T["image_bg"], alpha=0.6, edgecolor="none")),
        ]
        self.ax.set_xlim(keep[0], keep[1])          # drawing the bar must never change the zoom
        self.ax.set_ylim(keep[2], keep[3])

    def _ortho_xy_rect(self, rgb) -> Optional[Tuple[float, float, float, float]]:
        """(left, right, top, bottom) of the XY panel in image coordinates while the Ortho layout `rgb` is shown, else None."""
        g = self._ortho_geo
        if self.view_var.get() != "ortho" or not g or rgb is None or tuple(rgb.shape[:2]) != tuple(g["shape"]):
            return None
        top = g["z_rows"] + g["g"] - 0.5
        return -0.5, g["w"] - 0.5, top, top + g["h"]

    def _redraw_bar(self) -> None:
        if self._im is not None:
            self._draw_scale_bar(self._im.get_array(), getattr(self, "_last_um", None))

    # ---- time stamp ----
    @staticmethod
    def _stamp_text(info, t: int, mode: str) -> str:
        """Stamp of time point `t` from a time_points() result; nominal (not measured) times say so."""
        elapsed, clock, _source = info
        if mode == "off" or elapsed is None or t not in elapsed:
            return ""
        if mode == "date + time" and clock:
            return clock[t].strftime("%Y-%m-%d %H:%M")
        text = format_elapsed(elapsed[t], max(elapsed.values()))
        return text if clock else text + " (nominal)"

    def _draw_stamp(self) -> None:
        """Time stamp of the shown time point, top left (below the MARKED badge; Ortho view: inside the XY panel). Time points
        are read once per field in the background."""
        if self._stamp_artist is not None:
            try:
                self._stamp_artist.remove()
            except Exception:
                pass
            self._stamp_artist = None
        self._stamp_note = ""
        info, mode = self._view_info, self.stamp_var.get()
        if self._blank or info is None or mode == "off" or info[0] not in self.index or len(self.index[info[0]]) < 2:
            return
        key, t = info
        data = self._times_info.get(key)
        if data is None:                  # read the field's time points once, in the background
            self._times_info[key] = "loading"
            path, index = self._loaded_path, self.index

            def work():
                try:
                    res = time_points(path, index, key)
                except Exception as e:
                    res = (None, None, f"times could not be read: {e}")
                self._results.put(("times", path, key, res))
            threading.Thread(target=work, daemon=True).start()
            return
        if data == "loading":
            return
        text = self._stamp_text(data, t, mode)
        self._stamp_note = f"    |    time: {data[2]}"
        if text:
            y = 0.92 if self.ax.get_title(loc="left") else 0.985   # below the MARKED badge
            pos, trans = (0.012, y), self.ax.transAxes
            xy = self._ortho_xy_rect(self._im.get_array() if self._im is not None else None)
            if xy:   # Ortho view: top-left of the XY panel, not over the XZ section
                pos = (xy[0] + 0.012 * (xy[1] - xy[0]), xy[2] + 0.015 * (xy[3] - xy[2]))
                trans = self.ax.transData
            self._stamp_artist = self.ax.text(
                pos[0], pos[1], text, transform=trans, ha="left", va="top", color="white", fontsize=13,
                fontweight="bold", clip_on=True, bbox=dict(boxstyle="round,pad=0.3", facecolor=T["image_bg"], alpha=0.6,
                                                           edgecolor="none"))

    def _show(self, rgb: np.ndarray, label: str, tile_labels=(), um_per_px=None, crop_geom=None,
              made_of=None, ortho_lay=None, scan_lay=None, ov_lay=None, partial: bool = False) -> None:
        """Tk thread: put a finished image on screen with its scale bar, tile labels, boxes, badges, stamp, Ortho lines and
        status text. `crop_geom` / `made_of` describe the single image (crop picker, montage frames). `ortho_lay`, `scan_lay`
        (well, {field: box}) and `ov_lay` (cols, tile h, tile w, keys) are the click layouts OF THIS image and are installed
        here, so mouse points are never mapped through a layout whose image is not on screen. `partial`: a single image
        whose other channels are still being read (`_post_partial`)."""
        self._partial = partial
        if getattr(self, "_loading_msg", None) is not None:
            self._show_loading(None)
        self._scan_layout, self._ov_layout = scan_lay, ov_lay   # None for any other picture: no old layout stays behind
        if ortho_lay is not None:   # the Ortho layout of THIS image: clicks, lines, bar and stamp map through it from now on
            if self._ortho_pending or self._ortho_drag:   # the mouse moved on while this was computed: keep its lines
                pos = self._ortho_xy.get(ortho_lay["key"])
                if pos:
                    ortho_lay["x"], ortho_lay["y"] = pos
                if not ortho_lay["mip"]:
                    ortho_lay["z"] = min(self.z_var.get(), ortho_lay["n_z"] - 1)
            self._ortho_geo = ortho_lay
        self._crop_geom = crop_geom   # None outside the single view: the crop picker is off there
        self._shown = made_of         # None unless a single image is up
        self._crop_size_widgets()
        if self._walk_keys:
            self._start_page_walk()
        self._clear_crop_preview()
        item = (self._screen_item, len(scan_lay) > 2) if scan_lay is not None else None   # merged / channel panels
        if self._im is None or self._im.get_array().shape != rgb.shape:
            # 2026-12-03 (user: "when i zoom in, video should still play and not zoom out"): the stitched picture of one
            # grid can differ by some px from one time point to the next, which reset the zoom. Same grid: keep it.
            zoom = ((self.ax.get_xlim(), self.ax.get_ylim())
                    if self._im is not None and item is not None and item == self._zoom_item and self._is_zoomed()
                    else None)
            self.ax.clear()
            self.ax.set_axis_off()
            self._im = self.ax.imshow(rgb, interpolation="nearest")
            if zoom is not None:
                self.ax.set_xlim(zoom[0])
                self.ax.set_ylim(zoom[1])
            self._tile_texts = []
            self._bar_artists = []
            self._crop_artists = []
            self._frame_artists = []
            self._stamp_artist = None
        else:
            self._im.set_data(rgb)
        self._blank = False
        self._im.set_visible(True)
        self._draw_scale_bar(rgb, um_per_px)
        self._last_um = um_per_px
        for txt in self._tile_texts:
            txt.remove()
        self._zoom_item = item
        if scan_lay is not None and not self.tilenum_var.get():   # stitched view: numbers off, marks stay visible
            tile_labels = [lab for lab in tile_labels if len(lab) == 3 or lab[2].startswith("*")]   # 3 = panel names
        # tile labels are (x, y, text[, "center"]); default anchor is the bottom-left of a tile
        fs = 9.0
        if self.overview_var.get() and self._ov_layout and tile_labels:
            # all-images sheet: shrink the label font so the longest label line fits inside one tile
            cw, ch = self.canvas.get_tk_widget().winfo_width(), self.canvas.get_tk_widget().winfo_height()
            scale = min(cw / rgb.shape[1], ch / rgb.shape[0]) if cw > 1 and ch > 1 else 1.0
            tile_px = self._ov_layout[2] * scale
            longest = max(len(ln) for lab in tile_labels for ln in lab[2].split("\n"))
            fs = max(3.5, min(9.0, (tile_px * 0.9) / (longest * 0.62) * 72.0 / self.fig.dpi))
        self._tile_texts = [self.ax.text(lab[0], lab[1], lab[2],
                                         color=T["mark"] if lab[2].startswith("*") else T["fg"], fontsize=fs,
                                         va="center" if len(lab) > 3 else "bottom",
                                         ha="center" if len(lab) > 3 else "left",
                                         bbox=dict(boxstyle="round,pad=0.25,rounding_size=0.3",
                                                   facecolor=T["image_bg"], alpha=0.65, edgecolor="none"))
                            for lab in tile_labels]
        if self._sel_box is not None:
            try:
                self._sel_box.remove()
            except Exception:
                pass
            self._sel_box = None
        if self.overview_var.get() and self._ov_layout and self._current_key() in self._ov_layout[3]:
            # outline the list-selected field: that is what `m` marks when the mouse is not over a tile
            from matplotlib.patches import Rectangle
            cols, th, tw, order = self._ov_layout
            r, c = divmod(order.index(self._current_key()), cols)
            self._sel_box = self.ax.add_patch(Rectangle((c * (tw + GRID_GAP) - 0.5, r * (th + GRID_GAP) - 0.5), tw, th,
                                                        fill=False, edgecolor=T["accent"], linewidth=2))
        key = self._current_key()
        t = self._times(key)[self.t_var.get()] if key else None
        marked = (key is not None and not self.overview_var.get()
                  and (key[0], key[1], t, self._mark_z()) in self.marks)
        # no title text over the image (the label is in the status bar); only a badge when marked
        self.ax.set_title("★ MARKED" if marked else "", color=T["mark"],
                          fontsize=10, loc="left", y=0.985, pad=-14, x=0.012, va="top",
                          bbox=dict(boxstyle="round,pad=0.4,rounding_size=0.4", facecolor=T["image_bg"],
                                    alpha=0.7, edgecolor=T["mark"], linewidth=1) if marked else None)
        self._draw_crops()
        self._draw_frames()
        self._draw_stamp()
        self._draw_ortho_lines()   # no-op outside the Ortho view (removes old lines)
        if self._ortho_inflight:   # a crosshair drag render came back: start the next one if the mouse moved on
            self._ortho_inflight = 0.0
            if self._ortho_pending:
                self._ortho_pending = False
                self._ortho_inflight = time.time()
                self.root.after(1, self._render)
        self.canvas.draw_idle()
        if not self.overview_var.get() and self._screen_view is not None and self._screen_view[0] == self._loaded_path:
            self._add_seen([(scan_lay[0], f) for f in scan_lay[1]] if scan_lay is not None else [self._screen_view[1]])
        if not partial:
            self._update_hist(made_of, ortho_lay)
        self._update_map()
        self._update_plate()
        note = ""
        if not partial:   # the note about a kept contrast lock belongs to the first complete picture
            note, self._lock_note = getattr(self, "_lock_note", ""), ""
        cs = self._clean_now
        clean_txt = ""
        if cs is not None:
            steps = [f"top-hat {cs.bg_um:g} µm"] + ([f"Gaussian {cs.sigma_px:g} px"] if cs.sigma_px > 0 else []) \
                + ([f"unsharp {cs.sharpen:g}"] if cs.sharpen > 0 else []) + ([f"MIP of {cs.focus_planes} in-focus planes"] if cs.focus_planes > 0 and self.mip_var.get() else [])
            bf_txt = "+".join(f"C{c}" for c in sorted(getattr(cs, "skip_ch", None) or ())
                              if c in self.ch_vars and self.ch_vars[c].get())
            clean_txt = f"    |    CLEAN display ({', '.join(steps)})" + (f", brightfield {bf_txt} not cleaned" if bf_txt else "")
        tt = tone_text(self.ch_tone, [c for c in self.channels if c in self.ch_vars and self.ch_vars[c].get()])
        clean_txt += f"    |    {tt.upper()[:4]}{tt[4:]} (non-linear)" if tt else ""
        st = "" if self.overview_var.get() else smooth_text(   # the all-images sheet is never smoothed
            self._smooth_now, [c for c in self.channels if c in self.ch_vars and self.ch_vars[c].get()])
        clean_txt += f"    |    {st.upper()[:8]}{st[8:]}, display only" if st else ""
        last, self._preload_last = self._preload_last, ""
        self.status_var.set(f"{label}{note}{'    |    contrast LOCKED' if self.lock_var.get() else ''}{clean_txt}"
                            f"    |    cache {self.cache.used_mb:.0f}/{self.cache.max_bytes // 2 ** 20} MB"
                            f"{' (lite)' if LITE else ''}    |    "
                            f"{len(self.marks)} mark(s)" + (f"    |    playing {self.play_axis.upper()}"
                                                            if self.play_axis else "")
                            + (f", {self._play_have[0]} of {self._play_have[1]} T in memory"
                               + (f" or temp file ({self.cache.temp.bytes / 1024 ** 3:.2f} GB on this computer, deleted on "
                                  f"closing)" if self.cache.temp is not None else "")
                               if self.play_axis == "t" and self._play_have else "") + self._stamp_note)
        if self._load_warnings:
            self.status_var.set("⚠ " + "; ".join(self._load_warnings) + "    |    " + self.status_var.get())
        if self._preload is not None:   # first in the line, so it is not cut off at the right edge
            self.status_var.set(self._preload["note"] + "    |    " + self.status_var.get())
        elif last:
            self.status_var.set(last + "    |    " + self.status_var.get())
        if self.play_axis:  # advance only once this frame is on screen, so playback never outruns loading
            try:
                fps = max(0.1, float(self.fps_var.get()))
            except (tk.TclError, ValueError):
                fps = 5.0
            if self._play_id:   # a redraw during playback (e.g. contrast change) must not start a second timer
                self.root.after_cancel(self._play_id)
            # 1/fps from picture to picture: the time this frame took to load counts (before: 1/fps was added on top of it), but at
            # most half of 1/fps, so a picture that arrived late is not flashed by the next one
            wait = 1000 / fps - min(500 / fps, 1000 * (time.perf_counter() - self._tick_t))
            self._play_id = self.root.after(max(15, int(wait)), self._play_tick)

    # ---- 'Keep for fast reopening' (2026-11-29, internal test; ported from the sibling browser) ----
    def _keep_refs(self, key, t, cd, chans, focus_n: int) -> dict:
        """{channel: plane refs} whose MIP has to be COMPUTED from the planes for this image: all shown channels with
        clean + in-focus MIP, else those without a ready-made CQ1 Projection plane."""
        zl = {c: [r for _z, r in cd[c]] for c in chans if cd.get(c)}
        if focus_n and zl and min(len(v) for v in zl.values()) >= 2:
            return zl
        return {c: v for c, v in zl.items() if not self._proj_entry(key, t, c)}

    def _is_kept(self, key, t, cd, chans, focus_n: int) -> bool:
        """Is everything `_keep_refs` names for this image kept on this computer?"""
        zl = self._keep_refs(key, t, cd, chans, focus_n)
        if not zl:
            return False
        if focus_n and min(len(v) for v in zl.values()) >= 2:
            win = keep_mips.window_load(zl, focus_n)
            return win is not None and all(os.path.isfile(keep_mips.mip_path(v[win[0]:win[1] + 1])) for v in zl.values())
        return all(os.path.isfile(keep_mips.mip_path(v)) for v in zl.values())

    def _keep_mips(self) -> str:
        """Button 'Keep for fast reopening': save the MIPs of what is on screen (the shown channels; in the Tile scan view
        every tile) on this computer, for this time point or for all of them, so that another session need not read all
        planes. Pressed while running: cancel. Everything kept already: offer to remove those copies."""
        if self._keep is not None:
            self._keep_end("Keep: cancelled (what was written stays; press again to finish, or to remove it once complete).")
            return "break"
        key = self._current_key()
        view = self.view_var.get()
        if key is None or key not in self.index or view not in ("single", "channels", "scan"):
            self.status_var.set("Keep for fast reopening: open an image first (Single image, Channels or Tile scan view).")
            return "break"
        if not self.mip_var.get():
            self.status_var.set("Keep for fast reopening saves MIP pictures: switch 'MIP over Z' on first.")
            return "break"
        keys = [key]
        if view == "scan":
            gk = self.scan_info.field_grid.get(key) if self.scan_info is not None else None
            if gk is not None:
                keys = [(key[0], tl.f) for tl in self.scan_info.grids[gk].tiles]
        times = self._times(key)
        t = times[min(self.t_var.get(), len(times) - 1)]
        grid = self.grid_var.get()
        ticked = {c for c in self.channels if self.ch_vars[c].get()}
        clean_s = self._clean_settings()
        n_focus = clean_s.focus_planes if (clean_s is not None and view != "scan") else 0   # stitched: all planes
        spec = self._loaded_path

        def chans_of(cd):
            return [c for c in self.channels if c in cd and (grid or c in ticked)]

        def state(ts):
            """(MIPs to keep, images that are kept already, images with something to keep); reads no plane."""
            n_pic = n_kept = n_img = 0
            for tt in ts:
                for k in keys:
                    cd = self.index.get(k, {}).get(tt)
                    if not cd:
                        continue
                    need = self._keep_refs(k, tt, cd, chans_of(cd), n_focus)
                    if need:
                        n_img += 1
                        n_pic += len(need)
                        n_kept += self._is_kept(k, tt, cd, chans_of(cd), n_focus)
            return n_pic, n_kept, n_img

        nothing = ("Keep for fast reopening: nothing to keep here. This run has ready-made MIPs (Projection\\), which are "
                   "one small file each" if any(self._proj_entry(key, t, c) for c in ticked or self.channels)
                   else "Keep for fast reopening: no channel to keep here") + "."
        with self.cache._lock:
            cached = list(self.cache._d.items())[::-1]   # newest first
        sample = next((a for k, a in cached if isinstance(k, tuple) and k[0] == "mip"),
                      cached[0][1] if cached else None)
        each = 5e6
        if sample is not None:   # how well THIS data packs, from the newest MIP in memory (else the newest plane)
            each = len(zlib.compress(np.ascontiguousarray(sample).tobytes(), 1))
        ts = [t]
        if len(times) > 1:
            all_pic, one_pic = state(times)[0], state([t])[0]
            if not all_pic:
                self.status_var.set(nothing)
                return "break"
            answer = messagebox.askyesnocancel(
                "Keep for fast reopening",
                f"Save MIP copies on this computer, so that this opens quickly another time.\n\n"
                f"Yes = all {len(times)} time points (about {all_pic * each / 1e6:.0f} MB)\n"
                f"No = only the time point on screen (about {one_pic * each / 1e6:.0f} MB)")
            if answer is None:
                return "break"
            if answer:
                ts = list(times)
        n_pic, n_kept, n_img = state(ts)
        if not n_pic:
            self.status_var.set(nothing)
            return "break"
        what = "in-focus MIP (clean)" if n_focus else "MIP"
        if n_kept == n_img:
            if messagebox.askyesno("Keep for fast reopening",
                                   f"The {what} of this is kept already ({n_img} image(s)).\n\nRemove these copies?"):
                n_gone = self._remove_kept(keys, ts, chans_of, n_focus)
                total = keep_mips.total()
                self.status_var.set(f"Removed {n_gone} kept file(s). Kept now: {total[0]} MIPs, {total[1] / 1e6:.0f} MB.")
            return "break"
        try:
            os.makedirs(keep_mips.KEEP_DIR, exist_ok=True)
            ok, why = play_temp.room(int(n_pic * each), keep_mips.KEEP_DIR)
        except OSError as e:
            ok, why = False, str(e)
        if not ok:
            self.status_var.set(f"Keep for fast reopening: not possible, {why}.")
            return "break"
        self._keep_id += 1
        job = dict(id=self._keep_id, stop=threading.Event())
        self._keep = job
        self.keep_btn.configure(text="■ Cancel keeping")
        self.status_var.set(f"Keep: saving the {what} of {n_img} image(s) ...")
        jobs = [(k, tt) for tt in ts for k in keys]
        threading.Thread(target=self._keep_work, args=(job, spec, jobs, chans_of, n_focus, what), daemon=True).start()
        return "break"

    def _keep_work(self, job, spec, jobs, chans_of, n_focus: int, what: str) -> None:
        """Worker of 'Keep': compute (or take from memory) each MIP and write it, two images side by side (each MIP reads
        its planes in parallel itself)."""
        stop, pid = job["stop"], job["id"]

        def one(k, tt):
            cd = self.index.get(k, {}).get(tt) if spec == self._loaded_path else None
            if stop.is_set() or not cd:
                return 0, 0
            chans = chans_of(cd)
            zl = self._keep_refs(k, tt, cd, chans, n_focus)
            if not zl:
                return 0, 0
            f = self._focus_planes(k, tt, chans, cd, n_focus) if n_focus else None
            count = size = 0
            for c, refs in zl.items():
                if stop.is_set():
                    return count, size
                if f:
                    z0, z1 = f[1][0] - 1, f[1][1] - 1
                    refs, arr = refs[z0:z1 + 1], f[0][c]
                else:
                    arr = self.cache.get_mip(refs)
                size += keep_mips.keep(refs, arr)
                count += 1
            if f:   # last: the window record says that its MIPs are complete
                keep_mips.keep_window(zl, n_focus, (f[1][0] - 1, f[1][1] - 1))
            return count, size
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            futures = [pool.submit(one, k, tt) for k, tt in jobs]
            count = size = 0
            for i, fut in enumerate(futures):
                while not fut.done():
                    if stop.wait(0.05):
                        for h in futures:
                            h.cancel()
                        return
                got = fut.result()
                count, size = count + got[0], size + got[1]
                self._results.put(("keep", pid, "progress", (i + 1, len(jobs))))
            total = keep_mips.total()
            self._results.put(("keep", pid, "end",
                               f"Kept for fast reopening: {count} {what} picture(s), {size / 1e6:.0f} MB new. All kept copies: "
                               f"{total[0]} MIPs, {total[1] / 1e6:.0f} MB in {keep_mips.KEEP_DIR}. Press the button again "
                               f"to remove these."))
        except Exception as e:
            stop.set()
            self._results.put(("keep", pid, "end", f"Keep stopped: {e}"))
        finally:
            pool.shutdown(wait=False)

    def _remove_kept(self, keys, ts, chans_of, n_focus: int) -> int:
        """Delete the kept copies of exactly these images. -> files removed."""
        n_gone = 0
        for tt in ts:
            for k in keys:
                cd = self.index.get(k, {}).get(tt)
                if not cd:
                    continue
                zl = self._keep_refs(k, tt, cd, chans_of(cd), n_focus)
                paths = []
                if n_focus and zl and min(len(v) for v in zl.values()) >= 2:
                    win = keep_mips.window_load(zl, n_focus)
                    if win is not None:
                        paths = [keep_mips.mip_path(v[win[0]:win[1] + 1]) for v in zl.values()]
                        paths.append(keep_mips.window_path(zl, n_focus))
                else:
                    paths = [keep_mips.mip_path(v) for v in zl.values()]
                for p in paths:
                    if os.path.isfile(p):
                        os.remove(p)
                        n_gone += 1
        return n_gone

    def _keep_message(self, pid: int, kind: str, data) -> None:
        if self._keep is None or self._keep["id"] != pid:
            return
        if kind == "progress":
            done, n = data
            self.keep_btn.configure(text=f"■ Cancel {done}/{n}")
            self.status_var.set(f"Keep: {done} of {n} image(s) saved (the button cancels)")
        else:
            self._keep_end(data)

    def _keep_end(self, text: str) -> None:
        if self._keep is not None:
            self._keep["stop"].set()
            self._keep = None
        self.keep_btn.configure(text="Keep for fast reopening")
        self.status_var.set(text)

    # ---- 'Load all, then play' (2026-11-29, internal test) ----
    def _preload_sig(self) -> Optional[tuple]:
        """What a 'Load all' was started for. Another folder, field, channel ticks, view, MIP / Z or clean + MIP = stop it."""
        try:
            mip = bool(self.mip_var.get())
            return (self._loaded_path, self._current_key(), tuple(c for c in self.channels if self.ch_vars[c].get()),
                    self.view_var.get(), self.grid_var.get(), mip, None if mip else int(self.z_var.get()),
                    bool(mip and self.clean_var.get()))
        except (tk.TclError, KeyError, ValueError):
            return None

    def _load_all_play(self) -> str:
        """Button 'Load all + ▶ T': read every time point of the image on screen (what Play T will show) into memory, with a
        count, then start Play T, so that the first loop is already even. Pressed again while loading: cancel."""
        if self._compare_shown:
            return self._not_in_compare("Load all")
        if self._preload is not None:
            self._preload_end("Load all: cancelled (what was read stays in memory).")
            return "break"
        key = self._current_key()
        if key is None or key not in self.index:
            self.status_var.set("Load all: open a time course first.")
            return "break"
        if self.view_var.get() == "all":
            self._set_view("single", render=False)
        if self.view_var.get() not in ("single", "channels", "scan"):
            self.status_var.set("Load all + play works in the Single image, Channels and Tile scan views (not in Ortho).")
            return "break"
        scan = None
        if self.view_var.get() == "scan":   # 2026-12-03 (user: "Load all T in stitch mode does not work")
            gk = self._grid_of(key)
            scan = self.scan_info.grids[gk] if gk is not None else None
        times = self._times(key)
        if len(times) < 2:
            self.status_var.set("Load all: this image has only one time point.")
            return "break"
        if self.play_axis:
            self._toggle_play(self.play_axis, render=False)
        self._preload_id += 1
        job = dict(id=self._preload_id, stop=threading.Event(), key=key, sig=None, scan=scan,
                   note=f"Load all: starting ({len(times)} time points)")
        self._preload, self._preload_last = job, ""   # from here on a redraw starts no read-ahead of its own
        self._ra_token = None
        self.cache.cancel_prefetch()
        self._render()   # the picture for the current settings (this also brings T / Z into range)
        job["sig"] = self._preload_sig()
        i = self.t_var.get()
        grid, mip, zi = self.grid_var.get(), bool(self.mip_var.get()), int(self.z_var.get())
        clean_s = self._clean_settings()
        focus_n = clean_s.focus_planes if (mip and clean_s is not None) else 0
        if scan is not None:
            focus_n = 0   # the stitched view takes the MIP of all planes, also with clean
        plan = []   # (T, channels, planes of that T), from the T on screen on, in play order
        for tt in times[i:] + times[:i]:
            if scan is not None:   # (T, channels, items of every tile)
                chans = [c for c in self.channels if (grid or self.ch_vars[c].get()) and c in self.index[key][tt]]
                plan.append((tt, chans, self._scan_items(scan, tt, chans, mip, zi)))
                continue
            cd = self.index[key][tt]
            plan.append((tt, [c for c in self.channels if c in cd and (grid or self.ch_vars[c].get())], cd))
        self.load_all_btn.configure(text="■ Cancel loading")
        threading.Thread(target=self._preload_work, args=(job, plan, mip, zi, focus_n), daemon=True).start()
        return "break"

    def _play_items(self, key, t, chans, cd, mip: bool, zi: int, win) -> list:
        """What one Play T picture needs in memory: [("plane", ref) or ("mip", refs)], by the same rules as `_render`
        (`win` = the in-focus window of clean + MIP, 0-based, else None)."""
        zl = {c: [r for _z, r in cd[c]] for c in chans if cd.get(c)}
        if mip and win is not None and zl and min(len(v) for v in zl.values()) >= 2:
            nz = min(len(v) for v in zl.values())
            z0 = max(0, min(int(win[0]), nz - 1))
            z1 = max(z0, min(int(win[1]), nz - 1))
            return [("mip", v[z0:z1 + 1]) for v in zl.values()]
        out = []
        for c, v in zl.items():
            if mip:
                pe = self._proj_entry(key, t, c)
                out.append(("plane", pe) if pe else ("mip", v))
            elif zi < len(v):
                out.append(("plane", v[zi]))
        return out

    def _scan_items(self, grid, t: int, chans: List[int], mip: bool, zi: int) -> list:
        """What one stitched Play T picture needs: the planes of every tile, by the same rules as `_scan_rgb`."""
        out = []
        for tl in grid.tiles:
            k = (grid.well, tl.f)
            out += self._play_items(k, t, chans, self.index.get(k, {}).get(t, {}), mip, zi, None)
        return out

    def _preload_room(self, need: int) -> bool:
        """Can the whole loop (`need` bytes) stay in memory? It must fit into 3/4 of the cache. The cache limit is raised for
        this if the computer has the RAM (at most 16 GB and 40 % of what is free; not in the lite profile and not if
        CQ1_CACHE_MB sets the size); the next folder opened gets the usual size again."""
        usual = CACHE_MB * 1024 * 1024
        wanted = need * 4 // 3 + 1024 * 1024
        if wanted <= usual:
            self.cache.max_bytes = usual
            return True
        mem = system_memory_mb()
        if LITE or os.environ.get("CQ1_CACHE_MB", "").isdigit() or mem is None:
            return False
        if wanted > min(16 * 1024 ** 3, int(0.4 * (mem[1] + self.cache.used_mb) * 1024 * 1024)):
            return False
        self.cache.max_bytes = wanted
        return True

    def _preload_work(self, job, plan, mip: bool, zi: int, focus_n: int) -> None:
        """Worker of 'Load all': list what every time point needs, read it (planes of several T side by side; a MIP reads
        its planes in parallel itself) into memory, or, if the loop does not fit there, into the temporary file
        (play_temp.py), check that all of it is there, report to the Tk thread."""
        key, stop, pid = job["key"], job["stop"], job["id"]

        def post(kind, data):
            self._results.put(("preload", pid, kind, data))

        def mkey(item):
            return item[1] if item[0] == "plane" else self.cache.mip_key(item[1])

        def read(item):
            return self.cache.get(item[1]) if item[0] == "plane" else self.cache.get_mip(item[1])
        try:
            wins: Dict = {}
            items: List[list] = []
            scan = job.get("scan")
            if scan is not None:
                items = [lst for _t, _c, lst in plan]
            for tt, chans, cd in (plan if scan is None else []):
                if stop.is_set():
                    return
                pkey = (key, tuple(sorted(chans)), focus_n)
                if focus_n and pkey not in wins:   # clean + MIP: Play T keeps the in-focus window of its first frame
                    f = self._focus_planes(key, tt, chans, cd, focus_n)
                    if f:
                        wins[pkey] = (f[1][0] - 1, f[1][1] - 1)
                items.append(self._play_items(key, tt, chans, cd, mip, zi, wins.get(pkey)))
            flat = [it for lst in items for it in lst]
            if not flat:
                post("end", "Load all: nothing to read for these channels / this Z plane.")
                return
            size = read(flat[0]).nbytes   # bytes of one full-resolution plane (all planes of a field are alike)
            need, n = size * len(flat), len(items)
            if stop.is_set():
                return
            store = None   # None = everything stays in memory
            if not self._preload_room(need):
                old = self.cache.temp
                new = sum(size for it in flat if old is None or not old.has(mkey(it)))
                ok, why = play_temp.room(new)
                if not ok:
                    post("end", f"Load all: {n} time points need {need / 1024 ** 3:.1f} GB; that does not fit in memory, and "
                                f"{why}. Nothing more was read. Tick fewer channels, or use Play T or Save video.")
                    return
                if stop.is_set():
                    return
                if self.cache.temp is None:
                    self.cache.temp = play_temp.TempStore()
                store = self.cache.temp
            there = self.cache.has if store is None else store.has

            def fetch(group):
                if store is not None:
                    group = [it for it in group if not store.has(mkey(it))]   # an earlier 'Load all' wrote it already
                planes = [x for k, x in group if k == "plane"]
                got = self.cache.get_now(planes) if planes else []
                if store is not None:
                    for x, a in zip(planes, got):
                        store.save(x, a)
                for it in group:
                    if it[0] == "mip":
                        if stop.is_set():
                            return
                        a = read(it)
                        if store is not None:
                            store.save(mkey(it), a)
            t0 = time.perf_counter()
            step = 1 if any(k == "mip" for k, _x in flat) else max(1, IO_THREADS // max(1, len(items[0])))
            for i in range(0, n, step):
                if stop.is_set():
                    return
                fetch([it for lst in items[i:i + step] for it in lst])
                if scan is not None and i == 0 and not stop.is_set():   # stitched: Play uses the positions of the first T
                    self._scan_geo_at(scan, plan[0][0], plan[0][1], mip, zi, tile_scan.choose_step(scan))
                post("progress", (min(i + step, n), n, time.perf_counter() - t0, store is not None))
            for it in [it for it in flat if not there(mkey(it))]:   # pushed out of memory by something else meanwhile
                if stop.is_set():
                    return
                fetch([it])
            if stop.is_set():
                return
            gone = sum(not there(mkey(it)) for it in flat)
            if gone:
                post("end", f"Load all: {gone} of {len(flat)} pictures could not be kept; Play T was not started.")
                return
            post("done", wins)
        except Exception as e:
            post("end", f"Load all stopped: {e}")

    def _preload_message(self, pid: int, kind: str, data) -> None:
        """Tk thread: progress / end of 'Load all'. Messages of a cancelled or replaced run are dropped."""
        job = self._preload
        if job is None or job["id"] != pid:
            return
        if kind == "progress":
            done, n, secs, to_temp = data
            left = int(round(secs / max(1, done) * (n - done)))
            where = "in a temporary file (too much for memory)" if to_temp else "in memory"
            job["note"] = (f"Load all: {done} of {n} time points {where}, about {left // 60} min {left % 60:02d} s left "
                           f"(the button cancels)")
            self.load_all_btn.configure(text=f"■ Cancel {done}/{n}")
            self.status_var.set(job["note"])
        elif kind == "done":
            if self._preload_sig() != job["sig"]:
                self._preload_end("Load all: stopped, the field / channels / Z / view changed. Press it again.")
                return
            self._preload_end("")
            if self.play_axis != "t":   # _toggle_play toggles: never switch a running Play T off here
                self._toggle_play("t", win=data)
        else:
            self._preload_end(data)

    def _preload_end(self, text: str) -> None:
        if self._preload is not None:
            self._preload["stop"].set()
            self._preload = None
        self.load_all_btn.configure(text="Load all + ▶ T")
        self._preload_last = text
        if text:
            self.status_var.set(text)

    # ---- playback ----
    def _toggle_play(self, axis: str, render: bool = True, win: Optional[dict] = None) -> str:
        """Start / stop playing along `axis`. render=False: no redraw. `win`: in-focus windows already chosen ('Load all')."""
        if self._compare_shown:
            return self._not_in_compare("Play")
        if self._preload is not None:
            self._preload_end("Load all: stopped, Play was pressed.")
        if self._play_id:
            self.root.after_cancel(self._play_id)
            self._play_id = None
        self.play_axis = None if self.play_axis == axis else axis
        self._play_win = dict(win or {})   # each start of Play T chooses its in-focus window again (at its first frame)
        self._play_place = None            # and takes the tile positions of the time point it starts at (stitched view)
        self._play_have = None
        self._tick_t = time.perf_counter()
        if self.play_axis and self.overview_var.get():
            self._set_view("single", render=False)  # playback steps one image, not the all-images sheet
        if self.play_axis == "z" and self.mip_var.get():
            self.mip_var.set(False)  # stepping through Z needs single planes, not the MIP
        self.play_z_btn.configure(text="■ Stop Z (z)" if self.play_axis == "z" else "▶ Play Z (z)")
        self.play_t_btn.configure(text="■ Stop T (t)" if self.play_axis == "t" else "▶ Play T (t)")
        if render:
            self._render()
        return "break"

    def _play_tick(self) -> None:
        self._play_id = None
        if not self.play_axis:
            return
        var, scale = (self.z_var, self.z_scale) if self.play_axis == "z" else (self.t_var, self.t_scale)
        nxt = var.get() + 1
        if nxt > int(float(scale.cget("to"))):
            if not self.loop_var.get():
                self._toggle_play(self.play_axis)  # reached the end: stop
                return
            nxt = 0
        var.set(nxt)
        self._tick_t = time.perf_counter()
        self._render()

    def _poll(self) -> None:
        """Hand the answers of the worker threads to the window. It must always come back (2026-12-07, found in the sibling-browser
        review): one error in one message used to end the loop, and nothing was updated on screen until a restart."""
        try:
            while True:
                msg = self._results.get_nowait()
                try:
                    self._on_message(msg)
                except Exception as e:
                    self._internal_error(e)
        except queue.Empty:
            pass
        finally:
            try:
                if (self._preload is not None and self._preload["sig"] is not None
                        and self._preload_sig() != self._preload["sig"]):
                    self._preload_end("Load all: stopped, the field / channels / Z / view changed. Press it again.")
            except Exception as e:
                self._internal_error(e)
            finally:
                self.root.after(10 if self.play_axis else 50, self._poll)   # while playing: a finished frame is not left waiting

    def _internal_error(self, e: Exception) -> None:
        traceback.print_exc()
        try:
            self._show_loading(None)
            self.status_var.set(f"ERROR (internal, the browser keeps running): {type(e).__name__}: {e}")
        except Exception:
            traceback.print_exc()

    def _on_message(self, msg) -> None:
        """One answer of a worker thread (see `_poll`)."""
        if msg[0] == "load":   # from a thread of a folder load: counts only while that load is the current one
            if msg[1] != self._load_no:
                return
            msg = msg[2]
        if msg[0] == "index":
            self._on_index(msg[1])
        elif msg[0] == "roi":
            self._on_roi(msg[1])
        elif msg[0] == "desc":
            if msg[1] == self._loaded_path:   # drop a late answer for a folder that is no longer open
                self._desc = msg[2]
                self._fill_desc()
                self._update_plate()   # well notes: may arrive after the first picture
        elif msg[0] == "times":
            if msg[1] == self._loaded_path:
                self._times_info[msg[2]] = msg[3]
                if self._view_info and self._view_info[0] == msg[2] and self._im is not None:
                    self._draw_stamp()
                    self.canvas.draw_idle()
                    if self._stamp_note and self._stamp_note not in self.status_var.get():
                        self.status_var.set(self.status_var.get() + self._stamp_note)
        elif msg[0] == "voxel":
            self.voxel = msg[1]
            self._crop_size_widgets()
        elif msg[0] == "source_hint":
            self._on_source_hint(msg[1])
        elif msg[0] == "scan_info":
            self._on_scan_info(msg[1])
        elif msg[0] == "warn":
            self._load_warnings.append(msg[1])
            self.status_var.set(f"⚠ {msg[1]}    |    {self.status_var.get()}")
        elif msg[0] == "map":
            self._on_map(msg[1], msg[2])
        elif msg[0] == "compare":
            if self._compare_shown:
                self.compare.on_result(*msg[1:])
        elif msg[0] == "compare_run":
            self.compare.on_run(*msg[1:])
        elif msg[0] == "auto_all":
            self._on_auto_all(*msg[1:])
        elif msg[0] == "auto_all_progress":
            if msg[1] == self._auto_all_gen:
                self.status_var.set(msg[2])
        elif msg[0] == "preload":
            self._preload_message(*msg[1:])
        elif msg[0] == "keep":
            self._keep_message(*msg[1:])
        elif msg[0] == "export":
            self.status_var.set(msg[1])
        elif msg[0] == "export_done":
            self._exporting = False
            self.export_btn.configure(text="Save PNG... (e)", command=self._export_dialog)
            self.video_btn.configure(text="Save video... (f)", command=self._video_dialog)
        elif msg[0] == "status" and msg[1] == self._gen:
            self.status_var.set(msg[2])
        elif msg[0] == "image" and msg[1] == self._gen:
            self._screen_view = self._asked[1] if self._asked[0] == msg[1] else None
            self._show(*msg[2:])
        elif msg[0] == "error":
            if getattr(self, "_loading_msg", None) is not None:
                self._show_loading(None)
            if self.play_axis:
                self._toggle_play(self.play_axis)  # stop playback, it would stall here anyway
            self.status_var.set("ERROR: " + msg[1])

    # ---- marks ----
    def _mark_z(self) -> int:
        """Z part of a mark key: 0 = the MIP, else the 1-based Z plane on screen."""
        return 0 if self.mip_var.get() else self.z_var.get() + 1

    def _toggle_mark(self) -> str:
        """Mark / unmark exactly what is on screen: field + T + (Z plane, or the MIP when MIP is on).
        In the all-images sheet: the tile under the mouse, else the list-selected field (outlined in the sheet)."""
        if self._compare_shown:
            return self._not_in_compare("Marking")
        if self.overview_var.get():
            return self._toggle_mark_sheet()
        key = self._current_key()
        if key is None:
            return "break"
        if self.play_axis:   # Play moves T / Z before the picture arrives: mark the one that IS on screen
            seen = self._screen_view
            if seen is None or seen[:2] != (self._loaded_path, key):
                self.status_var.set("Not marked: the picture of this image is not on screen yet.")
                return "break"
            t, z = seen[2], seen[3]
        else:
            if not self._picture_is_asked():
                return "break"
            t, z = self._times(key)[self.t_var.get()], self._mark_z()
        gk = self.scan_info.field_grid.get(key) if (self.scan_info and self.view_var.get() == "scan") else None
        if gk is not None:  # in the stitched view, marking applies to the whole tile scan
            mks = [(key[0], tl.f, t, z) for tl in self.scan_info.grids[gk].tiles if (key[0], tl.f) in self.index]
            if all(mk in self.marks for mk in mks):
                for mk in mks:
                    del self.marks[mk]
            else:
                for mk in mks:
                    self.marks[mk] = "scan"
        else:
            mk = (key[0], key[1], t, z)
            if mk in self.marks:
                del self.marks[mk]
            else:
                self.marks[mk] = "field"
        self._refresh_list()
        self._render()
        return "break"

    def _toggle_mark_sheet(self) -> str:
        """`m` in the all-images sheet: toggle the mark of the tile under the mouse pointer (or, with the pointer
        elsewhere, of the list-selected field, which is outlined) at the sheet's T and Z / MIP."""
        k = self._tile_at(*self._hover) if self._hover else None
        how = "tile under the mouse"
        if k is None:
            k, how = self._current_key(), "selected field (outlined); point at a tile to mark that one"
        if k is None:
            return "break"
        ref = self._current_key() or self.keys[0]
        times = self._times(ref)
        t = times[min(self.t_var.get(), len(times) - 1)]   # the T the sheet shows
        if t not in self.index[k]:
            self.status_var.set(f"{self._key_text(*k)} has no T{t:04d}.")
            return "break"
        mk = (k[0], k[1], t, self._mark_z())
        if mk in self.marks:
            del self.marks[mk]
            verb = "unmarked"
        else:
            self.marks[mk] = "field"
            verb = "marked"
        self._lock_note = (f"   |   {verb} {self._key_text(*k)} T{t} "
                           f"{'MIP' if mk[3] == 0 else 'Z' + str(mk[3])} ({how})")
        self._refresh_list()
        self._render()   # thumbnails are cached: the sheet redraws at once with the * on that tile
        return "break"

    def _clean_settings(self):
        """'clean' switch -> cq1map.pretty.CleanSettings (top-hat radius um, Gaussian sigma px), or None when off / unreadable."""
        if not self.clean_var.get():
            return None
        try:
            bg = max(0.0, float(self.clean_bg_var.get().replace(",", ".")))
            s = _pretty().CleanSettings(bg, 0.0, self.phigh_var.get())   # no Gaussian in 'clean': per channel (_smoothing)
            s.skip_ch = set(self._bf)   # brightfield is never cleaned (clean_planes)
            return s
        except Exception as e:
            self.status_var.set(f"clean display off: {e}")
            return None

    # ---- contrast: per-image percentiles (default) or locked per-channel min/max ----
    def _ranges(self) -> Dict[int, Tuple[float, float]]:
        """Fixed (min, max) per channel while 'lock' is on, else {} (= each image uses its low/high %)."""
        return dict(self.fixed_contrast) if self.lock_var.get() else {}

    def _tones(self) -> Dict[int, Tuple[str, float]]:
        """Tone curve per channel (copy, read on the Tk thread; only non-linear channels are listed)."""
        return {c: norm_tone(t) for c, t in self.ch_tone.items() if norm_tone(t)[0] != "linear"}

    def _on_tone_kind(self) -> None:
        """γ / asinh drop-down: switching fills in that curve's usual value (γ 0.6, asinh 50 = the video default) and applies it."""
        kind = self.tone_kind_var.get()
        self.gamma_var.set(f"{VIDEO_TONE_DEFAULT[1]:g}" if kind == "asinh" else "0.6")
        self._set_gamma_all()

    def _set_gamma_all(self) -> None:
        """Tone value entry: the curve of the drop-down (γ or asinh) with this value for every channel. γ 1 = linear; asinh k 0.1-1000
        (larger = stronger). Typing 'mix' back or an unreadable value changes nothing."""
        txt = self.gamma_var.get().strip().replace(",", ".")
        try:
            g = float(txt)
        except ValueError:
            self._sync_gamma_entry()
            return
        if self.tone_kind_var.get() == "asinh":
            if not 0.1 <= g <= 1000:
                self.status_var.set("asinh must be between 0.1 and 1000 (5 mild, 50 strong; γ 1 = linear).")
                self._sync_gamma_entry()
                return
            new = {c: ("asinh", g) for c in self.channels}
        else:
            if not 0.05 <= g <= 10:
                self.status_var.set("γ must be between 0.05 and 10 (1 = linear; < 1 = faint structures brighter).")
                self._sync_gamma_entry()
                return
            new = {c: ("gamma", g) for c in self.channels} if abs(g - 1) > 1e-9 else {}
        if new == self.ch_tone:
            return
        self.ch_tone = new
        self._refresh_contrast_win()
        self._render()

    def _sync_gamma_entry(self) -> None:
        """Show the common tone of all channels in the drop-down + value field (γ or asinh), or 'mix' when the channels differ."""
        specs = {norm_tone(self.ch_tone.get(c)) for c in self.channels} or {("linear", 1.0)}
        if len(specs) == 1:
            curve, val = next(iter(specs))
            if curve == "asinh":
                self.tone_kind_var.set("asinh")
                self.gamma_var.set(f"{val:g}")
            else:
                self.tone_kind_var.set("γ")
                self.gamma_var.set("1" if curve == "linear" else f"{val:g}")
        else:
            self.gamma_var.set("mix")

    def _contrast_text(self, chans) -> str:
        tt = tone_text(self.ch_tone, chans)
        tt = f"; {tt}" if tt else ""
        if not self.lock_var.get():
            return f"contrast per image: low {self.plow_var.get():.1f}% high {self.phigh_var.get():.1f}%{tt}"
        return "contrast locked: " + ", ".join(
            f"C{c} {self.fixed_contrast[c][0]:.0f}-{self.fixed_contrast[c][1]:.0f}" if c in self.fixed_contrast
            else f"C{c} auto %" for c in chans) + tt

    def _chan_sig(self, c: int) -> Tuple[str, str]:
        """What channel number `c` means in the open folder: (raw | stacks, channel name)."""
        return (self.mode, str(self.ch_names.get(c, "")).strip().lower())

    def _check_lock_channels(self) -> str:
        """After a folder load: drop locked ranges whose channel number now means something else (other source mode or
        channel name) or no longer exists. Returns a status note ('' if nothing changed)."""
        if not self.fixed_contrast:
            return ""
        dropped = [c for c in list(self.fixed_contrast)
                   if c not in self.channels or self._fixed_sig.get(c) != self._chan_sig(c)]
        for c in dropped:
            self.fixed_contrast.pop(c, None)
            self._fixed_sig.pop(c, None)
        if not dropped:
            return ""
        if not self.fixed_contrast and self.lock_var.get():
            self.lock_var.set(False)
            self._lock_widgets()
        self._refresh_contrast_win()
        return ("   |   contrast lock cleared for " + ", ".join(f"C{c}" for c in dropped)
                + " (different channels in this folder)" + ("; lock off" if not self.lock_var.get() else ""))

    def _lock_widgets(self) -> None:
        """The low/high % sliders do nothing while the contrast is locked: grey them out."""
        st = ["disabled"] if self.lock_var.get() else ["!disabled"]
        self.plow_scale.state(st)
        self.phigh_scale.state(st)

    def _auto_contrast(self) -> str:
        """Auto: each channel's min/max from the image on screen (auto_button_range: fluorescence min = 25th percentile, max
        0.175 % saturated; brightfield its low / high %), then lock them."""
        if self._partial:   # it would lock only the channels that have arrived
            self.status_var.set("Auto contrast: not all ticked channels are there yet; press it again on the complete picture.")
            return "break"
        planes = dict(self._last_planes)
        if self._blank or not planes:
            self.status_var.set("Auto contrast: show an image first (single, channels or tile-scan view).")
            return "break"
        for c, a in planes.items():
            lo, hi = auto_button_range(a, c in self._bf, self.plow_var.get(), self.phigh_var.get())
            side = getattr(self, "_ortho_side", {}) if self.view_var.get() == "ortho" else {}
            if c in side:   # Ortho view: the sections must not clip either (as ortho_range)
                hi = max(hi, auto_range(side[c])[1])
            self.fixed_contrast[c] = (lo, hi)
            self._fixed_sig[c] = self._chan_sig(c)
            self._chan_max[c] = max(self._chan_max.get(c, 0.0), float(a.max()))
        self.lock_var.set(True)
        self._lock_widgets()
        self._refresh_contrast_win()
        self._render()
        return "break"

    def _on_follow(self) -> None:
        """'follow ±k' and 'lock' exclude each other: follow = each frame its own range (smoothed over T), lock = one range for all."""
        if self.follow_var.get() and self.lock_var.get():
            self.lock_var.set(False)
            self._lock_widgets()
            self._refresh_contrast_win()
        self._render()

    def _follow_k(self) -> Optional[int]:
        """k of 'follow ±k' (read on the Tk thread), or None when follow is off or the contrast is locked."""
        if not self.follow_var.get() or self.lock_var.get():
            return None
        try:
            return max(0, min(FOLLOW_K_MAX, int(self.follow_k_var.get())))
        except (tk.TclError, ValueError):
            return 2

    def _view_planes(self, key, t, chans, mip: bool, zi: int, clean_s, window=None) -> Dict[int, np.ndarray]:
        """One frame's full-resolution planes as the single view shows them, before resizing and 'clean': the Z plane, the MIP
        (CQ1 Projection or max over Z), or with 'clean' + MIP the in-focus MIP (`window` = (z0, z1) 0-based keeps the planes).
        Channels without data at this T / Z are left out. Used by 'follow' (neighbouring T) and "Auto T/Z"."""
        cd = self.index.get(key, {}).get(t, {})
        if mip and clean_s is not None and clean_s.focus_planes > 0:
            f = self._focus_planes(key, t, chans, cd, clean_s.focus_planes, window=window)
            if f:
                return {c: a for c, a in f[0].items()}
        out = {}
        for c in chans:
            zl = cd.get(c)
            if not zl:
                continue
            if mip:
                out[c] = self._mip_plane(key, t, c, zl)
            elif zi < len(zl):
                out[c] = self.cache.get(zl[zi][1])
        return out

    def _view_ready(self, planes: Dict[int, np.ndarray], step: int, clean_s, smooth=None) -> Dict[int, np.ndarray]:
        """Smooth, resize by `step` and apply 'clean' exactly as the single view does before composing (so ranges measured
        here are the ones the screen would use)."""
        planes = smooth_planes(planes, smooth)
        use ={c: (tile_scan.downsample(p, step) if step > 1 and tile_scan else p) for c, p in planes.items()}
        st = step if (step > 1 and tile_scan) else 1
        return clean_planes(use, self.voxel[2] * st if self.voxel else None, clean_s)

    def _follow_ranges(self, key, t, chans, mip, zi, clean_s, window, step, plow, phigh, k, use_now, gen, smooth=None):
        """'follow ±k' on screen: median of the own low / high % of the frames T-k .. T+k (same rule as the follow video). The own
        ranges are remembered per view, so stepping on needs only the new frame. -> {channel: (lo, hi)}, or None if superseded."""
        times = self._times(key)
        sig = (key, bool(mip), -1 if mip else int(zi), repr(clean_s), window, int(step), float(plow), float(phigh), tuple(chans),
               repr(sorted((smooth or {}).items())))
        store = self._own_rng
        if len(store) > 5000:
            store.clear()
        store[(sig, t)] = own_ranges(use_now, plow, phigh)
        if t not in times or k == 0:
            return dict(store[(sig, t)])
        ti = times.index(t)
        near = times[max(0, ti - k): ti + k + 1]
        missing = [tt for tt in near if (sig, tt) not in store]
        if len(missing) > 1:
            # read the files of all missing neighbours in ONE parallel batch (was one frame after another: ~0.5 s each on a network share,
            # speed survey 2026-11-28); the per-frame code below then finds them in the cache
            refs: List = []
            for tt in missing:
                cd = self.index.get(key, {}).get(tt, {})
                for c in chans:
                    zl = [r for _z, r in cd.get(c, [])]
                    if not zl:
                        continue
                    if mip and window is not None:
                        part = zl[window[0]:window[1] + 1]
                        # empty = this stack ends before the window; a MIP that is there needs no planes (2026-11-29)
                        if part and not self.cache.has(self.cache.mip_key(part)):
                            refs += part
                    elif mip:
                        pe = self._proj_entry(key, tt, c)
                        if pe:
                            refs.append(pe)
                        elif not self.cache.has(self.cache.mip_key(zl)):
                            refs += zl
                    elif zi < len(zl):
                        refs.append(zl[zi])
            one = next(iter(use_now.values()), None)   # screen-size plane; full-resolution bytes = x step^2
            est = (one.nbytes * int(step) ** 2) if one is not None else 0
            if refs and len(refs) * est < self.cache.max_bytes // 2:
                if gen is not None and gen != self._gen:
                    return None
                self.cache.get_now(refs)
        for tt in near:
            if (sig, tt) in store:
                continue
            if gen is not None and gen != self._gen:
                return None
            store[(sig, tt)] = own_ranges(self._view_ready(self._view_planes(key, tt, chans, mip, zi, clean_s, window), step,
                                                           clean_s, smooth), plow, phigh)
        return median_ranges([store[(sig, tt)] for tt in near], chans) or dict(store[(sig, t)])

    def _auto_all(self) -> str:
        """"Auto T/Z" (user 2026-11-27: "can auto do it for all Z and T?"): the same rule as Auto (auto_button_range) on the pixels of
        ALL time points of this field (up to AUTO_ALL_MAX_FRAMES, spread evenly) in the current view - MIP, clean in-focus MIP (planes of
        the T on screen), or in a single-plane view up to AUTO_ALL_Z_PER_T Z planes per T spread over the stack - then locked. Runs in the
        background; the status line shows the progress."""
        key = self._current_key()
        if key is None or key not in self.index or self.view_var.get() not in ("single", "channels"):
            self.status_var.set("Auto T/Z: open one image (Single image or Channels view) first.")
            return "break"
        chans = [c for c, v in self.ch_vars.items() if v.get()] if self.view_var.get() == "single" else sorted(self.ch_vars)
        if not chans:
            self.status_var.set("Auto T/Z: tick at least one channel.")
            return "break"
        mip, zi, clean_s = self.mip_var.get(), self.z_var.get(), self._clean_settings()
        smooth, bfs, plow, phigh = self._smoothing(), set(self._bf), self.plow_var.get(), self.phigh_var.get()
        step = int(getattr(self, "_disp_step", 1) or 1)
        times = self._times(key)
        t_now = times[min(self.t_var.get(), len(times) - 1)]   # read on the Tk thread
        if len(times) > AUTO_ALL_MAX_FRAMES:
            times = [times[int(round(i))] for i in np.linspace(0, len(times) - 1, AUTO_ALL_MAX_FRAMES)]
        self._auto_all_gen += 1
        agen = self._auto_all_gen
        self.auto_all_btn.state(["disabled"])

        def work():
            try:
                window = None
                if mip and clean_s is not None and clean_s.focus_planes > 0:   # one in-focus window: that of the T on screen
                    f = self._focus_planes(key, t_now, chans, self.index[key].get(t_now, {}), clean_s.focus_planes)
                    window = (f[1][0] - 1, f[1][1] - 1) if f else None
                pix: Dict[int, list] = {c: [] for c in chans}
                n_done, jobs = 0, []
                for tt in times:
                    if mip:
                        jobs.append((tt, zi))
                    else:
                        nz = max((len(v) for v in self.index[key].get(tt, {}).values()), default=0)
                        zs = sorted({int(round(z)) for z in np.linspace(0, nz - 1, min(nz, AUTO_ALL_Z_PER_T))}) if nz else []
                        jobs += [(tt, z) for z in zs]
                vmax: Dict[int, float] = {}

                def one(job):   # -> {channel: (subsampled pixels, max)} of one frame; read 4 frames at a time (network shares)
                    if agen != self._auto_all_gen:
                        return None
                    use = self._view_ready(self._view_planes(key, job[0], chans, mip, job[1], clean_s, window), step, clean_s,
                                           smooth)
                    return {c: (p[::4, ::4].ravel().copy(), float(p.max())) for c, p in use.items()}
                with ThreadPoolExecutor(max_workers=4) as ex:
                    for res in ex.map(one, jobs):
                        if res is None or agen != self._auto_all_gen:
                            return
                        for c, (s, mx) in res.items():
                            pix[c].append(s)
                            vmax[c] = max(vmax.get(c, 0.0), mx)
                        n_done += 1
                        if n_done % 5 == 0 or n_done == len(jobs):
                            self._results.put(("auto_all_progress", agen, f"Auto T/Z: {n_done}/{len(jobs)} frames read ..."))
                rng = {}
                for c, lst in pix.items():
                    if lst:
                        rng[c] = auto_button_range(np.concatenate(lst), c in bfs, plow, phigh)
                what = ("in-focus MIP (clean, Z {}-{} of T on screen)".format(window[0] + 1, window[1] + 1) if window
                        else "MIP" if mip else f"{AUTO_ALL_Z_PER_T} Z planes per T")
                note = (f"Auto T/Z: contrast from {len(times)} time points x {what} ({len(jobs)} frames, "
                        f"min = {AUTO_FLOOR_PCT:g}th percentile, max {AUTO_SATURATED / 2:g} % saturated"
                        + ("; brightfield low / high %" if any(c in bfs for c in rng) else "") + "), locked: " +", ".join(f"C{c} {a:.0f}-{b:.0f}" for c, (a, b) in rng.items()))
                self._results.put(("auto_all", agen, rng, vmax, note))
            except Exception as e:
                self._results.put(("auto_all", agen, None, None, f"Auto T/Z failed: {e}"))
        threading.Thread(target=work, daemon=True).start()
        self.status_var.set(f"Auto T/Z: reading {len(times)} time points ...")
        return "break"

    def _on_auto_all(self, agen, rng, vmax, note) -> None:
        if agen != self._auto_all_gen:
            return
        self.auto_all_btn.state(["!disabled"])
        if rng:
            for c, r in rng.items():
                self.fixed_contrast[c] = r
                self._fixed_sig[c] = self._chan_sig(c)
                self._chan_max[c] = max(self._chan_max.get(c, 0.0), vmax.get(c, 0.0))
            self.follow_var.set(False)
            self.lock_var.set(True)
            self._lock_widgets()
            self._refresh_contrast_win()
            self._render()
        self.status_var.set(note)   # until the new image arrives (its status line then says "locked")

    def _on_lock(self) -> None:
        if self.lock_var.get() and self.follow_var.get():
            self.follow_var.set(False)   # lock and follow exclude each other
        if self.lock_var.get() and not self.fixed_contrast:
            if not self._last_planes:
                self.lock_var.set(False)
                self.status_var.set("Lock: show an image first, then press Auto (a).")
                return
            self._auto_contrast()   # locking without values = lock what Auto gives for the image on screen
            return
        self._lock_widgets()
        self._refresh_contrast_win()
        self._render()

    def _open_contrast_win(self) -> None:
        if self.contrast_win is not None and self.contrast_win.winfo_exists():
            self.contrast_win.lift()
            return
        self.contrast_win = tk.Toplevel(self.root)
        self.contrast_win.title("Contrast (min / max and tone per channel)")
        self.contrast_win.configure(bg=T["bg"])
        self.contrast_win.transient(self.root)
        self.contrast_win.bind("a", lambda e: self._auto_contrast())
        self._refresh_contrast_win()
        _dark_title_bar(self.contrast_win)

    def _refresh_contrast_win(self) -> None:
        """(Re)build the Min/Max window: two sliders per channel. Moving one locks the contrast."""
        win = self.contrast_win
        if win is None or not win.winfo_exists():
            return
        for ch in win.winfo_children():
            ch.destroy()
        frm = ttk.Frame(win, padding=12)
        frm.pack(fill="both", expand=True)
        self._sync_gamma_entry()
        ttk.Label(frm, text="Intensity range shown per channel (locked: the same for every Z / T / field).",
                  style="Muted.TLabel").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
        redraw = lambda: self._render(debounce=True)  # noqa: E731
        row = 1
        for c in self.channels:
            if c in self.fixed_contrast:
                lo, hi = self.fixed_contrast[c]
            elif c in self._last_planes:
                lo, hi = auto_button_range(self._last_planes[c], c in self._bf, self.plow_var.get(), self.phigh_var.get())
            else:
                lo, hi = 0.0, max(self._chan_max.get(c, 0.0), 1.0)
            if c in self._last_planes:
                self._chan_max[c] = max(self._chan_max.get(c, 0.0), float(self._last_planes[c].max()))
            smax = max(self._chan_max.get(c, 0.0), hi * 1.25, 10.0)
            res = 1.0 if smax > 200 else 0.01
            vlo, vhi = tk.DoubleVar(value=round(lo, 2)), tk.DoubleVar(value=round(hi, 2))

            def changed(c=c, vlo=vlo, vhi=vhi, res=res):
                a, b = float(vlo.get()), float(vhi.get())
                if b <= a:
                    b = a + res
                self.fixed_contrast[c] = (a, b)
                self._fixed_sig[c] = self._chan_sig(c)
                if not self.lock_var.get():
                    self.lock_var.set(True)
                    self._lock_widgets()
                redraw()
            sw = tk.Label(frm, width=2, bd=0)
            _style_swatch(sw, self.ch_colors.get(c, "#ffffff"))
            sw.grid(row=row, column=0, rowspan=2, sticky="ns", padx=(0, 6), pady=2)
            ttk.Label(frm, text=f"C{c} {self.ch_names.get(c, '')}".strip()).grid(row=row, column=1, rowspan=2, sticky="w",
                                                                              padx=(0, 10))
            fmt = "{:.0f}" if res >= 1 else "{:.2f}"
            ttk.Label(frm, text="min", style="Muted.TLabel").grid(row=row, column=2, sticky="e")
            f1, _ = _slider(frm, vlo, 0, smax, changed, resolution=res, length=320, fmt=fmt)
            f1.grid(row=row, column=3, sticky="we")
            ttk.Label(frm, text="max", style="Muted.TLabel").grid(row=row + 1, column=2, sticky="e")
            f2, _ = _slider(frm, vhi, 0, smax, changed, resolution=res, length=320, fmt=fmt)
            f2.grid(row=row + 1, column=3, sticky="we")
            # tone curve of this channel (2026-11-27): applied after min / max
            curve0, val0 = norm_tone(self.ch_tone.get(c))
            cv, vv = tk.StringVar(value=curve0), tk.StringVar(value=f"{val0:g}")
            ttk.Label(frm, text="tone", style="Muted.TLabel").grid(row=row + 2, column=2, sticky="e")
            tb = ttk.Frame(frm)
            tb.grid(row=row + 2, column=3, sticky="w", pady=(2, 8))

            def tone_changed(_e=None, c=c, cv=cv, vv=vv, picked=False):
                curve = cv.get()
                if picked:   # a new curve starts at its useful default value (gamma 0.6, asinh 10)
                    vv.set(f"{TONE_DEFAULT[curve]:g}")
                try:
                    val = float(vv.get().replace(",", "."))
                except ValueError:
                    self.status_var.set(f"C{c} tone: '{vv.get()}' is not a number.")
                    return
                spec = norm_tone((curve, val))
                if spec[0] == "linear":
                    self.ch_tone.pop(c, None)
                else:
                    self.ch_tone[c] = spec
                self._sync_gamma_entry()
                redraw()
            cb = ttk.Combobox(tb, textvariable=cv, values=TONE_CURVES, state="readonly", width=7)
            cb.pack(side="left")
            cb.bind("<<ComboboxSelected>>", lambda e, f=tone_changed: f(picked=True))
            ve = ttk.Entry(tb, textvariable=vv, width=5)
            ve.pack(side="left", padx=(4, 0))
            ve.bind("<Return>", tone_changed)
            ve.bind("<FocusOut>", tone_changed)
            row += 3
        ttk.Label(frm, text="tone (after min / max):  gamma < 1 = faint structures brighter (0.4-0.7 typical);  "
                            "asinh 5-50 = bright cells AND faint processes visible (stronger = larger).\n"
                            "Display and exports only; written into the PNG / video / montage notes.",
                  style="Muted.TLabel", justify="left").grid(row=row, column=0, columnspan=4, sticky="w", pady=(0, 6))
        row += 1
        btns = ttk.Frame(frm)
        btns.grid(row=row, column=0, columnspan=4, sticky="e", pady=(6, 0))
        ttk.Button(btns, text="Auto from image (a)", style="Accent.TButton",
                   command=self._auto_contrast).pack(side="left")
        ttk.Button(btns, text="Unlock: per-image %",
                   command=lambda: (self.lock_var.set(False), self._on_lock())).pack(side="left", padx=6)

    # ---- PNG export ----
    def _export_dialog(self) -> str:
        """Ask what to save (one Z plane / MIP of all Z / MIP of a Z range, resolution, scale bar), then write the PNG(s)
        in the background. Uses the checked channels, their colours and the current low/high % contrast."""
        if self._compare_shown:
            return self._not_in_compare("Saving a PNG")
        key = self._current_key()
        if key is None or not self.index:
            return "break"
        if self._exporting:
            self.status_var.set("A PNG export is still running (button 'Cancel PNG export' stops it).")
            return "break"
        if self.view_var.get() == "all":
            messagebox.showinfo("Save PNG", "PNG export saves one image or one stitched tile scan.\n"
                                            "Click a tile to open that image first.")
            return "break"
        if self.view_var.get() == "ortho":
            return self._export_ortho(key)
        times = self._times(key)
        t = times[min(self.t_var.get(), len(times) - 1)]
        cdict = self.index[key][t]
        chans = [c for c in self.channels if self.ch_vars[c].get() and c in cdict]
        if not chans:
            messagebox.showinfo("Save PNG", "Tick at least one channel (present at this T).")
            return "break"
        scan_grid = None
        if self.view_var.get() == "scan" and self.scan_info is not None:
            gk = self.scan_info.field_grid.get(key)
            scan_grid = self.scan_info.grids[gk] if gk is not None else None
        n_z = max(len(cdict[c]) for c in chans)
        zi = min(self.z_var.get(), n_z - 1)
        w, f = key

        # full-resolution size of what will be saved
        if scan_grid is not None:
            xs, ys = [tl.x for tl in scan_grid.tiles], [tl.y for tl in scan_grid.tiles]
            full_w = int((max(xs) - min(xs)) / scan_grid.px_um[0] + scan_grid.tile_px[1])
            full_h = int((max(ys) - min(ys)) / scan_grid.px_um[1] + scan_grid.tile_px[0])
            what = f"Stitched tile scan {self._well_both(w)} A{scan_grid.area} ({len(scan_grid.tiles)} tiles)"
        else:
            zl0 = cdict[chans[0]]
            full_h, full_w = self.cache.get(zl0[min(zi, len(zl0) - 1)][1]).shape[:2]
            what = self._key_text(w, f)
        factors = [1, 2, 4, 8]
        default_factor = next((k for k in factors if max(full_w, full_h) / k <= 16000), 8)

        top = tk.Toplevel(self.root)
        top.title("Save PNG")
        top.configure(bg=T["bg"])
        top.transient(self.root)
        top.resizable(False, False)
        frm = ttk.Frame(top, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=f"{what}   T{t:04d}   " + "+".join(f"C{c}" for c in chans)).grid(
            row=0, column=0, columnspan=6, sticky="w")
        ttk.Label(frm, text="checked channels, current colours and contrast (low/high %)",
                  style="Muted.TLabel").grid(row=1, column=0, columnspan=6, sticky="w", pady=(0, 10))

        zmode = tk.StringVar(value="all" if self.mip_var.get() else "plane")
        zplane = tk.IntVar(value=zi + 1)
        z0v, z1v = tk.IntVar(value=1), tk.IntVar(value=n_z)
        ttk.Label(frm, text="Z", style="Muted.TLabel").grid(row=2, column=0, sticky="nw", padx=(0, 10))

        def spin(var, col, row):
            sb = ttk.Spinbox(frm, from_=1, to=n_z, width=5, textvariable=var)
            sb.grid(row=row, column=col, sticky="w", padx=(2, 4))
            return sb
        ttk.Radiobutton(frm, text="Selected plane   Z", value="plane", variable=zmode).grid(row=2, column=1, sticky="w")
        sp = spin(zplane, 2, 2)
        ttk.Label(frm, text=f"of {n_z}", style="Muted.TLabel").grid(row=2, column=3, sticky="w")
        ttk.Radiobutton(frm, text=f"MIP of all Z  ({n_z} planes)", value="all", variable=zmode).grid(
            row=3, column=1, columnspan=4, sticky="w", pady=2)
        ttk.Radiobutton(frm, text="MIP of Z range   from", value="range", variable=zmode).grid(row=4, column=1, sticky="w")
        s0 = spin(z0v, 2, 4)
        ttk.Label(frm, text="to").grid(row=4, column=3, sticky="w")
        s1 = spin(z1v, 4, 4)
        for sb, mode in ((sp, "plane"), (s0, "range"), (s1, "range")):   # editing a number selects its option
            sb.bind("<FocusIn>", lambda e, m=mode: zmode.set(m))
            sb.configure(command=lambda m=mode: zmode.set(m))

        ttk.Label(frm, text="Size", style="Muted.TLabel").grid(row=5, column=0, sticky="w", padx=(0, 10), pady=(12, 0))
        fac_var = tk.StringVar()
        fac_labels = {k: (f"full resolution ({full_w} x {full_h} px)" if k == 1
                          else f"1/{k}  ({full_w // k} x {full_h // k} px)") for k in factors}
        fac_var.set(fac_labels[default_factor])
        ttk.Combobox(frm, textvariable=fac_var, values=[fac_labels[k] for k in factors], state="readonly",
                     width=34).grid(row=5, column=1, columnspan=4, sticky="w", pady=(12, 0))
        from cq1_data import system_memory_mb
        mem = system_memory_mb()
        free_gb = mem[1] / 1024 if mem else None
        ram_lbl = ttk.Label(frm, style="Muted.TLabel")   # next to the size combo
        ram_lbl.grid(row=5, column=5, sticky="w", padx=(10, 0), pady=(12, 0))

        def ram_need(k: int) -> float:
            return export_peak_gb(full_h // k, full_w // k, len(chans))

        def update_ram(*_):
            k = next(k for k, lab in fac_labels.items() if lab == fac_var.get())
            need = ram_need(k)
            txt = f"needs ≈ {need:.1f} GB RAM" + (f"  ({free_gb:.1f} GB free)" if free_gb else "")
            too_much = free_gb is not None and need > 0.7 * free_gb
            ram_lbl.configure(text=txt + ("  ⚠ too much: choose a smaller size" if too_much else ""),
                              foreground="#ff9d57" if too_much else T["muted"])
        # default: the largest size that is <= 16000 px AND fits comfortably in the free RAM
        default_factor = next((k for k in factors if max(full_w, full_h) / k <= 16000
                               and (free_gb is None or ram_need(k) <= 0.5 * free_gb)), 8)
        fac_var.set(fac_labels[default_factor])
        fac_var.trace_add("write", update_ram)
        update_ram()
        bar_var = tk.BooleanVar(value=bool(self.scale_var.get() and self.voxel))
        sep_var = tk.BooleanVar(value=self.grid_var.get())
        label_var = tk.BooleanVar(value=False)   # bar only by default; its length goes into the file name
        cb = ttk.Checkbutton(frm, text="burn in scale bar", variable=bar_var)
        cb.grid(row=6, column=1, columnspan=2, sticky="w", pady=(8, 0))
        cbl = ttk.Checkbutton(frm, text="with µm text", variable=label_var)
        cbl.grid(row=6, column=3, columnspan=2, sticky="w", pady=(8, 0))
        if not self.voxel:
            cb.state(["disabled"])
            cbl.state(["disabled"])
            bar_var.set(False)
        ttk.Checkbutton(frm, text="also save each channel as its own grey image", variable=sep_var).grid(
            row=7, column=1, columnspan=4, sticky="w")
        fmt_var = tk.StringVar(value=getattr(self, "_export_fmt", "png"))
        ttk.Label(frm, text="Format", style="Muted.TLabel").grid(row=8, column=0, sticky="w", padx=(0, 10), pady=(8, 0))
        ffr = ttk.Frame(frm)
        ffr.grid(row=8, column=1, columnspan=5, sticky="w", pady=(8, 0))
        ttk.Radiobutton(ffr, text="PNG", value="png", variable=fmt_var).pack(side="left")
        ttk.Radiobutton(ffr, text="TIFF (Fiji reads the µm pixel size)", value="tif",
                        variable=fmt_var).pack(side="left", padx=(12, 0))

        def do_save():
            try:
                mode = zmode.get()
                if mode == "plane":
                    zsel = ("plane", max(1, min(n_z, int(zplane.get()))) - 1)
                    ztxt = f"Z{zsel[1] + 1:02d}"
                elif mode == "range":
                    a, b = int(z0v.get()), int(z1v.get())
                    if not (1 <= a <= b <= n_z):
                        messagebox.showerror("Save PNG", f"Z range must satisfy 1 <= from <= to <= {n_z}.", parent=top)
                        return
                    zsel = ("range", a - 1, b - 1) if (a, b) != (1, n_z) else ("all",)
                    ztxt = f"MIP_Z{a:02d}-{b:02d}" if zsel[0] == "range" else "MIP"
                else:
                    zsel, ztxt = ("all",), "MIP"
            except (tk.TclError, ValueError):
                messagebox.showerror("Save PNG", "Z values must be whole numbers.", parent=top)
                return
            factor = next(k for k, lab in fac_labels.items() if lab == fac_var.get())
            if free_gb is not None and ram_need(factor) > 0.7 * free_gb:
                if not messagebox.askyesno(
                        "Save PNG", f"This export needs about {ram_need(factor):.1f} GB of RAM, but only "
                                    f"{free_gb:.1f} GB are free. It may fail or make the computer swap.\n\n"
                                    f"Save anyway? (No = pick a smaller size)", parent=top):
                    return
            base = (f"W{w:04d}_A{scan_grid.area}_scan" if scan_grid is not None
                    else re.sub(r"\s+", "_", self._key_text(w, f, well_id=False)))
            name = f"{base}_T{t:04d}_{ztxt}_" + "+".join(f"C{c}" for c in chans) + ("" if factor == 1 else f"_bin{factor}")
            bar_um = _nice_bar_um(full_w // factor, self.voxel[2] * factor) if (bar_var.get() and self.voxel) else None
            if bar_um:
                name += f"_bar{bar_um:g}um"
            ext = "." + fmt_var.get()
            self._export_fmt = fmt_var.get()   # remembered for the next export in this session
            types = [("PNG", "*.png"), ("TIFF (ImageJ / Fiji)", "*.tif")]
            out = filedialog.asksaveasfilename(parent=top, defaultextension=ext, initialfile=name + ext,
                                               initialdir=self._export_dir,
                                               filetypes=types if ext == ".png" else types[::-1])
            if not out:
                return
            self._export_dir = os.path.dirname(out)
            opts = dict(key=key, t=t, chans=chans, scan_grid=scan_grid, zsel=zsel, factor=factor,
                        bar=bar_var.get(), bar_label=label_var.get(), separate=sep_var.get(), colors={c: self.ch_colors[c] for c in chans},
                        plow=self.plow_var.get(), phigh=self.phigh_var.get(), out=out, ranges=self._ranges(),
                        tones=self._tones(), bfs=set(self._bf), smooth=self._smoothing(),
                        desc=f"{self._loaded_path} | {what} T{t} {ztxt} "
                             + "+".join(f"C{c}" for c in chans) + " | " + self._contrast_text(chans)
                             + (f" | {smooth_text(self._smoothing(), chans)}, display only"
                                if smooth_text(self._smoothing(), chans) else "")
                             + f" | binning {factor}")
            top.destroy()
            self.status_var.set(f"Saving PNG {os.path.basename(out)} ... (reading planes)")
            self._export_cancel.clear()
            self._exporting = True
            self.export_btn.configure(text="Cancel PNG export", command=self._cancel_export)
            threading.Thread(target=self._frozen_for_export()._export_work, kwargs=opts, daemon=True).start()

        btns = ttk.Frame(frm)
        btns.grid(row=8, column=0, columnspan=6, sticky="e", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=top.destroy).pack(side="right")
        ttk.Button(btns, text="Save...", style="Accent.TButton", command=do_save).pack(side="right", padx=(0, 6))
        top.bind("<Escape>", lambda e: top.destroy())
        top.bind("<Return>", lambda e: do_save())
        _dark_title_bar(top)
        try:   # modal; grab needs the window mapped first
            top.wait_visibility()
            top.grab_set()
        except tk.TclError:
            pass
        return "break"

    def _cancel_export(self) -> None:
        self._export_cancel.set()
        self.status_var.set("Cancelling the PNG export ... (stops after the planes being read)")

    def _frozen_for_export(self):
        """A copy of the browser's state for one export (2026-12-07, found in the sibling-browser review). The export threads read pixel
        size, folder, image list and the 'clean' settings from `self`; on the live window these follow whatever is opened or
        switched meanwhile, so a file could get the wrong scale bar. The copy is shallow: plane cache, message queue and
        Cancel stay shared; nothing is copied that costs memory or reading."""
        snap = copy.copy(self)
        snap._scan_geo = dict(self._scan_geo)       # emptied in place on a folder change: keep an own one
        snap._smooth_now = dict(self._smooth_now)
        return snap

    def _export_plane(self, key, t: int, c: int, zsel: tuple, notes: Optional[set] = None) -> Optional[np.ndarray]:
        """Full-resolution plane of one channel for the export: a Z plane, the MIP of all Z (CQ1 Projection plane when
        available) or the MIP of a Z range. A channel whose own stack is shorter (camera dropout) is NOT clamped:
        past its end it gives None (= blank, as in the display), a range is cut to its planes; `notes` collects why."""
        zl = self.index.get(key, {}).get(t, {}).get(c)
        if not zl:
            return None
        last = len(zl) - 1
        if zsel[0] == "plane":
            if zsel[1] > last:
                if notes is not None:
                    notes.add(f"C{c} blank (only {len(zl)} z)")
                return None
            return self.cache.get(zl[zsel[1]][1])
        if zsel[0] == "all" or (zsel[1] == 0 and zsel[2] >= last):
            return self._mip_plane(key, t, c, zl)
        if zsel[1] > last:
            if notes is not None:
                notes.add(f"C{c} blank (only {len(zl)} z)")
            return None
        if zsel[2] > last and notes is not None:
            notes.add(f"C{c} MIP over Z{zsel[1] + 1}-{len(zl)} only (stack ends)")
        return self.cache.get_mip([p for _z, p in zl[zsel[1]:min(zsel[2], last) + 1]])

    def _export_work(self, key, t, chans, scan_grid, zsel, factor, bar, separate, colors, plow, phigh, out, desc,
                     bar_label=False, ranges=None, tones=None, bfs=None, smooth=None):
        ranges = ranges or {}
        tones = tones or {}   # tone curve per channel; already in `desc` (via _contrast_text)
        notes: set = set()   # short channels (camera dropout): blank / cut range -> status line + PNG Description
        cancel = self._export_cancel

        def check():
            if cancel.is_set():
                raise _ExportCancelled()

        try:
            def shrink(a):
                if factor <= 1:
                    return a
                return tile_scan.downsample(a, factor) if tile_scan else a[::factor, ::factor]

            mosaics: Dict[int, np.ndarray] = {}
            tiles_cleaned = False   # stitched scan: 'clean' already applied per tile (CLEAN_PER_TILE)
            if scan_grid is None:
                for c in chans:
                    check()
                    p = self._export_plane(key, t, c, zsel, notes)
                    if p is not None:
                        mosaics[c] = shrink(smooth_plane(p, (smooth or {}).get(c)))
            else:
                well = key[0]
                fields = [tl.f for tl in scan_grid.tiles]
                geo = None
                for i, c in enumerate(chans):
                    check()
                    self._results.put(("export", f"Saving PNG: reading tiles of C{c} ({i + 1}/{len(chans)}) ... "
                                                 f"(button 'Cancel PNG export' stops it)"))

                    def one(f_):
                        check()
                        return self._export_plane((well, f_), t, c, zsel, notes)
                    with ThreadPoolExecutor(max_workers=IO_THREADS) as ex:
                        res = ex.map(one, fields)
                        tiles = {f_: shrink(smooth_plane(p, (smooth or {}).get(c))).astype(np.float32, copy=False)
                                 for f_, p in zip(fields, res) if p is not None}
                    check()
                    if not tiles:
                        continue
                    if geo is None:   # placement measured once, on the first channel, at the export resolution
                        self._results.put(("export", "Saving PNG: measuring tile overlaps ..."))
                        ref = tiles
                        if (smooth or {}).get(c):   # as on screen: placement is measured on the raw tiles
                            ref = {f_: shrink(self._export_plane((well, f_), t, c, zsel)).astype(np.float32, copy=False)
                                   for f_ in tiles}
                        geo = tile_scan.plan(scan_grid, factor, ref)
                    if self._clean_now is not None and CLEAN_PER_TILE:   # as the stitched view: clean every tile, then blend
                        um_e = self.voxel[2] * factor if self.voxel else None
                        tiles = {f_: clean_planes({c: p_}, um_e, self._clean_now)[c] for f_, p_ in tiles.items()}
                        tiles_cleaned = True
                    mosaics[c] = tile_scan.blend(geo, tiles)
                    del tiles
            if not mosaics:
                raise ValueError("no plane of the checked channels at this T"
                                 + (f" ({'; '.join(sorted(notes))})" if notes else ""))
            check()
            self._results.put(("export", "Saving PNG: composing ..."))
            ref = next(iter(mosaics.values()))
            for c in chans:   # a channel past its stack end stays in the merge as a blank plane (same as the screen)
                if c not in mosaics and c in self.index.get(key, {}).get(t, {}):
                    mosaics[c] = np.zeros(ref.shape, np.float32)
            if notes:
                desc += " | " + "; ".join(sorted(notes))
            use = [c for c in chans if c in mosaics]
            um = self.voxel[2] * factor if self.voxel else None
            clean_s = self._clean_now   # the 'clean' switch as on screen (display only; written into the file note)
            if clean_s is not None:
                if not tiles_cleaned:   # a stitched scan was already cleaned tile by tile above
                    mosaics = clean_planes(mosaics, um, clean_s)
                desc += " | " + clean_legend(clean_s, bool(um), any(tones.get(c) for c in use)) + (
                    " (clean applied to each tile before blending)" if tiles_cleaned else "")
            rgb = composite([mosaics[c] for c in use], [colors[c] for c in use], plow, phigh, as_uint8=True,
                            ranges=[ranges.get(c) for c in use], tones=[tones.get(c) for c in use],
                            underlay=[c in (bfs or ()) for c in use])
            if bfs and any(c in bfs for c in use) and any(c not in bfs for c in use):
                desc += f" | brightfield {'+'.join(f'C{c}' for c in use if c in bfs)} as dim grey underlay ({BF_UNDERLAY:g} of its range)"
            bar_txt = ""
            if bar and um:
                bar_um = _nice_bar_um(rgb.shape[1], um)
                bar_txt = f"scale bar {bar_um:g} um"
                desc += f" | {bar_txt}"
                rgb = burn_scale_bar(rgb, um, bar_label)
                # the dialog guessed the bar length for the file name from the expected size: keep the name true
                out = os.path.join(os.path.dirname(out), re.sub(r"_bar[\d.]+um", f"_bar{bar_um:g}um",
                                                                os.path.basename(out)))
            save_image(out, rgb, um, desc)
            written = [out]
            if separate:
                stem, ext = os.path.splitext(out)
                for c in use:
                    g = composite([mosaics[c]], ["#FFFFFF"], plow, phigh, as_uint8=True,
                                  ranges=[ranges.get(c)], tones=[tones.get(c)])[..., 0].copy()
                    if bar and um:
                        g = burn_scale_bar(g, um, bar_label)
                    p = f"{stem}_C{c}{ext or '.png'}"
                    save_image(p, g, um, desc + f" | channel C{c} grey")
                    written.append(p)
            h, w_ = rgb.shape[:2]
            extra = f" + {len(written) - 1} grey channel image(s)" if len(written) > 1 else ""
            kind = "TIFF (Fiji-calibrated)" if out.lower().endswith((".tif", ".tiff")) else "PNG"
            self._results.put(("export", f"Saved {w_} x {h} px {kind}: {out}{extra}"
                                         + (f"   ({um:.4g} µm/px)" if um else "")
                                         + (f"   {bar_txt.replace('um', 'µm')}" if bar_txt else "")
                                         + (f"   |   ⚠ {'; '.join(sorted(notes))}" if notes else "")))
        except _ExportCancelled:
            self._results.put(("export", "PNG export cancelled (nothing written)."))
        except MemoryError:
            self._results.put(("error", "PNG export failed: out of memory. Choose a smaller size (1/2, 1/4) "
                                        "or fewer channels."))
        except Exception as e:
            self._results.put(("error", f"PNG export failed: {e}"))
        finally:
            self._results.put(("export_done",))

    # ---- time-course video ----
    def _view_region(self):
        """(y0, y1, x0, x1) in full-resolution px of the zoomed single image on screen, or None (not zoomed / not the
        single view). Display pixel i covers full-resolution pixels [i * step, (i + 1) * step)."""
        if self._crop_geom is None or not self._is_zoomed():
            return None
        full_h, full_w, step = self._crop_geom
        xa, xb = self.ax.get_xlim()
        yb, ya = self.ax.get_ylim()
        x0, x1 = max(0, int((xa + 0.5) * step)), min(full_w, int(np.ceil((xb + 0.5) * step)))
        y0, y1 = max(0, int((ya + 0.5) * step)), min(full_h, int(np.ceil((yb + 0.5) * step)))
        return (y0, y1, x0, x1) if (x1 - x0 >= 8 and y1 - y0 >= 8) else None

    # ---- video of a stitched tile scan (2026-12-03, user: "stitched tile scan should also be abel to save as video") ----
    def _scan_full_size(self, grid) -> Tuple[int, int]:
        """(h, w) of the stitched picture in full-resolution px, from the stage positions (the measured placement can
        differ by some px)."""
        xs, ys = [tl.x for tl in grid.tiles], [tl.y for tl in grid.tiles]
        return (int((max(ys) - min(ys)) / grid.px_um[1] + grid.tile_px[0]),
                int((max(xs) - min(xs)) / grid.px_um[0] + grid.tile_px[1]))

    def _scan_region(self, grid):
        """(y0, y1, x0, x1) in full-resolution px of the zoomed stitched picture on screen, or None (not zoomed)."""
        if self._scan_layout is None or not self._is_zoomed():
            return None
        step = tile_scan.choose_step(grid)
        full_h, full_w = self._scan_full_size(grid)
        xa, xb = self.ax.get_xlim()
        yb, ya = self.ax.get_ylim()
        if len(self._scan_layout) > 2:   # channel panels
            pw, ph, shrink = self._scan_layout[2]
            ox = max(0, int((xa + xb) / 2 // (pw + GRID_GAP))) * (pw + GRID_GAP)
            oy = max(0, int((ya + yb) / 2 // (ph + GRID_GAP))) * (ph + GRID_GAP)
            xa, xb = max(-0.5, xa - ox), min(pw - 0.5, xb - ox)
            ya, yb = max(-0.5, ya - oy), min(ph - 0.5, yb - oy)
            step *= shrink
        x0, x1 = max(0, int((xa + 0.5) * step)), min(full_w, int(np.ceil((xb + 0.5) * step)))
        y0, y1 = max(0, int((ya + 0.5) * step)), min(full_h, int(np.ceil((yb + 0.5) * step)))
        return (y0, y1, x0, x1) if (x1 - x0 >= 8 and y1 - y0 >= 8) else None

    def _scan_video_frames(self, grid, times, chans, zsel):
        """As `_video_frames`, per tile: [(T, {channel: ("tiles", {field: ("plane", ref) | ("mip", [refs])}) | None})]."""
        notes, per_tile = set(), {}
        for tl in grid.tiles:
            frames, n = self._video_frames((grid.well, tl.f), times, chans, zsel)
            notes |= {x.replace("(blank)", "(tile left out)") for x in n}
            per_tile[tl.f] = frames
        out = []
        for i, t in enumerate(times):
            spec = {}
            for c in chans:
                tiles = {f: fr[i][1][c] for f, fr in per_tile.items() if fr[i][1][c] is not None}
                spec[c] = ("tiles", tiles) if tiles else None
            out.append((t, spec))
        return out, notes

    def _video_frames(self, key, times, chans, zsel):
        """What to read for every frame, fixed when the export starts (browsing meanwhile changes nothing):
        [(T, {channel: ("plane", ref) | ("mip", [refs]) | None})] and notes about channels that are blank somewhere."""
        frames, notes = [], set()
        for t in times:
            spec = {}
            for c in chans:
                zl = self.index.get(key, {}).get(t, {}).get(c)
                spec[c] = None
                if not zl:
                    notes.add(f"C{c} missing at some time points (blank)")
                elif zsel[0] == "plane":
                    if zsel[1] < len(zl):
                        spec[c] = ("plane", zl[zsel[1]][1])
                    else:
                        notes.add(f"C{c} blank where it has fewer than {zsel[1] + 1} z")
                elif zsel[0] == "all" or (zsel[1] == 0 and zsel[2] >= len(zl) - 1):
                    pe = self._proj_entry(key, t, c)
                    spec[c] = ("plane", pe) if pe else ("mip", [r for _z, r in zl])
                else:
                    part = zl[zsel[1]:zsel[2] + 1]
                    if part:
                        spec[c] = ("mip", [r for _z, r in part])
                    else:
                        notes.add(f"C{c} blank where its stack ends before the Z range")
            frames.append((t, spec))
        return frames, notes

    def _video_dialog(self) -> str:
        """Ask for time points, Z, area (zoom), size, speed, time stamp, scale bar and format, then write the video."""
        if self._compare_shown:
            return self._not_in_compare("Saving a video")
        key = self._current_key()
        if key is None or not self.index:
            return "break"
        if self._exporting:
            self.status_var.set("An export is still running (its Cancel button stops it).")
            return "break"
        times = self._times(key)
        if len(times) < 2:
            messagebox.showinfo("Save video", "This image has only one time point.")
            return "break"
        if self.view_var.get() not in ("single", "channels", "scan"):
            messagebox.showinfo("Save video", "Videos are made of one image or one tile scan over time: switch to the "
                                              "single image or Tile scan view (not Ortho or the all-images sheet).")
            return "break"
        grid = None   # a tile scan: the video is the stitched picture
        if self.view_var.get() == "scan":
            gk = self._grid_of(key)
            grid = self.scan_info.grids[gk] if gk is not None else None
        t_scr = times[min(self.t_var.get(), len(times) - 1)]
        cdict = self.index[key][times[min(self.t_var.get(), len(times) - 1)]]
        chans = [c for c in self.channels if self.ch_vars[c].get() and c in cdict]
        if not chans:
            messagebox.showinfo("Save video", "Tick at least one channel.")
            return "break"
        n_z = max(len(cdict[c]) for c in chans)
        zi = min(self.z_var.get(), n_z - 1)
        ref = cdict[chans[0]][min(zi, len(cdict[chans[0]]) - 1)][1]
        if grid is None:
            full_h, full_w = self.cache.get(ref).shape[:2]
            region = self._view_region()
        else:
            full_h, full_w = self._scan_full_size(grid)
            region = self._scan_region(grid)
        um = self.voxel[2] if self.voxel else None
        w_, f_ = key
        title = self._key_text(w_, f_)
        if grid is not None:
            title = f"Tile scan {self._scan_name(grid)} ({len(grid.tiles)} tiles)"

        def step_of(which):   # stitched: full-resolution px per frame px, so that a frame stays about <= 2200 px
            if grid is None:
                return 1
            h, w = (region[1] - region[0], region[3] - region[2]) if which == "zoom" and region else (full_h, full_w)
            return max(1, int(np.ceil(max(h, w) / SCAN_VIDEO_PX)))

        def um_of(which):
            return um * step_of(which) if um else None

        top = tk.Toplevel(self.root)
        top.title("Save video")
        top.configure(bg=T["bg"])
        top.transient(self.root)
        top.resizable(False, False)
        frm = ttk.Frame(top, padding=14)
        frm.pack(fill="both", expand=True)

        def head(row, text):
            ttk.Label(frm, text=text, style="Muted.TLabel").grid(row=row, column=0, sticky="nw", padx=(0, 12),
                                                                 pady=(6, 0))
            box = ttk.Frame(frm)
            box.grid(row=row, column=1, sticky="w", pady=(6, 0))
            return box

        ttk.Label(frm, text=f"{title}   " + "+".join(f"C{c}" for c in chans)
                  + f"   {len(times)} time points").grid(row=0, column=0, columnspan=2, sticky="w")

        b = head(1, "Time points")
        t_from, t_to, t_every = tk.IntVar(value=1), tk.IntVar(value=len(times)), tk.IntVar(value=1)
        for text, var, hi in (("from", t_from, len(times)), ("to", t_to, len(times)), ("every", t_every, len(times))):
            ttk.Label(b, text=text).pack(side="left", padx=(0, 3))
            ttk.Spinbox(b, from_=1, to=hi, width=5, textvariable=var).pack(side="left", padx=(0, 10))

        b = head(2, "Z")
        zmode = tk.StringVar(value="all" if self.mip_var.get() else "plane")
        zplane, z0v, z1v = tk.IntVar(value=zi + 1), tk.IntVar(value=1), tk.IntVar(value=n_z)
        r1, r2, r3 = ttk.Frame(b), ttk.Frame(b), ttk.Frame(b)
        for r in (r1, r2, r3):
            r.pack(anchor="w")
        ttk.Radiobutton(r1, text="Selected plane   Z", value="plane", variable=zmode).pack(side="left")
        ttk.Spinbox(r1, from_=1, to=n_z, width=5, textvariable=zplane,
                    command=lambda: zmode.set("plane")).pack(side="left", padx=4)
        ttk.Label(r1, text=f"of {n_z}", style="Muted.TLabel").pack(side="left")
        ttk.Radiobutton(r2, text=f"MIP of all Z  ({n_z} planes)", value="all", variable=zmode).pack(side="left")
        ttk.Radiobutton(r3, text="MIP of Z range   from", value="range", variable=zmode).pack(side="left")
        for var in (z0v, z1v):
            ttk.Spinbox(r3, from_=1, to=n_z, width=5, textvariable=var,
                        command=lambda: zmode.set("range")).pack(side="left", padx=4)

        b = head(3, "Area")
        area = tk.StringVar(value="zoom" if region else "whole")

        def size_of(which):   # in frame px (stitched: about, the measured placement fixes the last few px)
            h, w = (region[1] - region[0], region[3] - region[2]) if which == "zoom" and region else (full_h, full_w)
            return h // step_of(which), w // step_of(which)

        def area_text(which):
            h, w = size_of(which)
            u = um_of(which)
            return (f"{w} x {h} px" + (f"  =  {w * u:.0f} x {h * u:.0f} µm" if u else "")
                    + (f"  (1/{step_of(which)} of full resolution)" if step_of(which) > 1 else ""))
        rz = ttk.Radiobutton(b, value="zoom", variable=area,
                             text="zoomed area on screen:  " + (area_text("zoom") if region else
                                                                "(zoom in with the mouse wheel first)"))
        rz.pack(anchor="w")
        if not region:
            rz.state(["disabled"])
        ttk.Radiobutton(b, value="whole", variable=area, text="whole image:  " + area_text("whole")).pack(anchor="w")

        b = head(4, "Video size")
        factors = [0.25, 0.5, 1, 2, 3, 4, 6, 8, 12]
        size_var = tk.StringVar()
        size_box = ttk.Combobox(b, textvariable=size_var, state="readonly", width=36)
        size_box.pack(anchor="w")
        smooth_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(b, text="smooth enlargement (interpolated; off = sharp original pixels)",
                        variable=smooth_var).pack(anchor="w")
        labels: Dict[str, float] = {}

        def fill_sizes(*_):
            h, w = size_of(area.get())
            labels.clear()
            for k in factors:
                if 64 <= max(h, w) * k <= 8192:
                    labels[f"x{k:g}   ({int(round(w * k))} x {int(round(h * k))} px)"] = k
            # default: the smallest factor that reaches 1080 px without passing 3840 px, else the largest below that
            good = [lab for lab, k in labels.items() if 1080 <= max(h, w) * k <= 3840]
            below = [lab for lab, k in labels.items() if max(h, w) * k <= 3840]
            size_box.configure(values=list(labels))
            size_var.set(good[0] if good else (below[-1] if below else next(iter(labels))))
        area.trace_add("write", fill_sizes)
        fill_sizes()

        b = head(5, "Speed")
        fps = tk.DoubleVar(value=self.fps_var.get())
        ttk.Spinbox(b, from_=0.5, to=60, increment=0.5, width=5, textvariable=fps).pack(side="left")
        ttk.Label(b, text="frames per second").pack(side="left", padx=4)

        b = head(6, "Time stamp")
        stamp = tk.StringVar(value=self.stamp_var.get())
        ttk.Combobox(b, textvariable=stamp, values=STAMP_MODES, state="readonly", width=11).pack(side="left")
        ttk.Label(b, text="top left; elapsed = since this image's first time point",
                  style="Muted.TLabel").pack(side="left", padx=8)

        b = head(7, "Scale bar")
        bar_var = tk.BooleanVar(value=bool(um))
        lab_var = tk.BooleanVar(value=True)
        cb = ttk.Checkbutton(b, text="burn in", variable=bar_var)
        cb.pack(side="left")
        ttk.Label(b, text="length µm").pack(side="left", padx=(10, 3))
        bar_len = tk.StringVar(value="auto")
        blen = ttk.Combobox(b, textvariable=bar_len, width=7,
                            values=["auto"] + [str(v) for v in video_export.NICE_UM if v >= 5])
        blen.pack(side="left")
        cbl = ttk.Checkbutton(b, text="with µm text", variable=lab_var)
        cbl.pack(side="left", padx=(10, 0))
        if not um:
            for wdg in (cb, blen, cbl):
                wdg.state(["disabled"])

        b = head(8, "Contrast")
        locked = [c for c in chans if c in self._ranges()]
        # 2026-11-27 (user: brightness that "dynamically adjusts" in videos): 'follow' gives
        # every frame its own low/high % (smoothed over neighbouring frames) and writes each frame's min/max to the .txt
        # default 'follow' (user 2026-11-27: the setting that shows brightness dimming over time "is just for showing bleaching, so
        # shouldn't be default"); 'fixed' only when the contrast is locked in the main window (a range chosen on purpose: Auto, Auto T/Z, by hand)
        cmode = tk.StringVar(value="fixed" if (self.lock_var.get() and locked) else "follow")
        ttk.Radiobutton(b, value="fixed", variable=cmode, text=(
            "fixed for the whole video:  "
            + ("locked min/max (" + ", ".join(f"C{c}" for c in locked) + ")" if locked else "")
            + (("; " if locked else "") + "low/high % of its first, middle and last frame"
               if len(locked) < len(chans) else "") + "  (brightness comparable over time)")).pack(anchor="w")
        rf = ttk.Frame(b)
        rf.pack(anchor="w")
        ttk.Radiobutton(rf, value="follow", variable=cmode,
                        text=f"follows each frame: low {self.plow_var.get():g} % / high {self.phigh_var.get():g} %, "
                             "median over ±").pack(side="left")
        k_var = tk.IntVar(value=self._follow_k() if self._follow_k() is not None else 2)
        ttk.Spinbox(rf, from_=0, to=5, width=3, textvariable=k_var,
                    command=lambda: cmode.set("follow")).pack(side="left")
        ttk.Label(rf, text="frames").pack(side="left", padx=(3, 0))
        ttk.Label(b, text="   follow: bleaching / fading is hidden (each frame's min/max is listed in the .txt); "
                          "lock is not used", style="Muted.TLabel").pack(anchor="w")
        tt = tone_text(self.ch_tone, chans)
        clean_on = self._clean_now is not None
        vclean = tk.BooleanVar(value=clean_on)
        cc = ttk.Checkbutton(b, variable=vclean, text=("clean (top-hat haze removal + unsharp; "
                             + ("each tile before stitching, as on screen)" if grid is not None
                                else "MIP of the in-focus planes, as on screen)"))
                             + ("" if clean_on else ": switch 'clean' on in the main window first"))
        cc.pack(anchor="w")
        if not clean_on:
            cc.state(["disabled"])
        # tone: asinh 50 is the video default for the fluorescence channels (brightfield keeps its screen tone); "as on screen" = Min/Max/γ...
        vtone = tk.StringVar(value="default")
        dname = f"{VIDEO_TONE_DEFAULT[0]} {VIDEO_TONE_DEFAULT[1]:g}"
        tf_ = ttk.Frame(b)
        tf_.pack(anchor="w")
        ttk.Label(tf_, text="tone:").grid(row=0, column=0, sticky="w", padx=(0, 4))
        ttk.Radiobutton(tf_, value="default", variable=vtone,
                        text=f"{dname} (video default; faint processes visible, bright cells not burnt out)").grid(row=0, column=1, sticky="w")
        ttk.Radiobutton(tf_, value="screen", variable=vtone,
                        text="as on screen: " + (tt.replace("tone ", "", 1) if tt else "linear")
                             + "  (γ field / Min/Max/γ... in the main window)").grid(row=1, column=1, sticky="w")

        b = head(9, "Format")
        ffmpeg = video_export.find_ffmpeg()
        fmt = tk.StringVar(value="mp4" if ffmpeg else "tif")
        r_mp4 = ttk.Radiobutton(b, value="mp4", variable=fmt,
                                text="MP4 (H.264, high quality; plays in PowerPoint)" if ffmpeg else
                                     "MP4: no ffmpeg with H.264 found on this computer")
        r_mp4.pack(anchor="w")
        if not ffmpeg:
            r_mp4.state(["disabled"])
        ttk.Radiobutton(b, value="tif", variable=fmt,
                        text="TIFF time series (lossless; Fiji reads µm and frame interval)").pack(anchor="w")

        def do_save():
            try:
                a, z_, every = int(t_from.get()), int(t_to.get()), int(t_every.get())
                if not (1 <= a <= z_ <= len(times) and every >= 1):
                    raise ValueError(f"Time points must satisfy 1 <= from <= to <= {len(times)} and every >= 1.")
                use_t = times[a - 1:z_:every]
                mode = zmode.get()
                if mode == "plane":
                    zsel = ("plane", max(1, min(n_z, int(zplane.get()))) - 1)
                    ztxt = f"Z{zsel[1] + 1:02d}"
                elif mode == "range":
                    za, zb = int(z0v.get()), int(z1v.get())
                    if not (1 <= za <= zb <= n_z):
                        raise ValueError(f"Z range must satisfy 1 <= from <= to <= {n_z}.")
                    zsel = ("range", za - 1, zb - 1) if (za, zb) != (1, n_z) else ("all",)
                    ztxt = f"MIP_Z{za:02d}-{zb:02d}" if zsel[0] == "range" else "MIP"
                else:
                    zsel, ztxt = ("all",), "MIP"
                rate = float(fps.get())
                if not 0.1 <= rate <= 120:
                    raise ValueError("Frames per second must be between 0.1 and 120.")
                k_follow = int(k_var.get())
                if not 0 <= k_follow <= 5:
                    raise ValueError("Contrast 'follows each frame': the median window must be ±0 to ±5 frames.")
                factor = labels[size_var.get()]
                crop = region if area.get() == "zoom" and region else None
                h, w = size_of(area.get())
                um_a = um_of(area.get())   # µm per frame px
                bar_um = None
                if bar_var.get() and um_a:
                    bar_um = (video_export.nice_bar_um(w * um_a) if bar_len.get().strip() == "auto"
                              else float(bar_len.get()))
                    if not 0 < bar_um <= 0.9 * w * um_a:
                        raise ValueError(f"The scale bar must be shorter than the area ({w * um_a:.0f} µm wide).")
            except (tk.TclError, ValueError, KeyError) as e:
                messagebox.showerror("Save video", str(e) or "Please check the numbers.", parent=top)
                return
            kind = fmt.get()
            if kind == "mp4" and max(h, w) * factor > 4096 and not messagebox.askyesno(
                    "Save video", "Videos wider or taller than 4096 px often do not play (PowerPoint, many players).\n"
                                  "Save at this size anyway?", parent=top):
                return
            focus_note = None
            cs_now = self._clean_now
            if grid is None and vclean.get() and cs_now is not None and cs_now.focus_planes > 0 and zsel == ("all",):
                # 'clean' MIP video = the in-focus planes, like the screen; ONE window for all frames (from the T on screen) so the
                # video does not flicker when the window would move between time points (cq1map session request, user 2026-11-27)
                t_now = times[min(self.t_var.get(), len(times) - 1)]
                self.status_var.set("Video: finding the in-focus planes of the time point on screen ...")
                self.root.update_idletasks()
                got = self._focus_planes(key, t_now, chans, self.index[key][t_now], cs_now.focus_planes)
                if got is not None:
                    za, zb, nzz = got[1]
                    zsel = ("range", za - 1, zb - 1)
                    ztxt = f"MIP_infocus_Z{za:02d}-{zb:02d}"
                    focus_note = (f"clean MIP: in-focus Z {za}-{zb} of {nzz} (fixed for all frames, chosen at T{t_now:04d}, "
                                  f"the time point on screen)")
            if vtone.get() == "default":   # fluorescence channels asinh 50; brightfield keeps its screen tone
                vtones = {c: VIDEO_TONE_DEFAULT for c in chans if c not in self._bf}
                vtones.update({c: t_ for c, t_ in self._tones().items() if c in self._bf and c in chans})
                tone_tag = f"_{VIDEO_TONE_DEFAULT[0]}{VIDEO_TONE_DEFAULT[1]:g}" if any(c not in self._bf for c in chans) else ""
            else:
                vtones = self._tones()
                tone_tag = "_tone" if vtones else ""
            base = re.sub(r"[\s()]+", "_", title).strip("_")
            name =(f"{base}_T{use_t[0]:04d}-{use_t[-1]:04d}_{ztxt}_" + "+".join(f"C{c}" for c in chans)
                    + ("_zoom" if crop else "") + (f"_bar{bar_um:g}um" if bar_um and not lab_var.get() else "")
                    + (f"_follow{k_follow}" if cmode.get() == "follow" else "")
                    + tone_tag + ("_clean" if vclean.get() else "")
                    + ("_smooth" if smooth_text(self._smoothing(), chans) else ""))
            ext = "." + kind
            types = [("MP4 video", "*.mp4")] if kind == "mp4" else [("TIFF time series (Fiji)", "*.tif")]
            out = filedialog.asksaveasfilename(parent=top, defaultextension=ext, initialfile=name + ext,
                                               initialdir=self._export_dir, filetypes=types)
            if not out:
                return
            self._export_dir = os.path.dirname(out)
            scan_job = None
            if grid is None:
                frames, notes = self._video_frames(key, use_t, chans, zsel)
            else:
                frames, notes = self._scan_video_frames(grid, use_t, chans, zsel)
                scan_job = dict(grid=grid, step=step_of(area.get()), t=t_scr, mip=zsel[0] != "plane",
                                zi=zsel[1] if zsel[0] == "plane" else 0)
                notes.add(f"stitched: tile positions measured once, at T{t_scr:04d} (the time point on screen), and used "
                          f"for every frame; step x{scan_job['step']}")
            if focus_note:
                notes.add(focus_note)
            job = dict(out=out, kind=kind, key=key, index=self.index, path=self._loaded_path, frames=frames,
                       notes=notes, chans=chans, colors={c: self.ch_colors[c] for c in chans},
                       ranges=self._ranges(), plow=self.plow_var.get(), phigh=self.phigh_var.get(), crop=crop,
                       factor=factor, smooth=smooth_var.get(), fps=rate, stamp=stamp.get(), um=um_a, um_full=um,
                       scan=scan_job, bar_um=bar_um, bar_label=lab_var.get(), ztxt=ztxt, what=title,
                       follow=cmode.get() == "follow", k=k_follow, tones=vtones, bfs=set(self._bf),
                       clean=self._clean_now if vclean.get() else None, ch_smooth=self._smoothing())
            top.destroy()
            self.status_var.set(f"Saving video {os.path.basename(out)} ...")
            self._export_cancel.clear()
            self._exporting = True
            self.video_btn.configure(text="Cancel video export", command=self._cancel_export)
            threading.Thread(target=self._frozen_for_export()._video_work, args=(job,), daemon=True).start()

        btns = ttk.Frame(frm)
        btns.grid(row=10, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=top.destroy).pack(side="right")
        ttk.Button(btns, text="Save...", style="Accent.TButton", command=do_save).pack(side="right", padx=(0, 6))
        top.bind("<Escape>", lambda e: top.destroy())
        _dark_title_bar(top)
        self._video_save = do_save    # for the smoke test
        self._video_vars = dict(top=top, t_from=t_from, t_to=t_to, zmode=zmode, area=area, size=size_var,
                                sizes=labels, fps=fps, stamp=stamp, bar=bar_var, bar_len=bar_len, fmt=fmt,
                                cmode=cmode, k=k_var, clean=vclean, tone=vtone)
        try:
            top.wait_visibility()
            top.grab_set()
        except tk.TclError:
            pass
        return "break"

    def _video_work(self, job: dict) -> None:
        """Worker thread: read the frames (a few ahead), compose them with ONE contrast per channel, write them."""
        cancel, out = self._export_cancel, job["out"]
        chans, frames, crop = job["chans"], job["frames"], job["crop"]
        say = lambda text: self._results.put(("export", text))  # noqa: E731

        def check():
            if cancel.is_set():
                raise _ExportCancelled()

        follow, k_win = job.get("follow", False), int(job.get("k", 0))
        tones, clean_s = job.get("tones") or {}, job.get("clean")
        vbf = set(job.get("bfs") or ())   # brightfield channels: dim underlay in the merge

        scan = job.get("scan")   # a stitched tile scan: every "plane" of a frame is the mosaic of its tiles
        geo: list = []

        def read_scan(spec):
            sigma, step = job.get("ch_smooth") or {}, scan["step"]
            mosaics = {}
            with ThreadPoolExecutor(max_workers=4) as pool:
                for c, s in spec.items():
                    check()
                    if s is None:
                        continue
                    fields = sorted(s[1])

                    def one(f, c=c, s=s):
                        e = s[1][f]
                        p = self.cache.get(e[1]) if e[0] == "plane" else self.cache.get_mip(e[1])
                        p = tile_scan.downsample(smooth_plane(p, sigma.get(c)), step)
                        if clean_s is not None and CLEAN_PER_TILE:
                            p = clean_planes({c: p}, job["um"], clean_s)[c]
                        return p
                    mosaics[c] = tile_scan.blend(geo[0], dict(zip(fields, pool.map(one, fields))))
            if clean_s is not None and not CLEAN_PER_TILE:
                mosaics = clean_planes(mosaics, job["um"], clean_s)
            if crop is None:
                return mosaics
            y0, y1, x0, x1 = (v // step for v in crop)
            return {c: m[y0:y1, x0:x1] for c, m in mosaics.items()}

        def read(spec):
            if scan is not None:
                return read_scan(spec)
            planes = {}
            for c, s in spec.items():
                check()
                if s is None:
                    continue
                p = self.cache.get(s[1]) if s[0] == "plane" else self.cache.get_mip(s[1])
                p = smooth_plane(p, (job.get("ch_smooth") or {}).get(c))   # before cropping: same values as the screen
                planes[c] = p[crop[0]:crop[1], crop[2]:crop[3]] if crop else p
            if clean_s is not None:   # 'clean' on the video's own pixels (full resolution, before resizing)
                planes = clean_planes(planes, job["um"], clean_s)
            return planes

        def own_range(planes):   # 'follow': this frame's low/high % per channel (same subsample as composite)
            out = {}
            for c, p in planes.items():
                lo, hi = np.percentile(p[::4, ::4], [job["plow"], job["phigh"]])
                out[c] = (float(lo), float(max(hi, lo + 1)))
            return out

        used = []   # per written frame: {channel: (min, max)} -> the .txt
        job["frame_ranges"] = used
        writer = None
        try:
            stamps = None
            if job["stamp"] != "off":
                say("Saving video: reading the time points ...")
                stamps = time_points(job["path"], job["index"], job["key"])
                if stamps[0] is None:
                    job["notes"].add(f"no time stamp: {stamps[2]}")
            if scan is not None:
                say("Saving video: placing the tiles ...")
                geo.append(self._scan_geo_at(scan["grid"], scan["t"], chans, scan["mip"], scan["zi"], scan["step"]))
                check()
            say("Saving video: setting the contrast from the first, middle and last frame ...")
            n = len(frames)
            samples = [read(frames[i][1]) for i in sorted({0, n // 2, n - 1})]
            check()
            shape = next((p.shape for s in samples for p in s.values()), None)
            if shape is None:
                raise ValueError("no image data in the first, middle and last frame")
            ranges = {}
            for c in chans:
                if c in job["ranges"] and not follow:
                    ranges[c] = job["ranges"][c]
                    continue
                data = [s[c][::4, ::4].ravel() for s in samples if c in s]
                lo, hi = np.percentile(np.concatenate(data), [job["plow"], job["phigh"]]) if data else (0, 1)
                ranges[c] = (float(lo), float(max(hi, lo + 1)))   # 'follow': only for channels missing everywhere near
            del samples

            def finish(t, planes, rng):
                stack = [planes[c] if c in planes else np.zeros(shape, np.float32) for c in chans]
                rgb = composite(stack, [job["colors"][c] for c in chans], job["plow"], job["phigh"], as_uint8=True,
                                ranges=[rng[c] for c in chans], tones=[tones.get(c) for c in chans],
                                underlay=[c in vbf for c in chans])
                text = self._stamp_text(stamps, t, job["stamp"]) if stamps else ""
                return video_export.prepare_frame(rgb, job["factor"], job["smooth"], job["um"], text, job["bar_um"],
                                                  job["bar_label"])

            size = video_export.prepare_frame(np.zeros(shape + (3,), np.uint8), job["factor"], job["smooth"],
                                              job["um"], "", None).shape[:2]
            started = time.time()

            def smoothed(i, own):
                """'follow': per channel the median of the frames' own min and max over frames i-k .. i+k."""
                out = {}
                for c in chans:
                    win = [own[j][c] for j in range(max(0, i - k_win), min(n, i + k_win + 1)) if c in own.get(j, {})]
                    if not win:
                        out[c] = ranges[c]
                        continue
                    lo = float(np.median([r[0] for r in win]))
                    out[c] = (lo, float(max(np.median([r[1] for r in win]), lo + 1)))
                return out

            def stream():
                # frames are read up to 6 ahead (and in 'follow' up to k ahead, to know the window's later frames)
                with ThreadPoolExecutor(max_workers=2 if scan is not None else 4) as ex:
                    futs, done, own = {}, {}, {}
                    nxt = 0
                    try:
                        for i in range(n):
                            need = min(n - 1, i + (k_win if follow else 0))
                            while nxt < n and nxt <= max(need, i + 5):
                                futs[nxt] = ex.submit(read, frames[nxt][1])
                                nxt += 1
                            for j in range(i, need + 1):
                                if j not in done:
                                    done[j] = futs.pop(j).result()
                                    check()
                                    if follow:
                                        own[j] = own_range(done[j])
                            planes = done.pop(i)
                            rng = smoothed(i, own) if follow else ranges
                            own.pop(i - k_win - 1, None)
                            used.append(dict(rng))
                            yield finish(frames[i][0], planes, rng)
                            left = (time.time() - started) / (i + 1) * (n - i - 1)
                            say(f"Saving video: frame {i + 1}/{n} (about {left:.0f} s left; 'Cancel video export' "
                                f"stops it)")
                    finally:
                        for fut in futs.values():
                            fut.cancel()

            step_s = None
            if stamps and stamps[0] and n > 1:
                step_s = float(np.median(np.diff([stamps[0][t] for t, _s in frames])))
            area = (f"x {crop[2]}-{crop[3]}, y {crop[0]}-{crop[1]} px (zoomed area)" if crop else "whole image")
            out_um = job["um"] / job["factor"] if job["um"] else None
            if follow:
                ctxt = (f" | contrast FOLLOWS each frame: low {job['plow']:g} % / high {job['phigh']:g} % per frame, median "
                        f"over ±{k_win} frames (brightness NOT comparable between frames; min/max per frame in the table)")
            else:
                ctxt = " | contrast fixed " + ", ".join(f"C{c} {ranges[c][0]:.0f}-{ranges[c][1]:.0f}" for c in chans)
            tt = tone_text(tones, chans)
            ctxt += (f" | {tt} (non-linear, applied after min/max)" if tt else "")
            if smooth_text(job.get("ch_smooth"), chans):
                ctxt += f" | {smooth_text(job.get('ch_smooth'), chans)}, display only"
            if clean_s is not None:
                ctxt += " | " + clean_legend(clean_s, bool(job["um"]), bool(tt))
            if any(c in vbf for c in chans) and any(c not in vbf for c in chans):
                ctxt += (f" | brightfield {'+'.join(f'C{c}' for c in chans if c in vbf)} as dim grey underlay "
                         f"({BF_UNDERLAY:g} of its range)")
            note = (f"{job['path']} | {job['what']} | {job['ztxt']} | " + "+".join(f"C{c}" for c in chans)
                    + ctxt + f" | {area} | x{job['factor']:g} {'smooth' if job['smooth'] else 'sharp'}")
            if job["kind"] == "mp4":
                writer = video_export.Mp4Writer(out, size[1], size[0], job["fps"], note)
                for frame in stream():
                    writer.write(frame)
                check()
                say("Saving video: finishing the MP4 ...")
                writer.close()
                writer = None
            else:
                video_export.write_tiff_series(out, stream(), n, size, out_um, step_s, job["fps"], note)
            self._write_video_notes(out, job, note, stamps, size, out_um)
            extra = f"   |   ⚠ {'; '.join(sorted(job['notes']))}" if job["notes"] else ""
            say(f"Saved video: {out}  ({n} frames, {size[1]} x {size[0]} px, {job['fps']:g} fps"
                + (f", scale bar {job['bar_um']:g} µm" if job["bar_um"] else "") + f")  + .txt with the details{extra}")
        except _ExportCancelled:
            say("Video export cancelled (nothing written).")
        except MemoryError:
            self._results.put(("error", "Video export failed: out of memory. Choose a smaller size or area."))
        except Exception as e:
            self._results.put(("error", f"Video export failed: {e}"))
        finally:
            if writer is not None:
                writer.abort()
            self._results.put(("export_done",))

    def _write_video_notes(self, out: str, job: dict, note: str, stamps, size, out_um) -> None:
        """`<video>.txt` beside the video: source, settings and every frame's time and first source file per channel."""
        lines = [f"video: {out}", f"source folder: {job['path']}", note,
                 f"size {size[1]} x {size[0]} px, {job['fps']:g} frames/s"
                 + (f", {out_um:.5g} µm/px (source {job.get('um_full', job['um']):.5g})" if out_um else ""),
                 f"scale bar: {job['bar_um']:g} µm" if job["bar_um"] else "scale bar: none",
                 f"time stamp: {job['stamp']}" + (f" (source: {stamps[2]})" if stamps else "")]
        lines += [f"note: {x}" for x in sorted(job["notes"])]
        rngs = job.get("frame_ranges") or []
        lines += ["", "frame\tT\telapsed_s\tacquired\tstamp\t"
                  + "\t".join(f"file_C{c}" for c in job["chans"])
                  + "".join(f"\tmin_C{c}\tmax_C{c}" for c in job["chans"])]
        for i, (t, spec) in enumerate(job["frames"], start=1):
            el = stamps[0][t] if stamps and stamps[0] else ""
            clock = stamps[1][t].isoformat(sep=" ") if stamps and stamps[1] else ""
            text = self._stamp_text(stamps, t, job["stamp"]) if stamps else ""
            files = []
            for c in job["chans"]:
                s = spec.get(c)
                if s is not None and s[0] == "tiles":   # stitched: the file of the first tile
                    s = s[1][min(s[1])]
                ref = None if s is None else (s[1] if s[0] == "plane" else s[1][0])
                files.append("" if ref is None else ref if isinstance(ref, str) else f"{ref[0]} [page {ref[1]}]")
            r = rngs[i - 1] if i - 1 < len(rngs) else {}
            mm = [f"{r[c][j]:.6g}" if c in r else "" for c in job["chans"] for j in (0, 1)]
            lines.append("\t".join([str(i), str(t), f"{el:g}" if el != "" else "", clock, text] + files + mm))
        with open(os.path.splitext(out)[0] + ".txt", "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def _confirm_marks(self, action: str) -> bool:
        """True if it is fine to drop the current marks (and the ones kept aside from another source of this run):
        none, already saved, saved now, or the user discards them."""
        cur = len(self.marks) if (self.marks and self.marks != self._saved_marks) else 0
        parked = sum(len(p["marks"]) for p in self._parked.values() if not p["saved"])
        if not cur and not parked:
            return True
        ans = messagebox.askyesnocancel(
            "Unsaved marks", f"You have {cur + parked} mark(s) that are not saved"
                             + (f" ({parked} of them from the other source of this run)" if parked else "") + ".\n\n"
                             f"Save them before {action}?\n\n"
                             f"Yes = save to a CSV first   ·   No = discard them   ·   Cancel = go back")
        if ans is None:
            return False
        return self._save_marks() if ans else True

    def _on_close(self) -> None:
        if (self._confirm_marks("closing") and self._confirm_crops("closing")
                and self._confirm_frames("closing")):
            self._export_cancel.set()
            self._walk_stop.set()
            self._ra_token = None
            self.root.destroy()

    # ---- montage frames (added 2026-11-27) ----
    # k keeps the view on screen for a montage (again on the same field, T and Z / MIP: removes it). A frame records the
    # zoomed area, the channels, their colours and the min / max each was shown with; "Save montage..." writes the CSV
    # (montage_frames.py). Marks and crop boxes are separate lists and stay as they are.
    def _shown_frame_id(self) -> Optional[tuple]:
        s = self._shown
        return None if s is None else (s["key"][0], s["key"][1], s["t"], s["z"])

    def _frame_of_shown(self) -> dict:
        s = self._shown
        key, chans = s["key"], s["chans"]
        full_h, full_w, _step = self._crop_geom
        region = self._view_region()
        y0, y1, x0, x1 = region if region else (0, full_h, 0, full_w)
        locked = all(s["ranges"].get(c) is not None for c in chans)
        ranges = {}
        for c in chans:                    # the min / max this channel is on screen with (same rule as composite)
            fixed = s["ranges"].get(c)
            lo, hi = fixed if fixed is not None else np.percentile(s["planes"][c][::4, ::4], [s["plow"], s["phigh"]])
            ranges[c] = (float(lo), float(hi))
        files = {c: [r if isinstance(r, str) else (r[0], r[1]) for r in refs] for c, refs in s["files"].items()}
        notes = [f"C{c} blank (only {n} z)" for c, n in sorted(s["short"].items())]
        bf_in = [c for c in s.get("bf", []) if c in chans]
        if bf_in and len(bf_in) < len(chans):   # same rule as composite(underlay=)
            notes.append("brightfield " + "+".join(f"C{c}" for c in bf_in) + f" drawn as dim grey underlay ({BF_UNDERLAY:g} x its range)")
        if s["ranges"] and not locked:
            notes.append("locked min/max only for " + "+".join(f"C{c}" for c in chans if c in s["ranges"]))
        self._frames_picked += 1
        return dict(dataset=self._loaded_path or self.path_var.get(), well=key[0], field=key[1], t=s["t"], z=s["z"],
                    n_z=s["n_z"], y0=y0, x0=x0, h=y1 - y0, w=x1 - x0, zoomed=bool(region),
                    um=self.voxel[2] if self.voxel else None, channels=list(chans),
                    names=[str(self.ch_names.get(c, "")) for c in chans], colors=list(s["colors"]), locked=locked,
                    ranges=ranges, plow=s["plow"], phigh=s["phigh"], files=files, tones=dict(s.get("tones", {})),
                    smooth=dict(s.get("smooth", {})),
                    stack=self.sources.get((key[0], key[1]), ""), note="; ".join(notes), order=self._frames_picked)

    def _toggle_frame(self) -> str:
        if self._compare_shown:
            return self._not_in_compare("Montage frames")
        if self._partial:
            self.status_var.set("Still loading channels: keep the picture for the montage once all of them are there.")
            return "break"
        if self._shown is None or self._crop_geom is None or self._im is None:
            self.status_var.set("Montage frames are picked on a single image (not in the channels, all-images or "
                                "stitched tile-scan view; Stacks\\ mosaics are single images).")
            return "break"
        if not self._picture_is_asked():
            return "break"
        ident = self._shown_frame_id()
        kept = [f for f in self.frames if montage_frames.identity(f) == ident]
        what = (f"{self._key_text(ident[0], ident[1])} T{ident[2]:04d} "
                f"{'MIP' if ident[3] == 0 else 'Z' + str(ident[3])}")
        if kept:
            self.frames.remove(kept[0])
            msg = f"Removed from the montage: {what} ({len(self.frames)} frame(s) left)."
        else:
            f = self._frame_of_shown()
            self.frames.append(f)
            warn = montage_frames.warnings(self.frames)
            msg = (f"Kept for the montage: {what}, {'zoomed area' if f['zoomed'] else 'whole image'} "
                   f"{f['w']} x {f['h']} px ({len(self.frames)} frame(s))."
                   + (f"   ⚠ {'; '.join(warn)}" if warn else "")
                   + ("   Press a (lock the contrast) before picking." if not f["locked"] else ""))
        self._draw_frames()
        self.canvas.draw_idle()
        self.status_var.set(msg)
        return "break"

    def _undo_frame(self) -> str:
        if self.frames:
            f = max(self.frames, key=lambda x: x["order"])
            self.frames.remove(f)
            self._draw_frames()
            self.canvas.draw_idle()
            self.status_var.set(f"Removed the last montage frame: {self._key_text(f['well'], f['field'])} "
                                f"T{f['t']:04d} ({len(self.frames)} left).")
        return "break"

    def _frame_label_update(self) -> None:
        if not self.frames:
            self.frame_label.configure(text="no montage frames")
            return
        here = sum(1 for f in self.frames if (f["well"], f["field"]) == self._current_key())
        self.frame_label.configure(text=f"{len(self.frames)} frame(s), {here} of this image"
                                        + ("" if self.frames != self._saved_frames else " (saved)"))

    def _draw_frames(self) -> None:
        """Badge "MONTAGE M2 of 5" (top right) on a kept view, and the outline of its area if it is not the whole
        image."""
        for a in self._frame_artists:
            try:
                a.remove()
            except Exception:
                pass
        self._frame_artists = []
        self._frame_label_update()
        ident = self._shown_frame_id()
        if ident is None or self._im is None or self._crop_geom is None:
            return
        order = montage_frames.ordered(self.frames)
        hit = next(((i, f) for i, f in enumerate(order, 1) if montage_frames.identity(f) == ident), None)
        if hit is None:
            return
        i, f = hit
        col = "#7ee787"
        xl, yl = self.ax.get_xlim(), self.ax.get_ylim()   # adding artists must not move the zoom
        full_h, full_w, step = self._crop_geom
        self._frame_artists.append(self.ax.text(
            0.988, 0.985, f"MONTAGE M{i} of {len(order)}", transform=self.ax.transAxes, ha="right", va="top",
            color=col, fontsize=10, bbox=dict(boxstyle="round,pad=0.4", facecolor=T["image_bg"], alpha=0.7,
                                              edgecolor=col, linewidth=1)))
        if (f["w"], f["h"]) != (full_w, full_h):
            from matplotlib.patches import Rectangle
            self._frame_artists.append(self.ax.add_patch(Rectangle(
                (f["x0"] / step - 0.5, f["y0"] / step - 0.5), f["w"] / step, f["h"] / step, fill=False,
                edgecolor=col, linestyle=":", linewidth=1.5)))
        self.ax.set_xlim(xl)
        self.ax.set_ylim(yl)

    def _confirm_frames(self, action: str) -> bool:
        """True if it is fine to drop the montage frames: none, already saved, saved now, or the user discards them."""
        if not self.frames or self.frames == self._saved_frames:
            return True
        ans = messagebox.askyesnocancel(
            "Unsaved montage frames", f"You have {len(self.frames)} montage frame(s) that are not saved.\n\n"
                                      f"Save them before {action}?\n\n"
                                      f"Yes = save to a CSV first   ·   No = discard them   ·   Cancel = go back")
        if ans is None:
            return False
        return self._save_montage() if ans else True

    def _save_montage(self) -> bool:
        """Write the montage CSV (panel order: field, time, Z); True if written."""
        if not self.frames:
            messagebox.showinfo("No montage frames", "Nothing kept yet (press k on the view you want).")
            return False
        warn = montage_frames.warnings(self.frames)
        if warn and not messagebox.askyesno(
                "Montage frames", "These frames are not directly comparable:\n\n- " + "\n- ".join(warn)
                                  + "\n\nSave anyway? (the warning is written into the CSV)"):
            return False
        out = filedialog.asksaveasfilename(
            defaultextension=".csv", initialfile=f"montage_frames_{time.strftime('%Y-%m-%d_%H%M')}.csv",
            initialdir=self._loaded_path or self.path_var.get() or None, filetypes=[("CSV", "*.csv")])
        if not out:
            return False
        times = {}
        for f in self.frames:
            key = (f["well"], f["field"])
            if key in times:
                continue
            info = self._times_info.get(key)
            if not isinstance(info, tuple):     # not read yet for the on-screen stamp
                self.status_var.set("Saving montage frames: reading the time stamps ...")
                self.root.update_idletasks()
                try:
                    info = time_points(self._loaded_path, self.index, key)
                except Exception as e:
                    info = (None, None, f"times could not be read: {e}")
                self._times_info[key] = info
            times[key] = info
        try:
            n = montage_frames.write_csv(out, self.frames, times)
        except OSError as e:
            messagebox.showerror("Montage frames", f"Could not write\n{out}\n\n{e}")
            return False
        self._saved_frames = [dict(f) for f in self.frames]
        self._frame_label_update()
        self.status_var.set(f"Saved {n} montage frame(s) to {out}")
        messagebox.showinfo("Saved", f"Saved {n} montage frame(s) to\n{out}\n\n"
                                     "Panels M1, M2 ... are in the order field, time, Z.")
        return True

    # ---- crop picker (added 2026-11-08) ----
    # Crop mode (key c): a left click on the single image puts a box of "box px" full-resolution pixels centred on the click
    # (kept inside the plane); a click inside a box removes it. Boxes are for the field and T on screen, take every Z plane,
    # and have a kind: positive (structure inside) or empty (none). They are a list of their own and "Save crops..." writes
    # their own CSV, so the marks (field + T + Z / MIP) and the marks CSV stay exactly as they were.
    def _crop_active(self) -> bool:
        return (bool(self.crop_var.get()) and self.view_var.get() == "single" and not self.overview_var.get()
                and self._crop_geom is not None and self._im is not None)

    def _toggle_crop_mode(self) -> str:
        self.crop_var.set(not self.crop_var.get())
        self._on_crop_mode()
        return "break"

    def _on_crop_mode(self) -> None:
        on = bool(self.crop_var.get())
        if on:
            self._leave_compare(render=True)
        if on and self.view_var.get() != "single":
            self._set_view("single")
        self.canvas.get_tk_widget().configure(cursor="crosshair" if on else "")
        self._clear_crop_preview()
        self._draw_crops()
        self.canvas.draw_idle()
        if on:
            self.status_var.set("CROP MODE: click = put a box, click inside a box = remove it, u = undo last, "
                                "c = leave. Boxes belong to the field and T on screen and take all Z planes.")

    def _crop_um_per_px(self) -> Optional[float]:
        """Pixel size (µm) of the image / folder on screen, None = unknown."""
        v = self.voxel
        return float(v[2]) if v and v[2] else None

    def _crop_size(self) -> int:
        """Box side in full-resolution pixels: the µm value / pixel size; the px value where the pixel size is unknown."""
        um = self._crop_um_per_px()
        try:
            if um:
                side = float(self.crop_um.get().strip().replace(",", "."))
                if not side > 0:
                    raise ValueError("box side must be above 0")
                return max(16, int(round(side / um)))
            return max(16, int(self.crop_px.get()))
        except (tk.TclError, ValueError, OverflowError):
            return max(16, int(round(CROP_UM_DEFAULT / um))) if um else 512

    def _crop_size_widgets(self) -> None:
        """The box field in µm when the pixel size is known (with the side in px under it), in px for an image whose pixel
        size is unknown; says when the box is larger than the image."""
        if getattr(self, "crop_px_label", None) is None:
            return
        um = self._crop_um_per_px()
        if um or self._crop_geom is not None:   # nothing on screen and no pixel size yet: leave the field as it is
            mode = "um" if um else "px"
            if mode != self._crop_mode:
                self._crop_mode = mode
                if um:
                    self.crop_spin.configure(textvariable=self.crop_um, from_=5, to=2000, increment=5)
                else:
                    self.crop_spin.configure(textvariable=self.crop_px, from_=64, to=4096, increment=64)
                self.crop_unit.configure(text=mode.replace("um", "µm"))
        text = ""
        if um:
            text = f"= {self._crop_size()} px"
        elif self._crop_geom is not None:
            text = "pixel size unknown"
        if self._crop_geom is not None and self._crop_size() > min(self._crop_geom[:2]):
            text += f"; image is {min(self._crop_geom[:2])} px: whole side"
        self.crop_px_label.configure(text=text)

    def _crop_box(self, xd: float, yd: float) -> Tuple[int, int, int]:
        """(y0, x0, size) in full-resolution pixels of the box centred on display position (xd, yd), kept inside the plane.
        A display pixel i covers the full-resolution pixels [i * step, (i + 1) * step)."""
        h, w, step = self._crop_geom
        size = min(self._crop_size(), h, w)
        x0 = int(round((xd + 0.5) * step - size / 2))
        y0 = int(round((yd + 0.5) * step - size / 2))
        return min(max(y0, 0), h - size), min(max(x0, 0), w - size), size

    def _crops_here(self) -> List[dict]:
        key = self._current_key()
        if key is None or key not in self.index:
            return []
        t = self._times(key)[self.t_var.get()]
        return [c for c in self.crops if (c["well"], c["field"], c["t"]) == (key[0], key[1], t)]

    def _crop_click(self, event) -> None:
        if not self._picture_is_asked():
            return
        h, w, step = self._crop_geom
        px, py = (event.xdata + 0.5) * step, (event.ydata + 0.5) * step     # click in full-resolution pixels
        for c in self._crops_here():
            if c["x0"] <= px < c["x0"] + c["size"] and c["y0"] <= py < c["y0"] + c["size"]:
                self.crops.remove(c)
                self.status_var.set(f"Removed a {c['kind']} box ({len(self.crops)} left).")
                break
        else:
            key = self._current_key()
            t = self._times(key)[self.t_var.get()]
            cdict = self.index[key][t]
            chans = [c for c in self.channels if self.ch_vars[c].get() and c in cdict]
            y0, x0, size = self._crop_box(event.xdata, event.ydata)
            n_z = max((len(cdict[c]) for c in chans), default=1)
            # folder, pixel size and file are those of the picture the box was drawn on, not of the moment of saving
            self.crops.append(dict(well=key[0], field=key[1], t=t, y0=y0, x0=x0, size=size, kind=self.crop_kind.get(),
                                   n_z=n_z, chans="+".join(f"C{c}" for c in chans), ds=self._loaded_path,
                                   um=self._crop_um_per_px(), file=self.sources.get((key[0], key[1]), "")))
            um = f" = {size * self.voxel[2]:.0f} um" if self.voxel else ""
            if size < self._crop_size():
                um += f"; CUT to the image side, {self._crop_size()} px asked"
            self.status_var.set(f"{self.crop_kind.get()} box {len(self.crops)}: y {y0}:{y0 + size}, x {x0}:{x0 + size} "
                                f"({size} px{um}), all {n_z} Z planes."
                                + ("  WARNING: raw tile, these are coordinates of this tile, not of a stitched stack "
                                   "(open Stacks\\ for those)" if self.mode == "raw" else ""))
        self._clear_crop_preview()
        self._draw_crops()
        self.canvas.draw_idle()

    def _undo_crop(self) -> str:
        if self.crops:
            c = self.crops.pop()
            self.status_var.set(f"Removed the last box ({c['kind']}); {len(self.crops)} left.")
            self._draw_crops()
            self.canvas.draw_idle()
        return "break"

    def _clear_crop_preview(self) -> None:
        if self._crop_prev is not None:
            try:
                self._crop_prev.remove()
            except Exception:
                pass
            self._crop_prev = None

    def _crop_motion(self, e) -> None:
        """Dashed preview box that follows the mouse in crop mode (so the box can be judged against the structure)."""
        if not self._crop_active() or self._pan_moved or e.inaxes is not self.ax or e.xdata is None or e.ydata is None:
            if self._crop_prev is not None:
                self._clear_crop_preview()
                self.canvas.draw_idle()
            return
        now = time.monotonic()
        if now - self._crop_t < 0.03:   # at most ~30 redraws a second
            return
        self._crop_t = now
        from matplotlib.patches import Rectangle
        y0, x0, size = self._crop_box(e.xdata, e.ydata)
        step = self._crop_geom[2]
        xy, wh = (x0 / step - 0.5, y0 / step - 0.5), size / step
        if self._crop_prev is None:
            xl, yl = self.ax.get_xlim(), self.ax.get_ylim()
            self._crop_prev = self.ax.add_patch(Rectangle(xy, wh, wh, fill=False, edgecolor="white", linestyle="--",
                                                          linewidth=1.2))
            self.ax.set_xlim(xl)
            self.ax.set_ylim(yl)
        else:
            self._crop_prev.set_xy(xy)
            self._crop_prev.set_width(wh)
            self._crop_prev.set_height(wh)
        self.canvas.draw_idle()

    def _crop_name(self, c: dict) -> str:
        same = [x for x in self.crops if x["kind"] == c["kind"]]
        return ("P" if c["kind"] == "positive" else "E") + str(next(i for i, x in enumerate(same, 1) if x is c))

    def _crop_label_update(self) -> None:
        n_pos = sum(1 for c in self.crops if c["kind"] == "positive")
        n_emp = len(self.crops) - n_pos
        here = len(self._crops_here()) if self.keys else 0
        self.crop_label.configure(text=(f"{n_pos} positive, {n_emp} empty ({here} on this image)" if self.crops
                                        else "no crops picked"))

    def _draw_crops(self) -> None:
        """Boxes of the field and T on screen, named P1, P2 ... (positive) and E1 ... (empty) in the order they were put."""
        for a in self._crop_artists:
            try:
                a.remove()
            except Exception:
                pass
        self._crop_artists = []
        self._crop_label_update()
        geom = self._crop_geom
        if geom is None or self._im is None or self.view_var.get() != "single" or self.overview_var.get():
            return
        from matplotlib.patches import Rectangle
        step = geom[2]
        xl, yl = self.ax.get_xlim(), self.ax.get_ylim()   # adding artists must not move the zoom
        for c in self._crops_here():
            col = T["mark"] if c["kind"] == "positive" else T["accent"]
            x, y, s = c["x0"] / step - 0.5, c["y0"] / step - 0.5, c["size"] / step
            self._crop_artists.append(self.ax.add_patch(Rectangle((x, y), s, s, fill=False, edgecolor=col, linewidth=2)))
            self._crop_artists.append(self.ax.text(x + s * 0.02, y + s * 0.02, self._crop_name(c), color=col, fontsize=10,
                                                   va="top", ha="left",
                                                   bbox=dict(boxstyle="round,pad=0.2", facecolor=T["image_bg"], alpha=0.65,
                                                             edgecolor="none")))
        self.ax.set_xlim(xl)
        self.ax.set_ylim(yl)

    # ---- where the marks / crops CSVs were saved last (2026-11-29) ----
    def _save_start_dir(self) -> Optional[str]:
        """Folder in which "Save crops..." and "Save marks..." open: that of the last such save (also from an earlier
        session); if there is none yet or it cannot be reached, the loaded folder."""
        try:
            with open(SAVE_FOLDER_FILE, "r", encoding="utf-8") as fh:
                last = fh.read().strip()
        except (OSError, UnicodeError):
            last = ""
        if last and os.path.isdir(last):
            return last
        return self._loaded_path or self.path_var.get() or None

    def _remember_save_dir(self, out: str) -> None:
        """Note the folder of a CSV that has just been written. Failing to note it never fails the save."""
        try:
            os.makedirs(os.path.dirname(SAVE_FOLDER_FILE), exist_ok=True)
            with open(SAVE_FOLDER_FILE, "w", encoding="utf-8") as fh:
                fh.write(os.path.dirname(os.path.abspath(out)))
        except OSError:
            pass

    def _confirm_crops(self, action: str) -> bool:
        """True if it is fine to drop the crop boxes: none, already saved, saved now, or the user discards them."""
        if not self.crops or self.crops == self._saved_crops:
            return True
        ans = messagebox.askyesnocancel(
            "Unsaved crops", f"You have {len(self.crops)} crop box(es) that are not saved.\n\n"
                             f"Save them before {action}?\n\n"
                             f"Yes = save to a CSV first   ·   No = discard them   ·   Cancel = go back")
        if ans is None:
            return False
        return self._save_crops() if ans else True

    def _save_crops(self) -> bool:
        """Write the crop CSV; True if written. crop_arg is the `--crop` text of the SAM 2 tracing tool (0-based, end
        exclusive, z0:z1,y0:y1,x0:x1)."""
        if not self.crops:
            messagebox.showinfo("No crops", "Nothing picked yet (press c, then click on the image).")
            return False
        # date + time in the name (user 2026-11-08): picks are not reloaded at the next start, so accepting a fixed name would replace earlier picks
        out = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"crop_picks_{time.strftime('%Y-%m-%d_%H%M')}.csv",
                                           initialdir=self._save_start_dir(), filetypes=[("CSV", "*.csv")])
        if not out:
            return False
        with open(out, "w", newline="", encoding="utf-8") as fh:
            wr = csv.writer(fh)
            wr.writerow(["dataset", "well", "field", "timepoint", "kind", "name", "y0", "x0", "size_px", "size_um",
                         "z0", "z1", "file", "shown_channels", "crop_arg"])
            for c in self.crops:
                s, um = c["size"], c["um"]
                wr.writerow([c["ds"], c["well"], c["field"], c["t"], c["kind"],
                             self._crop_name(c), c["y0"], c["x0"], s, f"{s * um:.1f}" if um else "", 0, c["n_z"],
                             c["file"], c["chans"],
                             f"0:{c['n_z']},{c['y0']}:{c['y0'] + s},{c['x0']}:{c['x0'] + s}"])
        self._saved_crops = [dict(c) for c in self.crops]
        self._remember_save_dir(out)
        messagebox.showinfo("Saved", f"Saved {len(self.crops)} crop box(es) to\n{out}\n\n"
                                     "crop_arg is the --crop text for the SAM 2 tracing tool (its --channel counts from 0).")
        return True

    def _save_marks(self) -> bool:
        """Write the marks CSV; True if written. Includes marks kept aside from another source of the same run (their
        own folder in the `dataset` column)."""
        n_parked = sum(len(p["marks"]) for p in self._parked.values())
        if not self.marks and not n_parked:
            messagebox.showinfo("No marks", "Nothing marked yet (press m on a field).")
            return False
        out = filedialog.asksaveasfilename(defaultextension=".csv", initialfile="marked_fields.csv",
                                           initialdir=self._save_start_dir(), filetypes=[("CSV", "*.csv")])
        if not out:
            return False
        order = lambda kv: (kv[0][1], kv[0][0], kv[0][2], kv[0][3])  # noqa: E731
        with open(out, "w", newline="", encoding="utf-8") as fh:
            wr = csv.writer(fh)
            wr.writerow(["dataset", "well", "field", "timepoint", "z", "view", "file"])
            groups = [(self._loaded_path or self.path_var.get(), self.marks, self.sources)] + \
                     [(p, d["marks"], d["sources"]) for p, d in self._parked.items()]
            for ds_path, marks, sources in groups:
                for (w, f, t, z), view in sorted(marks.items(), key=order):
                    wr.writerow([ds_path, w, f, t, z if z else "MIP", view, sources.get((w, f), "")])
        self._saved_marks = dict(self.marks)
        for d in self._parked.values():
            d["saved"] = True
        self._remember_save_dir(out)
        fields = sorted({k[1] for k in self.marks})
        wells = sorted({k[0] for k in self.marks})
        extra = f"\n(+ {n_parked} kept aside from the other source of this run)" if n_parked else ""
        messagebox.showinfo("Saved", f"Saved {len(self.marks) + n_parked} mark(s) to\n{out}{extra}\n\n"
                                     f'For jobs_ome.json:\n"fields": {fields},\n"only_wells": {wells}')
        return True


def main() -> None:
    StackBrowser.remember_recent = True   # only the real program writes the recent-folders list, not tests or scripts
    root = tk.Tk()
    StackBrowser(root, sys.argv[1] if len(sys.argv) > 1 else "")
    root.mainloop()


if __name__ == "__main__":
    main()
