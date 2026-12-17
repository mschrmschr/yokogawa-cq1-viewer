# file: browse_extras.py
"""Small additions to the Stack Browser (2026-12-07, user chose "visible buttons"): recent folders, go to field, copy path,
show in Explorer, load marks, and the histogram with draggable min / max. Everything here is independent of the window's
internals except `Histogram`, which gets its numbers handed in."""
from __future__ import annotations

import csv
import os
import re
import subprocess
import tkinter as tk
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

RECENT_FILE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "CQ1_StackBrowser", "recent_folders.txt")
RECENT_N = 10


def read_recent() -> List[str]:
    """Folders opened before, newest first (the ones that no longer exist stay listed: a server may be off for a while)."""
    try:
        with open(RECENT_FILE, encoding="utf-8") as fh:
            return [ln.strip() for ln in fh if ln.strip()][:RECENT_N]
    except OSError:
        return []


def add_recent(folder: str) -> None:
    """Put `folder` at the top. Failing to write the list never fails anything else."""
    folder = os.path.normpath(folder)
    keep = [p for p in read_recent() if os.path.normcase(p) != os.path.normcase(folder)]
    try:
        os.makedirs(os.path.dirname(RECENT_FILE), exist_ok=True)
        with open(RECENT_FILE, "w", encoding="utf-8") as fh:
            fh.write("\n".join([folder] + keep[:RECENT_N - 1]) + "\n")
    except OSError:
        pass


def parse_goto(text: str) -> Optional[Tuple[Optional[int], int]]:
    """'12', 'F12' or 'W2 F12' (also '2/12') -> (well or None = the shown one, field); None = not understood."""
    s = text.strip().lower()
    m = re.fullmatch(r"(?:f\s*)?0*(\d+)", s)
    if m:
        return None, int(m.group(1))
    m = re.fullmatch(r"(?:w\s*)?0*(\d+)(?:\s*[/,]\s*|\s+)(?:f\s*)?0*(\d+)", s) or re.fullmatch(r"w\s*0*(\d+)\s*f\s*0*(\d+)", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def read_marks_csv(path: str, folder: str, index: dict):
    """A marks CSV written by 'Save marks...' -> (marks {(well, field, t, z): view}, rows of other folders {folder: n},
    number of rows of this folder whose image is not in `index`). z 'MIP' = 0. Raises ValueError on another kind of CSV."""
    norm = lambda p: os.path.normcase(os.path.normpath(p))  # noqa: E731
    marks, other, missing = {}, {}, 0
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        need = {"dataset", "well", "field", "timepoint", "z", "view"}
        if not rd.fieldnames or not need <= set(rd.fieldnames):
            raise ValueError("not a marks file: it needs the columns " + ", ".join(sorted(need)))
        for row in rd:
            if norm(row["dataset"]) != norm(folder):
                other[row["dataset"]] = other.get(row["dataset"], 0) + 1
                continue
            w, f, t = int(row["well"]), int(row["field"]), int(row["timepoint"])
            z = 0 if row["z"].strip().upper() == "MIP" else int(row["z"])
            if t not in index.get((w, f), {}):
                missing += 1
                continue
            marks[(w, f, t, z)] = row["view"] or "field"
    return marks, other, missing


def image_ref_text(run: str, ref, well: int, field: int, t: int, z: Optional[int], c: int, n_z: int,
                   well_id: str = "") -> Tuple[str, str]:
    """(file path, text for the clipboard): full path of the file on screen plus run / well / field / T / Z / channel.
    `ref` = a plane file path or (stack file, page); z None = MIP."""
    path, page = (ref, None) if isinstance(ref, str) else (ref[0], ref[1])
    path = os.path.abspath(path)
    where = f"Z{z:03d}" if z is not None else f"MIP of {n_z} planes (path = first plane)"
    both = f"W{well:04d}" + (f" (well {well_id})" if well_id else "")
    text = (f"{path}\nrun {run}, {both}, F{field:04d}, T{t:04d}, {where}, C{c}"
            + (f", page {page}" if page is not None else ""))
    return path, text


def show_in_explorer(path: str) -> None:
    """Explorer window on the file's folder with the file selected."""
    subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')


def channel_range(plane: np.ndarray, plow: float, phigh: float) -> Tuple[float, float]:
    """The (min, max) the picture uses for a channel that is not locked (same subsample and percentiles as composite)."""
    lo, hi = np.percentile(plane[::4, ::4], [plow, phigh])
    return float(lo), float(hi)


class Histogram:
    """One strip per shown channel: pixel counts (log height) with two lines, min and max of the contrast. Dragging a line
    calls `on_change(channel, lo, hi, final)`. Plain tk.Canvas: cheap to redraw and takes whatever height is left."""

    MAX_STRIP = 70
    BINS = 128

    def __init__(self, parent, theme: dict, on_change: Callable):
        self.T, self.on_change = theme, on_change
        self.cv = tk.Canvas(parent, width=10, height=1, bg=theme["panel"], highlightthickness=1,
                            highlightbackground=theme["border"])
        self.data: List[dict] = []   # per strip: c, color, counts, xmax, lo, hi, name
        self._drag = None            # (strip number, "lo" | "hi")
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<Button-1>", self._press)
        self.cv.bind("<B1-Motion>", self._motion)
        self.cv.bind("<ButtonRelease-1>", self._release)

    def set(self, items: list) -> None:
        """items: [(channel, name, colour, plane, lo, hi)] of the shown channels. Ignored while a line is being dragged."""
        if self._drag is not None:
            return
        data = []
        for c, name, color, plane, lo, hi in items:
            sub = plane[::4, ::4]
            # axis from the darkest pixel (the camera offset is about 100 counts, an axis from 0 would be half empty) to well
            # above the bright tail and the max line
            low = float(min(sub.min(), lo))
            top = float(max(np.percentile(sub, 99.8), hi))
            top += max(1.0, 0.5 * (top - low))
            low = max(0.0, low - 0.03 * (top - low))
            counts = np.histogram(np.minimum(sub, top), bins=self.BINS, range=(low, top))[0]
            data.append(dict(c=c, name=name, color=color, counts=np.log1p(counts), xmin=low, xmax=top, lo=float(lo),
                             hi=float(hi)))
        self.data = data
        self.draw()

    def _strip(self, i: int) -> Tuple[float, float]:
        h = min(self.MAX_STRIP, self.cv.winfo_height() / max(1, len(self.data)))
        return i * h, h

    def _x(self, d: dict, v: float) -> float:
        return 4 + (self.cv.winfo_width() - 8) * min(max((v - d["xmin"]) / (d["xmax"] - d["xmin"]), 0.0), 1.0)

    def _value(self, d: dict, x: float) -> float:
        return d["xmin"] + (d["xmax"] - d["xmin"]) * min(max((x - 4) / max(1.0, self.cv.winfo_width() - 8), 0.0), 1.0)

    def draw(self) -> None:
        cv = self.cv
        cv.delete("all")
        for i, d in enumerate(self.data):
            y0, h = self._strip(i)
            if h < 18:   # too little room to read or grab anything
                cv.create_text(4, 2, anchor="nw", text="make the window taller to see the histogram", fill=self.T["muted"])
                return
            base, top = y0 + h - 3, y0 + 13
            peak = float(d["counts"].max()) or 1.0
            n = len(d["counts"])
            pts = [4.0, base]
            for k, v in enumerate(d["counts"]):
                x = 4 + (cv.winfo_width() - 8) * (k + 0.5) / n
                pts += [x, base - (base - top) * float(v) / peak]
            pts += [cv.winfo_width() - 4.0, base]
            color = self.T["fg"] if d["color"].lower() in ("gray_r", "#000000") else d["color"]
            cv.create_polygon(pts, fill=color, outline=color, stipple="gray50")
            for v in (d["lo"], d["hi"]):
                cv.create_line(self._x(d, v), y0 + 12, self._x(d, v), base, fill="#ffffff", width=2)
            cv.create_text(5, y0 + 1, anchor="nw", text=d["name"], fill=self.T["fg"], font=("Segoe UI", 8))
            cv.create_text(cv.winfo_width() - 4, y0 + 1, anchor="ne", text=f"{d['lo']:.0f} – {d['hi']:.0f}",
                           fill=self.T["fg"], font=("Segoe UI", 8))

    def _press(self, e) -> None:
        for i, d in enumerate(self.data):
            y0, h = self._strip(i)
            if y0 <= e.y < y0 + h and h >= 18:
                lo, hi = self._x(d, d["lo"]), self._x(d, d["hi"])
                which = "lo" if abs(e.x - lo) < abs(e.x - hi) or (lo == hi and e.x < lo) else "hi"
                self._drag = (i, which)
                self._motion(e)
                return

    def _motion(self, e) -> None:
        if self._drag is None:
            return
        i, which = self._drag
        d = self.data[i]
        v = self._value(d, e.x)
        step = (d["xmax"] - d["xmin"]) / 500.0
        if which == "lo":
            d["lo"] = min(v, d["hi"] - step)
        else:
            d["hi"] = max(v, d["lo"] + step)
        self.draw()
        self.on_change(d["c"], d["lo"], d["hi"], False)

    def _release(self, _e) -> None:
        if self._drag is None:
            return
        d = self.data[self._drag[0]]
        self._drag = None
        self.on_change(d["c"], d["lo"], d["hi"], True)

    def values(self) -> Dict[int, Tuple[float, float]]:
        return {d["c"]: (d["lo"], d["hi"]) for d in self.data}
