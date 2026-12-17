# file: tile_scan.py
"""Stitch CQ1 tile scans for quick viewing in the Stack Browser (in RAM, nothing is written).

A CQ1 "tile scan" is an Area of several Fields whose stage positions form a grid; the OME-XML
names them ``W1(R1C1),A2,F10`` (well, area, field). Tiles are placed like the Wholemount tool
(``CQ1_Stitching_Wholemount_MIP``) does: stage X/Y in um -> pixels, higher stage Y at the top,
no tile flip (verified on real data: neighbouring tiles only correlate without flipping).

Two refinements for a *viewer*, which the full-resolution writer does not need:

* Stage coordinates are not exactly the true tile spacing (on the 20x test dataset the vertical
  step was ~0.75% too short, a 12 px seam offset). So after the nominal placement, the true step is
  measured from the overlap strips of neighbouring tiles (normalised cross-correlation, median
  over all pairs) and applied as a per-axis lattice correction. Pure stage placement is used
  when there is too little image content to measure.
* Tiles are block-averaged while they are placed, so a 3x3 grid of 2000 px tiles becomes a
  ~2500 px preview, and blended with a raised-cosine feather across the overlaps (weights
  normalised per pixel, so mosaic borders are not darkened).
"""
from __future__ import annotations

import math
import os
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

OME = "{http://www.openmicroscopy.org/Schemas/OME/2013-06}"
_NAME_RE = re.compile(r"W(\d+)\(R(\d+)C(\d+)\),A(\d+),F(\d+)")
MOSAIC_PX = 2600     # target longest side of the stitched preview
MIN_NCC = 0.5        # overlap correlation needed to trust a measured shift


@dataclass
class Tile:
    f: int       # field number (the F#### in the file names)
    x: float     # stage X, um
    y: float     # stage Y, um


@dataclass
class Grid:
    well: int
    area: int
    tiles: List[Tile]
    px_um: Tuple[float, float]
    tile_px: Tuple[int, int]   # (h, w)
    row: int = 0               # plate position of the well, 1-based (R1C2 -> row 1 = "A", col 2): what a
    col: int = 0               # pre-stitched mosaic's file name "A-02_F####" refers to


@dataclass
class ScanInfo:
    grids: Dict[Tuple[int, int], Grid]               # (well, area) -> grid
    field_grid: Dict[Tuple[int, int], Tuple[int, int]]  # (well, field) -> (well, area)
    run_dir: str


def find_ome_dir(path: str) -> Optional[str]:
    """`path` or up to two parents containing MeasurementResult.ome.xml (handles Stacks\\ / Image\\)."""
    p = os.path.abspath(path)
    for _ in range(3):
        if os.path.isfile(os.path.join(p, "MeasurementResult.ome.xml")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def read_voxel_size(path: str, index) -> Optional[Tuple[float, float, float]]:
    """(z, y, x) um of a dataset, or None if it cannot be found (never a made-up 1.0).

    Assembled stacks (`index` refs are tuples) use their own OME-XML first: a stack built with a Z step has a
    different z spacing than the run's raw XML says. Otherwise the run's MeasurementResult.ome.xml head is used."""
    def from_xml(xml: str):
        px, py, pz = (re.search(rf'PhysicalSize{a}="([\d.]+)"', xml) for a in "XYZ")
        if px and py:
            return (float(pz.group(1)) if pz else 1.0, float(py.group(1)), float(px.group(1)))
        return None

    try:
        ref = next(iter(next(iter(next(iter(index.values())).values())).values()))[0][1]
        if isinstance(ref, tuple):
            import tifffile
            with tifffile.TiffFile(ref[0]) as tf:
                v = from_xml(tf.ome_metadata or "")
            if v:
                return v
    except Exception:
        pass
    run = find_ome_dir(path)
    if run:
        try:
            with open(os.path.join(run, "MeasurementResult.ome.xml"), "rb") as fh:
                return from_xml(fh.read(400_000).decode("utf-8", "ignore"))
        except OSError:
            pass
    return None


def load_scan_info(path: str) -> Optional[ScanInfo]:
    """Read areas/tiles from the OME-XML; None if there is no run folder or no multi-tile area."""
    run_dir = find_ome_dir(path)
    if run_dir is None:
        return None
    tiles: Dict[Tuple[int, int], List[Tile]] = {}
    meta: Dict[Tuple[int, int], tuple] = {}
    for _ev, el in ET.iterparse(os.path.join(run_dir, "MeasurementResult.ome.xml"), events=("end",)):
        if el.tag != OME + "Image":
            continue
        m = _NAME_RE.match(el.attrib.get("Name", ""))
        px = el.find(OME + "Pixels")
        if m and px is not None:
            w, r, c, a, f = (int(g) for g in m.groups())
            plane = px.find(OME + "Plane")
            if plane is not None and plane.get("PositionX") and plane.get("PositionY"):
                tiles.setdefault((w, a), []).append(Tile(f, float(plane.get("PositionX")), float(plane.get("PositionY"))))
                meta.setdefault((w, a), (
                    (float(px.get("PhysicalSizeX", 1) or 1), float(px.get("PhysicalSizeY", 1) or 1)),
                    (int(px.get("SizeY", 0)), int(px.get("SizeX", 0))), r, c))
        el.clear()
    grids = {k: Grid(k[0], k[1], sorted(v, key=lambda t: t.f), *meta[k])
             for k, v in tiles.items() if len(v) > 1}
    if not grids:
        return None
    field_grid = {(g.well, t.f): k for k, g in grids.items() for t in g.tiles}
    return ScanInfo(grids, field_grid, run_dir)


# ----------------------------
# Geometry (placement + measured step correction)
# ----------------------------

def downsample(img: np.ndarray, step: int) -> np.ndarray:
    """Block-average by `step` (float32); crops the remainder rows/cols."""
    if step <= 1:
        return img.astype(np.float32)
    h, w = img.shape[0] // step * step, img.shape[1] // step * step
    img = img[:h, :w]
    # sum of the step*step strided views: ~4x faster than reshape(...).mean() and no large temporary
    acc = img[0::step, 0::step].astype(np.float32)
    for i in range(step):
        for j in range(step):
            if i or j:
                acc += img[i::step, j::step]
    acc *= 1.0 / (step * step)
    return acc


def choose_step(grid: Grid) -> int:
    """Downsample factor so the stitched preview is about MOSAIC_PX on its longest side."""
    xs = [t.x for t in grid.tiles]
    ys = [t.y for t in grid.tiles]
    w_px = (max(xs) - min(xs)) / grid.px_um[0] + grid.tile_px[1]
    h_px = (max(ys) - min(ys)) / grid.px_um[1] + grid.tile_px[0]
    return max(1, math.ceil(max(w_px, h_px) / MOSAIC_PX))


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    d = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return float((a * b).sum() / d) if d > 0 else -1.0


def _scan_shifts(A: np.ndarray, B: np.ndarray, dys, dxs) -> Tuple[float, int, int]:
    """Best NCC over the given (dy, dx) candidates for B[y, x] ~ A[y+dy, x+dx]; returns (ncc, dy, dx)."""
    h, w = A.shape
    best = (-2.0, 0, 0)
    for dy in dys:
        for dx in dxs:
            a = A[max(dy, 0):h + min(dy, 0), max(dx, 0):w + min(dx, 0)]
            b = B[max(-dy, 0):h + min(-dy, 0), max(-dx, 0):w + min(-dx, 0)]
            if a.size < 64:
                continue
            r = _ncc(a, b)
            if r > best[0]:
                best = (r, dy, dx)
    return best


def _best_shift(A: np.ndarray, B: np.ndarray, R: int) -> Tuple[float, int, int]:
    """Shift within +-R px for B[y, x] ~ A[y+dy, x+dx]; returns (ncc, dy, dx).

    Coarse-to-fine: a full search on 2x-decimated strips, then +-2 px around that result at full size."""
    rc = R // 2 + 1
    _r, cdy, cdx = _scan_shifts(A[::2, ::2], B[::2, ::2], range(-rc, rc + 1), range(-rc, rc + 1))
    cdy, cdx = cdy * 2, cdx * 2
    return _scan_shifts(A, B, range(cdy - 2, cdy + 3), range(cdx - 2, cdx + 3))


@dataclass
class Geometry:
    pos: Dict[int, Tuple[int, int]]            # field -> top-left (x, y) in preview px
    size: Tuple[int, int]                      # (H, W)
    tile: Tuple[int, int]                      # (h, w) of one downsampled tile
    taper: Tuple[int, int]                     # feather length (y, x)
    step: int
    rows: int
    cols: int
    measured: bool                             # True if the step correction came from image data
    correction_px: Tuple[float, float] = (0.0, 0.0)   # (per-column dx, per-row dy) in full-res px
    note: str = ""
    boxes: Dict[int, Tuple[int, int, int, int]] = field(default_factory=dict)
    pos_exact: Dict[int, Tuple[float, float]] = field(default_factory=dict)  # un-rounded (x, y), preview px


PER_JOIN = True      # 2026-11-27: after the grid-wide step correction, place every tile from its own joins (see _refine_per_join)
JOIN_R = 8           # search radius (preview px) of the per-join refinement
JOIN_MIN_NCC = 0.5   # a join's measured shift is used only from this correlation on, and only when it beats the placement as is


def _refine_per_join(at: Dict[Tuple[int, int], int], ref: Dict[int, np.ndarray], pos_exact: Dict[int, Tuple[float, float]]):
    """Per-join placement (user 2026-11-27: stitched scans looked "blurry and shifted";
    a join check found 14 of 24 joins of a 20x 3x3 scan still 2-4 preview px off after the ONE step correction per column / row).
    For every pair of neighbouring tiles: the overlap of the two placed tiles, `_best_shift` within ±JOIN_R px -> (dy, dx) with
    B[y, x] ~ A[y+dy, x+dx], i.e. B belongs dy / dx further down / right. Accepted when NCC >= JOIN_MIN_NCC and better than as placed.
    Positions = least squares over all joins (accepted: placed difference + shift; others: placed difference), first tile fixed,
    a weak prior keeps every tile near its placement. Returns (new pos_exact, (corrected, joins, median |shift|, max |shift|))."""
    fs = sorted(pos_exact)
    if len(fs) < 2:
        return pos_exact, None
    th, tw = next(iter(ref.values())).shape
    eqs = []   # (fa, fb, ddx, ddy)
    shifts = []
    for (r, c), fa in at.items():
        for rb, cb in ((r, c + 1), (r + 1, c)):
            fb = at.get((rb, cb))
            if fb is None or fa not in ref or fb not in ref:
                continue
            ax, ay = (int(round(v)) for v in pos_exact[fa])
            bx, by = (int(round(v)) for v in pos_exact[fb])
            ox0, oy0 = max(ax, bx), max(ay, by)
            ox1, oy1 = min(ax + tw, bx + tw), min(ay + th, by + th)
            ddx, ddy = pos_exact[fb][0] - pos_exact[fa][0], pos_exact[fb][1] - pos_exact[fa][1]
            if ox1 - ox0 < 16 or oy1 - oy0 < 16:
                eqs.append((fa, fb, ddx, ddy))
                continue
            A = ref[fa][oy0 - ay:oy1 - ay, ox0 - ax:ox1 - ax]
            B = ref[fb][oy0 - by:oy1 - by, ox0 - bx:ox1 - bx]
            ncc0 = _ncc(A, B)
            ncc, dy, dx = _best_shift(A, B, JOIN_R)
            if ncc >= JOIN_MIN_NCC and ncc > ncc0 + 1e-6 and (dy or dx):
                eqs.append((fa, fb, ddx + dx, ddy + dy))
                shifts.append(abs(dy) + abs(dx))
            else:
                eqs.append((fa, fb, ddx, ddy))
    if not shifts:
        return pos_exact, (0, len(eqs), 0.0, 0)
    idx = {f: i for i, f in enumerate(fs)}
    new = {}
    for axis in (0, 1):
        rows, rhs = [], []
        for fa, fb, ddx, ddy in eqs:
            rv = np.zeros(len(fs)); rv[idx[fb]] = 1; rv[idx[fa]] = -1
            rows.append(rv); rhs.append(ddx if axis == 0 else ddy)
        rv = np.zeros(len(fs)); rv[0] = 1; rows.append(rv); rhs.append(pos_exact[fs[0]][axis])
        for f in fs:
            rv = np.zeros(len(fs)); rv[idx[f]] = 1e-3; rows.append(rv); rhs.append(1e-3 * pos_exact[f][axis])
        new[axis] = np.linalg.lstsq(np.array(rows), np.array(rhs), rcond=None)[0]
    out = {f: (float(new[0][idx[f]]), float(new[1][idx[f]])) for f in fs}
    return out, (len(shifts), len(eqs), float(np.median(shifts)), int(max(shifts)))


def plan(grid: Grid, step: int, ref: Dict[int, np.ndarray]) -> Geometry:
    """Tile positions in preview px from stage coordinates, corrected by overlap measurements in `ref`
    (field -> downsampled reference plane)."""
    th, tw = next(iter(ref.values())).shape
    psx, psy = grid.px_um[0] * step, grid.px_um[1] * step
    xs = np.array([t.x for t in grid.tiles])
    ys = np.array([t.y for t in grid.tiles])
    ux = np.sort(np.unique(np.round(xs, 1)))
    uy = np.sort(np.unique(np.round(ys, 1)))[::-1]          # row 0 = highest stage Y = top
    col = {t.f: int(np.argmin(np.abs(ux - round(t.x, 1)))) for t in grid.tiles}
    row = {t.f: int(np.argmin(np.abs(uy - round(t.y, 1)))) for t in grid.tiles}
    nx = {t.f: (t.x - xs.min()) / psx for t in grid.tiles}
    ny = {t.f: (ys.max() - t.y) / psy for t in grid.tiles}
    sx = float(np.median(np.diff(ux))) / psx if len(ux) > 1 else tw
    sy = float(np.median(np.abs(np.diff(uy)))) / psy if len(uy) > 1 else th

    at = {(row[f], col[f]): f for f in col}
    R = max(6, 24 // step)
    jobs = []   # (horizontal?, A strip, B strip) for every neighbouring tile pair
    for (r, c), fa in at.items():
        for horizontal, (rb, cb) in ((True, (r, c + 1)), (False, (r + 1, c))):
            fb = at.get((rb, cb))
            if fb is None or fa not in ref or fb not in ref:
                continue
            A, B = ref[fa], ref[fb]
            if horizontal:
                s = int(round(sx)); ov = min(A.shape[1] - s, B.shape[1])
                if ov >= 8:
                    jobs.append((True, A[:, s:s + ov], B[:, :ov]))
            else:
                s = int(round(sy)); ov = min(A.shape[0] - s, B.shape[0])
                if ov >= 8:
                    jobs.append((False, A[s:s + ov, :], B[:ov, :]))
    tried = len(jobs)
    hs, vs = [], []   # accepted (dy, dx) for horizontal / vertical neighbour pairs
    with ThreadPoolExecutor(max_workers=max(1, min(6, os.cpu_count() or 2))) as ex:   # numpy releases the GIL in the sums
        for (horizontal, _a, _b), (ncc, dy, dx) in zip(jobs, ex.map(lambda j: _best_shift(j[1], j[2], R), jobs)):
            if ncc >= MIN_NCC:
                (hs if horizontal else vs).append((dy, dx))
    hdy, hdx = (float(np.median([p[0] for p in hs])), float(np.median([p[1] for p in hs]))) if hs else (0.0, 0.0)
    vdy, vdx = (float(np.median([p[0] for p in vs])), float(np.median([p[1] for p in vs]))) if vs else (0.0, 0.0)
    measured = bool(hs or vs) and (len(hs) + len(vs)) >= max(1, tried // 2)

    pos = {}
    for t in grid.tiles:
        f = t.f
        pos[f] = (nx[f] + col[f] * hdx + row[f] * vdx, ny[f] + row[f] * vdy + col[f] * hdy)
    x0 = min(p[0] for p in pos.values())
    y0 = min(p[1] for p in pos.values())
    pos_exact = {f: (x - x0, y - y0) for f, (x, y) in pos.items()}
    refined = None
    if PER_JOIN and measured:
        pos_exact, refined = _refine_per_join(at, ref, pos_exact)
    pos = {f: (int(round(x)), int(round(y))) for f, (x, y) in pos_exact.items()}
    x0 = min(p[0] for p in pos.values())
    y0 = min(p[1] for p in pos.values())
    pos = {f: (x - x0, y - y0) for f, (x, y) in pos.items()}
    pos_exact = {f: (x - x0, y - y0) for f, (x, y) in pos_exact.items()}
    W = max(p[0] for p in pos.values()) + tw
    H = max(p[1] for p in pos.values()) + th
    ovx = max(2, int(round(tw - sx - hdx)))
    ovy = max(2, int(round(th - sy - vdy)))
    note = (f"{len(grid.tiles)} tiles, step x{step}; "
            + (f"measured step correction dx={hdx * step:+.0f}px/col, dy={vdy * step:+.0f}px/row "
               f"({len(hs) + len(vs)}/{tried} overlaps matched)" if measured
               else "stage placement (too little overlap signal to measure)")
            + (f"; per join: {refined[0]}/{refined[1]} joins corrected (median {refined[2]:.1f} px, max {refined[3]} px)"
               if refined else ""))
    geo = Geometry(pos, (H, W), (th, tw), (ovy, ovx), step, len(uy), len(ux), measured,
                   (hdx * step, vdy * step), note)
    geo.boxes = {f: (x, y, x + tw, y + th) for f, (x, y) in pos.items()}
    geo.pos_exact = pos_exact
    return geo


def _tile_weight(h: int, w: int, ty: int, tx: int) -> np.ndarray:
    """Raised-cosine feather: ramps 0->1 over `t` px at every tile edge (floored so borders keep weight)."""
    def ramp(n, t):
        v = np.ones(n, np.float32)
        t = min(max(t, 1), n // 2)
        r = (1 - np.cos(np.linspace(0, np.pi, t, dtype=np.float32))) * 0.5
        v[:t] = np.maximum(r, 1e-3)
        v[-t:] = np.minimum(v[-t:], np.maximum(r[::-1], 1e-3))
        return v
    return ramp(h, ty)[:, None] * ramp(w, tx)[None, :]


def blend(geo: Geometry, tiles: Dict[int, np.ndarray]) -> np.ndarray:
    """Feather-blend downsampled tiles (field -> 2D float32) into the stitched preview."""
    H, W = geo.size
    th, tw = geo.tile
    mask = _tile_weight(th, tw, *geo.taper)
    num = np.zeros((H, W), np.float32)
    den = np.zeros((H, W), np.float32)
    for f, img in tiles.items():
        if f not in geo.pos:
            continue
        x, y = geo.pos[f]
        h, w = min(img.shape[0], th), min(img.shape[1], tw)
        num[y:y + h, x:x + w] += img[:h, :w] * mask[:h, :w]
        den[y:y + h, x:x + w] += mask[:h, :w]
    out = np.zeros_like(num)
    ok = den > 0
    out[ok] = num[ok] / den[ok]
    return out
