# file: roi_map.py
"""Well-map data for the Stack Browser, built on the cq1map library (vendored: cq1map\\acquisition.py).

CHANGED 2026-11-27 (cq1map merge): until then this file
imported ``older ROI tool core`` and parsed ``older ROI tool run_pipeline.py``. Now the Map record per well and the tile stage positions / pixel
size come from ``cq1map.acquisition`` (reads with tifffile only), which lets older ROI tool retire:
  - Map record per well: cq1map rule 'most-tiles' = most tiles among the records at the well's lowest magnification
    (older ROI tool took the LAST record, which can be a 1-tile record, e.g. one run's W1: 18 instead of 90 tiles);
  - Map pixel size from the tile MakerNote (XYResolution_um; 1.625 um before as a constant); tile flip = flipud as before;
  - field positions unchanged (MeasurementProtocol.xml, local numbering per well), field size from the OME header as before.

Differences from ROI_v2's ``stitch_canvas``, on purpose: the browser only needs a small
overview around the imaged fields, so tiles are block-averaged while they are placed and
only tiles overlapping the region of interest are read. Stitching a whole 60x well at full
resolution (e.g. 32000 x 11000 px) takes ~25 s and ~3 GB RAM; this takes a few seconds
and a few MB.

Nothing is written to disk.
"""
from __future__ import annotations

import math
import os
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np
import tifffile

MAP_PX = 2400  # longest side of the cropped map image
ICM = "{http://www.yokogawa.co.jp/LSC/ICMSchema/1.0}"
ICM_NS = {"icm": ICM[1:-1]}
MAP_RECORD_RULE = "most-tiles"   # cq1map default (decision D1 of the merge)

_aq = None


def cq1map_acquisition():
    """cq1map.acquisition (vendored subpackage next to this file)."""
    global _aq
    if _aq is None:
        from cq1map import acquisition
        _aq = acquisition
    return _aq


def pipeline_constants() -> Dict[str, object]:
    """Defaults kept from older ROI tool run_pipeline.py (field size only used when the OME header has none; the Map pixel size
    now comes from the tiles)."""
    return {"PIXEL_SIZE_UM": 1.625, "FIELD_WIDTH_UM": 216.0, "FIELD_HEIGHT_UM": 216.0, "FLIP_TILE_VERTICAL": True}


@dataclass
class RoiInfo:
    """Everything known about a run without stitching: where it is and where each field sits."""
    run_dir: str
    fields: Dict[int, Dict[int, Tuple[float, float]]]  # well -> local field -> (x_um, y_um)
    well_folders: Dict[int, str]                       # well -> Map\<timestamp>
    field_um: Tuple[float, float]                      # (width, height) of one field in um


@dataclass
class WellMap:
    img: np.ndarray                              # uint8 gray, cropped around the fields
    boxes: Dict[int, Tuple[float, float]]        # local field -> centre (x_px, y_px) in img
    field_px: Tuple[float, float]                # field footprint (w, h) in img px
    um_per_px: float                             # stage um per img px (the Map's own scale, for placing it in stage coordinates)


def find_run_dir(path: str) -> Optional[str]:
    """`path` or up to two parents containing MeasurementProtocol.xml and Map\\ (handles Stacks\\ / Image\\)."""
    p = os.path.abspath(path)
    for _ in range(3):
        if os.path.isfile(os.path.join(p, "MeasurementProtocol.xml")) and os.path.isdir(os.path.join(p, "Map")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def parse_field_positions(xml_path: str) -> Dict[int, Dict[int, Tuple[float, float]]]:
    """Stage X/Y per field, numbered locally within each well in XML order (same rule as run_pipeline.py,
    which is what names the stacks F####_W####)."""
    root = ET.parse(xml_path).getroot()
    out: Dict[int, Dict[int, Tuple[float, float]]] = {}
    # CHANGED 2026-12-06 (user, after the plate window found it): Wells UsesSameSettingParWell="true" (most 96-well runs) writes the
    # fields ONCE in <SameSettingWell>; every enabled <Well> (own <Areas/> empty) uses them, files carry local numbers 1..n per well.
    # Before, such runs gave no field positions at all (no well map).
    template = None
    for sw in root.iter(f"{ICM}SameSettingWell"):
        fl = sw.findall("icm:Areas/icm:Area/icm:Fields/icm:Field", ICM_NS)
        if fl:
            template = fl
            break
    uses_same = any(e.get(f"{ICM}UsesSameSettingParWell") == "true" for e in root.iter(f"{ICM}Wells"))
    for idx, well in enumerate(root.findall(".//icm:Well", ICM_NS)):
        wid = well.get(f"{ICM}Number")
        try:
            wnum = int(wid) if wid is not None else idx + 1
        except ValueError:
            continue
        local = 0
        own = well.findall("icm:Areas/icm:Area/icm:Fields/icm:Field", ICM_NS)
        if (not own and uses_same and template is not None and well.get(f"{ICM}IsEnabled") == "true"
                and well.get(f"{ICM}IsIgnore") != "true"):
            own = template
        for field in own:
            x, y = field.get(f"{ICM}X"), field.get(f"{ICM}Y")
            if x is None or y is None:
                continue
            try:
                xy = (float(x), float(y))
            except ValueError:
                continue
            local += 1
            out.setdefault(wnum, {})[local] = xy
    return out


def _field_size_um(run_dir: str, default: Tuple[float, float]) -> Tuple[float, float]:
    """Field footprint from the dataset's own OME-XML (PhysicalSize x pixel count), else the pipeline default."""
    try:
        with open(os.path.join(run_dir, "MeasurementResult.ome.xml"), "rb") as fh:
            head = fh.read(400_000).decode("utf-8", "ignore")
        px = re.search(r'PhysicalSizeX="([\d.]+)"', head)
        py = re.search(r'PhysicalSizeY="([\d.]+)"', head)
        sx = re.search(r'\bSizeX="(\d+)"', head)
        sy = re.search(r'\bSizeY="(\d+)"', head)
        if px and py and sx and sy:
            return float(px.group(1)) * int(sx.group(1)), float(py.group(1)) * int(sy.group(1))
    except OSError:
        pass
    return default


def load_roi_info(path: str) -> Optional[RoiInfo]:
    """Locate the run folder for `path` and read field positions + well folders; None if it has no ROI data."""
    run_dir = find_run_dir(path)
    if run_dir is None:
        return None
    aq = cq1map_acquisition()
    const = pipeline_constants()
    fields = parse_field_positions(os.path.join(run_dir, "MeasurementProtocol.xml"))
    well_folders = {}
    for w in sorted({r.well for r in aq.map_records(run_dir)}):
        recs, _note = aq.choose_map_records(run_dir, w, MAP_RECORD_RULE)
        if recs:
            well_folders[w] = recs[0].folder.name
    field_um = _field_size_um(run_dir, (const["FIELD_WIDTH_UM"], const["FIELD_HEIGHT_UM"]))
    return RoiInfo(run_dir, fields, well_folders, field_um)


def build_well_map(info: RoiInfo, well: int) -> WellMap:
    """Block-averaged stitch of well `well`'s overview tiles, cropped to its fields + 1.5 field margin."""
    aq = cq1map_acquisition()
    const = pipeline_constants()
    flip = bool(const["FLIP_TILE_VERTICAL"])
    rois = info.fields.get(well)
    folder = info.well_folders.get(well)
    if not rois or folder is None:
        raise ValueError(f"no field positions / Map folder for well {well}")

    paths = sorted(f.path for f in os.scandir(os.path.join(info.run_dir, "Map", folder))
                   if f.is_file() and re.match(r"(?i)^W.*F.*\.tiff?$", f.name))
    with ThreadPoolExecutor(max_workers=16) as ex:
        metas = list(ex.map(aq.read_tile_meta, paths))
    tiles = [(p, m.cx_um, m.cy_um) for p, m in zip(paths, metas) if m is not None]
    if not tiles:
        raise ValueError("Map tiles have no readable stage position")
    res = {m.um_per_px for m in metas if m is not None and m.um_per_px}
    px_um = res.pop() if len(res) == 1 else float(const["PIXEL_SIZE_UM"])
    with tifffile.TiffFile(tiles[0][0]) as tf:
        tile_h, tile_w = tf.pages[0].shape[:2]

    fw, fh = info.field_um
    xs = [xy[0] for xy in rois.values()]
    ys = [xy[1] for xy in rois.values()]
    mx, my = 1.5 * fw, 1.5 * fh
    rx0, rx1 = min(xs) - mx, max(xs) + mx
    ry0, ry1 = min(ys) - my, max(ys) + my
    step = max(1, math.ceil(max(rx1 - rx0, ry1 - ry0) / px_um / MAP_PX))
    p_um = px_um * step  # um per output pixel
    W, H = int(math.ceil((rx1 - rx0) / p_um)), int(math.ceil((ry1 - ry0) / p_um))

    half_x, half_y = tile_w * px_um / 2, tile_h * px_um / 2
    needed = [t for t in tiles if t[1] + half_x >= rx0 and t[1] - half_x <= rx1
              and t[2] + half_y >= ry0 and t[2] - half_y <= ry1]
    if not needed:
        raise ValueError("no Map tiles overlap this well's fields (well/Map folder mismatch?)")

    def load(t):
        img = tifffile.imread(t[0]).astype(np.float32)
        if flip:
            img = np.flipud(img)
        hh, ww = img.shape[0] // step * step, img.shape[1] // step * step
        small = img[:hh, :ww].reshape(hh // step, step, ww // step, step).mean(axis=(1, 3))
        return t, small

    canvas = np.zeros((H, W), np.float32)
    weight = np.zeros((H, W), np.float32)
    with ThreadPoolExecutor(max_workers=12) as ex:
        for (_p, cx, cy), small in ex.map(load, needed):
            sh, sw = small.shape
            x0 = int(round((cx - rx0) / p_um - sw / 2))
            y0 = int(round((cy - ry0) / p_um - sh / 2))
            x0c, y0c, x1c, y1c = max(0, x0), max(0, y0), min(W, x0 + sw), min(H, y0 + sh)
            if x1c <= x0c or y1c <= y0c:
                continue
            canvas[y0c:y1c, x0c:x1c] += small[y0c - y0:y1c - y0, x0c - x0:x1c - x0]
            weight[y0c:y1c, x0c:x1c] += 1.0
    valid = weight > 0
    if not valid.any():
        raise ValueError("stitched map is empty")
    canvas[valid] /= weight[valid]
    lo, hi = np.percentile(canvas[valid][::7], [2, 98])
    img = (np.clip((canvas - lo) / (hi - lo + 1e-9), 0, 1) * 255).astype(np.uint8)

    boxes = {f: ((x - rx0) / p_um, (y - ry0) / p_um) for f, (x, y) in rois.items()}
    return WellMap(img, boxes, (fw / p_um, fh / p_um), p_um)
