"""Reading CQ1 acquisition folders. Nothing here writes anything.

Vendored from the cq1map library 0.1.0 (only this module and pretty.py). Notes on the rules:
  - fields carry the AREA index (W1(R1C1),A2,F3): the old readers dropped it and kept the first field of that number;
  - Map record rule default 'most-tiles' = most tiles AMONG the records at the lowest magnification (D1); 'lowest-last' = old core rule;
    a printed note when the two differ;
  - the Map pixel size comes from the tile MakerNote (XYResolution_um), 1.625 only as fallback;
  - stack check says why it is unknown ('no Image folder' vs 'no W####F#### files in Image').
"""
from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import tifffile

ICM_NS = {"icm": "http://www.yokogawa.co.jp/LSC/ICMSchema/1.0"}
ICM = "{" + ICM_NS["icm"] + "}"
MAP_UM_PER_PX_DEFAULT = 1.625   # used only when a tile has no XYResolution_um in its MakerNote
NAME_RE = re.compile(r"W(\d+)(?:\([^)]*\))?(?:,A(\d+))?,F(\d+)")


# ---------------------------------------------------------------------------------------------------------------- acquisitions
def find_acquisitions(paths, max_depth: int = 4) -> List[Path]:
    """Acquisition folders (contain MeasurementResult.ome.xml) given directly or found below the given folders (<= max_depth levels)."""
    out = []
    for p in map(Path, paths):
        if (p / "MeasurementResult.ome.xml").exists():
            out.append(p)
            continue
        base = len(p.parts)
        for dp, dn, fn in os.walk(p):
            d = Path(dp)
            if "MeasurementResult.ome.xml" in fn:
                out.append(d)
                dn[:] = []
            elif len(d.parts) - base >= max_depth:
                dn[:] = []
    return sorted(set(out))


def timestamp_of(acq) -> str:
    """'20250101T120000' from '20250101T120000_plate1_20x' (the key of MIP caches and the groups / stains files)."""
    return Path(acq).name.split("_")[0]


@dataclass
class Field:
    well: int
    area: int
    field: int
    x_um: float
    y_um: float
    name: str


@dataclass
class Acquisition:
    path: Path
    fields: List[Field]
    pixel_um: Tuple[float, float]      # PhysicalSizeX, PhysicalSizeY of the first image
    size_px: Tuple[int, int]           # SizeX, SizeY of the first image
    area_collisions: Dict[int, List[int]] = field(default_factory=dict)   # well -> field numbers that occur in more than one area

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def field_size_um(self) -> Tuple[float, float]:
        return self.pixel_um[0] * self.size_px[0], self.pixel_um[1] * self.size_px[1]

    @property
    def wells(self) -> List[int]:
        return sorted({f.well for f in self.fields})

    def positions(self, well: int, area: Optional[int] = None) -> Dict[int, Tuple[float, float]]:
        """{field: (x_um, y_um)} of one well (one area if given). Without area and with field numbers repeated over areas the FIRST
        occurrence is kept (= the old behaviour) and the collision is listed in area_collisions."""
        out: Dict[int, Tuple[float, float]] = {}
        for f in self.fields:
            if f.well == well and (area is None or f.area == area):
                out.setdefault(f.field, (f.x_um, f.y_um))
        return out

    def all_positions(self) -> Dict[int, Dict[int, Tuple[float, float]]]:
        return {w: self.positions(w) for w in self.wells}


def read_acquisition(acq) -> Acquisition:
    """Field positions from MeasurementResult.ome.xml: Image/Pixels/Plane PositionX/Y (stage um, field centre) of the first plane of
    every image whose Name contains ',F'. Field size = PhysicalSize x Size of the first such image."""
    acq = Path(acq)
    root = ET.parse(acq / "MeasurementResult.ome.xml").getroot()
    ns = {"o": root.tag.split("}")[0].strip("{")}
    seen, fields, info = set(), [], None
    for img in root.findall("o:Image", ns):
        name = img.get("Name") or ""
        px, pl = img.find("o:Pixels", ns), img.find("o:Pixels/o:Plane", ns)
        if pl is None or ",F" not in name:
            continue
        if info is None:
            info = ((float(px.get("PhysicalSizeX")), float(px.get("PhysicalSizeY") or px.get("PhysicalSizeX"))),
                    (int(px.get("SizeX")), int(px.get("SizeY") or px.get("SizeX"))))
        m = NAME_RE.search(name)
        if m:
            well, area, fnum = int(m.group(1)), int(m.group(2) or 1), int(m.group(3))
        else:   # same fallback as the old readers
            well, area, fnum = int(re.match(r"W(\d+)", name).group(1)), 1, int(name.rsplit(",F", 1)[1])
        key = (well, area, fnum)
        if key in seen:
            continue
        seen.add(key)
        fields.append(Field(well, area, fnum, float(pl.get("PositionX")), float(pl.get("PositionY")), name))
    if info is None:
        raise ValueError(f"{acq}: no field positions in MeasurementResult.ome.xml")
    collisions: Dict[int, List[int]] = {}
    by_wf: Dict[Tuple[int, int], set] = {}
    for f in fields:
        by_wf.setdefault((f.well, f.field), set()).add(f.area)
    for (w, fnum), areas in sorted(by_wf.items()):
        if len(areas) > 1:
            collisions.setdefault(w, []).append(fnum)
    return Acquisition(acq, fields, info[0], info[1], collisions)


# ---------------------------------------------------------------------------------------------------------------- stacks
def stack_fields(acq) -> Tuple[Optional[set], str]:
    """({(well, field)} that have raw field files Image\\Field*\\W000nF000m..., or None, reason).
    Same test as the older map scripts (first matching file per Field folder); the reason says why it is None."""
    img = Path(acq) / "Image"
    if not img.is_dir():
        return None, "no Image folder"
    s = set()
    for d in os.scandir(img):
        if d.is_dir():
            for f in os.scandir(d.path):
                m = re.match(r"W(\d+)F(\d+)T", f.name)
                if m:
                    s.add((int(m.group(1)), int(m.group(2))))
                    break
    if not s:
        return None, "Image folder without W####F#### files"
    return s, "Image folder"


# ---------------------------------------------------------------------------------------------------------------- Map
@dataclass
class MapRecord:
    well: int
    magnification: float
    folder: Path
    n_tiles: int
    order: int          # position in MapDirectory.xml


def map_records(acq) -> List[MapRecord]:
    """All Map records of Map\\MapDirectory.xml (in file order) with their tile counts; [] if there is none."""
    md = Path(acq) / "Map" / "MapDirectory.xml"
    if not md.exists():
        return []
    out = []
    for i, rec in enumerate(ET.parse(md).getroot().findall("icm:MapRecord", ICM_NS)):
        folder = Path(acq) / "Map" / rec.text.strip()
        out.append(MapRecord(int(rec.get(f"{ICM}Well")), float(rec.get(f"{ICM}Magnification")), folder,
                             len(list(folder.glob("W*F*.tif"))) if folder.exists() else 0, i))
    return out


def choose_map_records(acq, well: int, rule: str = "most-tiles") -> Tuple[List[MapRecord], str]:
    """Map record(s) of one well -> (records, note).
    rule 'most-tiles' (default, D1): records at the lowest magnification of the well, of those the one with the most tiles
         (ties: the later one); 'lowest-last': lowest magnification, last in the file (= older ROI tool core.wells);
         'any-most-tiles': most tiles regardless of magnification (= old cqmap); 'all': every record with tiles; else a folder name.
    The note says when 'most-tiles' and 'lowest-last' pick different records."""
    recs = [r for r in map_records(acq) if r.well == well]
    if not recs:
        return [], "this well has no Map record"
    lowest = min(r.magnification for r in recs)
    low = [r for r in recs if r.magnification == lowest]
    last_low = low[-1]
    most_low = max(low, key=lambda r: (r.n_tiles, r.order))
    note = ""
    if most_low.folder != last_low.folder:
        note = (f"Map records differ: most tiles {most_low.folder.name} ({most_low.n_tiles} tiles) vs last {last_low.folder.name} "
                f"({last_low.n_tiles} tiles)")
    if rule == "most-tiles":
        chosen = [most_low]
    elif rule == "lowest-last":
        chosen = [last_low]
    elif rule == "any-most-tiles":
        with_tiles = [r for r in recs if r.n_tiles > 0]
        chosen = [max(with_tiles, key=lambda r: r.n_tiles)] if with_tiles else []
    elif rule == "all":
        chosen = [r for r in recs if r.n_tiles > 0]
    else:
        chosen = [r for r in recs if r.folder.name == rule]
        if not chosen:
            return [], f"no Map record named {rule} for well {well}"
    if chosen and all(r.n_tiles == 0 for r in chosen):
        return [], "the Map subfolder of this well is empty (tiles not kept)" + (f"; {note}" if note else "")
    return chosen, note


@dataclass
class TileMeta:
    path: Path
    cx_um: float
    cy_um: float
    um_per_px: Optional[float]


def read_tile_meta(path) -> Optional[TileMeta]:
    """Stage centre (and XYResolution_um if present) from a CQ1 tile's MakerNote XML; None if not readable."""
    with tifffile.TiffFile(path) as tif:
        for tag in tif.pages[0].tags.values():
            if tag.name == "MakerNote":
                v = tag.value
                try:
                    r = ET.fromstring(v.decode("utf-8", "ignore") if isinstance(v, bytes) else v)
                    res = r.find("XYResolution_um")
                    return TileMeta(Path(path), float(r.find("CenterPositionX").text), float(r.find("CenterPositionY").text),
                                    float(res.text) if res is not None else None)
                except Exception:
                    return None
    return None


def map_tiles(acq, well: int, rule: str = "most-tiles") -> Tuple[List[TileMeta], float, str]:
    """Map tiles of one well -> (tiles sorted by file name within each record, um per px, note).
    um per px = the tiles' XYResolution_um (must agree), else MAP_UM_PER_PX_DEFAULT. Tiles without readable MakerNote are skipped
    and counted in the note (the old code skipped them silently)."""
    recs, note = choose_map_records(acq, well, rule)
    tiles, skipped = [], 0
    for r in recs:
        for p in sorted(r.folder.glob("W*F*.tif")):
            t = read_tile_meta(p)
            if t is None:
                skipped += 1
            else:
                tiles.append(t)
    res = {t.um_per_px for t in tiles if t.um_per_px is not None}
    if len(res) > 1:
        raise ValueError(f"{acq} W{well}: Map tiles with different XYResolution_um {sorted(res)}; choose one record")
    um = res.pop() if res else MAP_UM_PER_PX_DEFAULT
    notes = [n for n in (note, f"{skipped} tiles without readable MakerNote skipped" if skipped else "",
                         "" if not tiles or any(t.um_per_px for t in tiles) else f"no XYResolution_um, assumed {um}") if n]
    if recs:
        notes.insert(0, "Map " + "+".join(r.folder.name for r in recs))
    return tiles, um, "; ".join(notes)


# ---------------------------------------------------------------------------------------------------------------- field images
CHANNEL_RE = re.compile(r"W(\d+)F(\d+)T(\d+)Z000C(\d+)\.tif$", re.I)


def _scan_dir(d: Path) -> Dict[Tuple[int, int, int], Path]:
    """{(well, field, channel): path} of W####F####T####Z000C#.tif in d; the lowest T per (well, field, channel)."""
    out, tsel = {}, {}
    if not d.is_dir():
        return out
    for e in os.scandir(d):
        m = CHANNEL_RE.match(e.name)
        if m:
            k, t = (int(m.group(1)), int(m.group(2)), int(m.group(4))), int(m.group(3))
            if k not in tsel or t < tsel[k]:
                tsel[k], out[k] = t, Path(e.path)
    return out


@dataclass
class ProjectionSource:
    folder: Path
    kind: str                     # 'Projection', 'image-dir', 'mip-cache'
    files: Dict[Tuple[int, int, int], Path]
    alias_w0001: bool             # files are numbered W0001 although the acquisition well differs (single-well acquisitions only)

    def path(self, well: int, field_: int, channel: int) -> Optional[Path]:
        return self.files.get((1 if self.alias_w0001 else well, field_, channel))

    def channels(self, well: int, field_: int) -> List[int]:
        w = 1 if self.alias_w0001 else well
        return sorted(c for (ww, f, c) in self.files if ww == w and f == field_)


PLANE_RE = re.compile(r"W(\d+)F(\d+)T(\d+)Z(\d+)C(\d+)\.tif$", re.I)


def raw_planes(acq, well: int, field_: int, t: int = 1) -> Dict[int, List[Path]]:
    """Raw z planes of one field: {channel: [paths sorted by Z]} from <acq>\\Image\\Field####\\ (or a flat Image\\). Z000 (projection) excluded.
    Empty dict when the raw planes were not kept."""
    acq = Path(acq)
    out: Dict[int, List[Tuple[int, Path]]] = {}
    for d in (acq / "Image" / f"Field{field_:04d}", acq / "Image"):
        if not d.is_dir():
            continue
        for e in os.scandir(d):
            m = PLANE_RE.match(e.name)
            if m and int(m.group(1)) == well and int(m.group(2)) == field_ and int(m.group(3)) == t and int(m.group(4)) > 0:
                out.setdefault(int(m.group(5)), []).append((int(m.group(4)), Path(e.path)))
        if out:
            break
    return {c: [p for _z, p in sorted(v)] for c, v in out.items()}


def projection_source(acq, image_dir=None, mip_cache=None, wells: Optional[List[int]] = None) -> Optional[ProjectionSource]:
    """Where the max projections of an acquisition are. Order: image_dir (flat folder, as cqmap --*-image-dir), <acq>\\Projection,
    <mip_cache>\\<timestamp>\\. A cache numbered W0001 is used for another well only when the
    acquisition has exactly one well (the old cqmap accepted W0001 for any well, review point 6)."""
    acq = Path(acq)
    cands = []
    if image_dir:
        cands.append((Path(image_dir), "image-dir"))
    cands.append((acq / "Projection", "Projection"))
    if mip_cache:
        cands.append((Path(mip_cache) / timestamp_of(acq), "mip-cache"))
    for d, kind in cands:
        files = _scan_dir(d)
        if not files:
            continue
        file_wells = {k[0] for k in files}
        alias = False
        if wells and not (set(wells) & file_wells):
            if kind != "Projection" and file_wells == {1} and len(wells) == 1:
                alias = True
            else:
                continue
        return ProjectionSource(d, kind, files, alias)
    return None
