# file: cq1_data.py
"""Data layer of the CQ1 Stack Browser: no GUI imports.

* indexing of raw CQ1 plane files (W/F/T/Z/C in the file name, flat or in Field#### folders)
  and of assembled multi-page stacks (Stacks\\), header-only;
* CQ1's own ``Projection\\`` planes (verified identical to a max over the raw Z planes);
* plane reading (one file, or one plane of a stack by byte offset) and a RAM LRU plane cache.

Index layout: ``(well, field) -> T -> C -> [(Z, ref), ...]`` where ``ref`` is a file path (raw
planes) or a tuple describing one plane of a stack file (see `_index_one_stack`); `_read_plane`
reads either kind. Tile-scan geometry lives in tile_scan.py, the well map in roi_map.py.
"""
from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import re
import struct
import threading
import xml.etree.ElementTree as ET
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import numpy as np
from tifffile import imread, TiffFile, TiffPage

def system_memory_mb():
    """(total, available) physical RAM in MB, or None if it cannot be read (non-Windows)."""
    try:
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = _MS()
        m.dwLength = ctypes.sizeof(_MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.ullTotalPhys / 2 ** 20, m.ullAvailPhys / 2 ** 20
    except Exception:
        return None


# Performance profile, decided once at start from what the computer has (override: CQ1_LITE=1, CQ1_CACHE_MB=<MB>).
# "lite" (< 8 GB RAM, <= 2 cores, or CQ1_LITE) trades some resolution for responsiveness: smaller RAM cache, fewer read
# threads, coarser display / thumbnail / stitched-preview sizes (applied by the GUIs).
_MEM = system_memory_mb()
LITE = (os.environ.get("CQ1_LITE", "") not in ("", "0")
        or (_MEM is not None and _MEM[0] < 8192)
        or (os.cpu_count() or 4) <= 2)


def _default_cache_mb() -> int:
    env = os.environ.get("CQ1_CACHE_MB", "")
    if env.isdigit():
        return int(env)
    if _MEM is None:
        return 512 if LITE else 1024
    return int(max(256, min(1024 if LITE else 2048, 0.25 * _MEM[1])))   # a quarter of the free RAM, 256 MB .. 2 GB


CACHE_MB = _default_cache_mb()
IO_THREADS = 4 if LITE else min(8, max(4, 2 * (os.cpu_count() or 4)))   # reading is I/O bound; few cores -> fewer threads


def profile_text() -> str:
    return f"{'lite' if LITE else 'standard'} profile: RAM cache {CACHE_MB} MB, {IO_THREADS} read threads"

# Same filename pattern / folder detection as CQ1_FieldtoStacks_parallel_MIP\ome_xml_assembler.py,
# copied here so this tool runs standalone.
# Example: W0001F0001T0001Z001C1   or   W0001F0001T0001Z001C01.tif
_FLAT_TOKEN = re.compile(
    r"(?i)^.*W(?P<w>\d{4})F(?P<f>\d{4})T(?P<t>\d{4})Z(?P<z>\d{3,4})C0*(?P<c>\d+)(?:\.tif{1,2})?$"
)


def _iter_existing_fields(base_dir: str, dir_names: List[str] = None) -> List[int]:
    """Return sorted field numbers for which a ``FieldXXXX`` subdirectory exists under `base_dir` (`dir_names`: its
    subfolders, if the caller has listed it already -- listing a folder of tens of thousands of files twice is slow)."""
    if dir_names is None:
        if not os.path.isdir(base_dir):
            return []
        dir_names = _dir_listing(base_dir)[1]
    return sorted(int(n[-4:]) for n in dir_names if n.startswith("Field") and len(n) == 9 and n[-4:].isdigit())


# (W, F) -> T -> C -> [(Z, path)]
Index = Dict[Tuple[int, int], Dict[int, Dict[int, List[Tuple[int, str]]]]]


# ----------------------------
# Indexing (filenames only, no TIFF reads)
# ----------------------------

class _FindData(ctypes.Structure):   # Windows WIN32_FIND_DATAW
    _fields_ = [("attr", ctypes.c_uint32), ("times", ctypes.c_uint32 * 6), ("size", ctypes.c_uint32 * 2),
                ("reserved", ctypes.c_uint32 * 2), ("name", ctypes.c_wchar * 260), ("alt", ctypes.c_wchar * 14)]


def _dir_listing_windows(dir_path: str) -> Tuple[List[str], List[str]]:
    """(file names, subfolder names) of `dir_path`, asked from Windows with large fetch buffers: os.scandir fetches a share's
    listing in small pieces (151 s against 10 s for 49,400 files, measured 2026-11-26). Raises OSError on any failure."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    first, nxt, close = k.FindFirstFileExW, k.FindNextFileW, k.FindClose
    first.restype = ctypes.c_void_p
    first.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    nxt.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    close.argtypes = [ctypes.c_void_p]
    data = _FindData()
    handle = first(os.path.join(dir_path, "*"), 1, ctypes.byref(data), 0, None, 2)   # basic info, LARGE_FETCH
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    files: List[str] = []
    dirs: List[str] = []
    try:
        while True:
            if not data.attr & 0x10:   # not a directory
                files.append(data.name)
            elif data.name not in (".", ".."):
                dirs.append(data.name)
            if not nxt(handle, ctypes.byref(data)):
                err = ctypes.get_last_error()
                if err != 18:          # 18 = no more files; anything else must not pass as a complete listing
                    raise ctypes.WinError(err)
                return files, dirs
    finally:
        close(handle)


def _dir_listing(dir_path: str) -> Tuple[List[str], List[str]]:
    if os.name == "nt":
        try:
            return _dir_listing_windows(dir_path)
        except OSError:
            pass
    files, dirs = [], []
    with os.scandir(dir_path) as it:
        for e in it:
            (dirs if e.is_dir() else files).append(e.name)
    return files, dirs


def _scan_dir(dir_path: str, index: Index, names: List[str] = None) -> None:
    """Add every W/F/T/Z/C-named file in `dir_path` to `index` (in place); `names`: its files, if already listed."""
    for name in (_dir_listing(dir_path)[0] if names is None else names):
        m = _FLAT_TOKEN.match(name)
        if not m:
            continue
        key = (int(m.group("w")), int(m.group("f")))
        index[key][int(m.group("t"))][int(m.group("c"))].append((int(m.group("z")), os.path.join(dir_path, name)))


def build_index(image_dir: str) -> Index:
    """Index `image_dir`, either flat or with ``FieldXXXX`` subfolders (same detection as the assembler)."""
    index: Index = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    files, dirs = _dir_listing(image_dir) if os.path.isdir(image_dir) else ([], [])
    fields = _iter_existing_fields(image_dir, dirs)
    if fields:
        # Listing a Field folder on a network share is latency-bound, so list them
        # concurrently; each thread fills its own dict, merged afterwards.
        def scan_one(f: int) -> Index:
            part: Index = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
            _scan_dir(os.path.join(image_dir, f"Field{f:04d}"), part)
            return part
        with ThreadPoolExecutor(max_workers=16) as ex:
            for part in ex.map(scan_one, fields):
                for key, tdict in part.items():
                    for t, cdict in tdict.items():
                        for c, zl in cdict.items():
                            index[key][t][c].extend(zl)
    else:
        _scan_dir(image_dir, index, files)
    for tdict in index.values():
        for cdict in tdict.values():
            for zl in cdict.values():
                zl.sort()
    return index


def resolve_image_dir(path: str) -> str:
    """Accept either the dataset folder (with ``Image\\``) or the Image folder itself."""
    sub = os.path.join(path, "Image")
    return sub if os.path.isdir(sub) else path


# ----------------------------
# Indexing assembled stacks (e.g. the pipeline's Stacks\ folder)
# ----------------------------

_FW_TOKEN = re.compile(r"(?i)F(?P<f>\d{4})(?:_W(?P<w>\d{4}))?")
_CH_NAME = re.compile(r'<Channel [^>]*?Name="([^"]*)"')
# pre-stitched mosaic "A-02_F0001.ome.tif": plate row letter, plate column, area number within that well
_MOSAIC_NAME = re.compile(r"(?i)^(?P<r>[A-P])-(?P<c>\d{1,3})_F(?P<a>\d{4})\.(?:ome\.)?tiff?$")


def mosaic_id(path):
    """(row, column, area) of a pre-stitched mosaic from its file name (row A = 1), or None for any other name.
    The F number of such a file counts the areas WITHIN a well, so it repeats from well to well."""
    m = _MOSAIC_NAME.match(os.path.basename(path)) if path else None
    if not m:
        return None
    return ord(m.group("r").upper()) - ord("A") + 1, int(m.group("c")), int(m.group("a"))


def _find_stack_files(path: str) -> List[str]:
    """``*.tif``/``*.tiff`` directly in `path` or one folder down (the pipeline's ``W####\\`` subfolders)."""
    out: List[str] = []
    for e in os.scandir(path):
        if e.is_file() and e.name.lower().endswith((".tif", ".tiff")):
            out.append(e.path)
        elif e.is_dir():
            out += [s.path for s in os.scandir(e.path) if s.is_file() and s.name.lower().endswith((".tif", ".tiff"))]
    return sorted(out)


def _index_compressed_ome(tf, path: str):
    """`_index_one_stack` for a compressed single-image OME-TIFF from its FIRST page only, or None if the file is not
    exactly that (the caller then lets tifffile read the whole series). Why: tifffile's series visits every page header,
    and in these stacks each header sits in front of its own 20-80 MB of data, so on a share that is one slow random
    read per page (35 s per 144-page file measured 2026-11-26). The OME-XML of page 0 already says which page holds
    which plane. Not checked here: that the file really has that many pages (a truncated file fails when read)."""
    page = tf.pages[0]
    if not tf.is_ome or int(page.compression) == 1 or page.samplesperpixel != 1:
        return None
    xml = page.description
    try:
        root = ET.fromstring(xml)
        local = lambda el: el.tag.split("}")[-1]  # noqa: E731
        images = [el for el in root if local(el) == "Image"]
        if len(images) != 1:
            return None
        pixels = next(el for el in images[0] if local(el) == "Pixels")
        data = [el for el in pixels if local(el) == "TiffData"]
        size = {a: int(pixels.get("Size" + a)) for a in "XYZCT"}
        order = pixels.get("DimensionOrder")[2:]                      # e.g. "ZCT": the first one changes fastest
        n_planes = size["Z"] * size["C"] * size["T"]
        # one TiffData block, in this file (no UUID child), starting at page 0 and plane (0, 0, 0), covering all planes
        if (sorted(order) != ["C", "T", "Z"] or len(data) != 1 or len(data[0])
                or any(int(data[0].get(a, 0)) for a in ("IFD", "FirstZ", "FirstC", "FirstT"))
                or int(data[0].get("PlaneCount", -1)) != n_planes
                or tuple(page.shape) != (size["Y"], size["X"])):
            return None
    except (ET.ParseError, StopIteration, TypeError, ValueError):
        return None
    dtype = page.dtype.newbyteorder(tf.byteorder)
    yx = (size["Y"], size["X"])
    tzc: Dict[int, Dict[int, List[Tuple[int, tuple]]]] = defaultdict(lambda: defaultdict(list))
    for n in range(n_planes):
        pos, rest = {}, n
        for axis in order:
            rest, pos[axis] = divmod(rest, size[axis])
        tzc[pos["T"] + 1][pos["C"] + 1].append((pos["Z"], (path, n, None, yx, dtype.str)))
    names = _CH_NAME.findall(xml)
    return tzc, {i + 1: n for i, n in enumerate(names[:size["C"]])}


def _index_one_stack(path: str):
    """Header-only read of one multi-page stack: per-plane refs plus channel names.

    A plane ref is ``(path, page, offset, shape, dtype)``; `offset` is the byte
    offset of that plane when the series is stored contiguously uncompressed
    (as tifffile writes it), so planes can be read in parallel with plain file
    reads. Otherwise `offset` is None and `_read_plane` decodes that page.
    """
    with TiffFile(path) as tf:
        fast = _index_compressed_ome(tf, path)
        if fast is not None:
            return fast
        s = tf.series[0]
        axes, shape = s.axes, s.shape
        dtype = s.dtype.newbyteorder(tf.byteorder)
        base = s.dataoffset
        names = _CH_NAME.findall(tf.ome_metadata or "")
    plane_axes = [(a, n) for a, n in zip(axes, shape) if a not in "YXS"]
    yx = tuple(n for a, n in zip(axes, shape) if a in "YX")
    plane_bytes = int(np.prod(yx)) * dtype.itemsize
    dims = [n for _a, n in plane_axes]
    tzc: Dict[int, Dict[int, List[Tuple[int, tuple]]]] = defaultdict(lambda: defaultdict(list))
    for page, idx in enumerate(np.ndindex(*dims) if dims else [()]):
        pos = {a: i for (a, _n), i in zip(plane_axes, idx)}
        ref = (path, page, None if base is None else base + page * plane_bytes, yx, dtype.str)
        tzc[pos.get("T", 0) + 1][pos.get("C", 0) + 1].append((pos.get("Z", 0), ref))
    n_c = dict(plane_axes).get("C", 1)
    return tzc, {i + 1: n for i, n in enumerate(names[:n_c])}


def build_stack_index(path: str):
    """Index a folder of assembled stacks: returns (index, channel names, key -> file)."""
    files = _find_stack_files(path)
    index: Index = {}
    names: Dict[int, str] = {}
    sources: Dict[Tuple[int, int], str] = {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        results = list(ex.map(_index_one_stack, files))
    for i, (fp, (tzc, ch_names)) in enumerate(zip(files, results), start=1):
        m = _FW_TOKEN.search(os.path.basename(fp))
        key = (int(m.group("w") or 0), int(m.group("f"))) if m else (0, i)
        if key in index:  # unexpected naming clash -> keep both
            key = (key[0], 100000 + i)
        index[key] = tzc
        sources[key] = fp
        for c, n in ch_names.items():
            names.setdefault(c, n)
    return index, names, sources


def build_source(path: str):
    """Pick raw-plane or assembled-stack mode for `path`.

    Returns (index, channel names, key -> file, mode, projection index). The
    projection index covers CQ1's own ``Projection\\`` folder (one max-projection
    plane per well/field/T/channel, verified identical to a max over the raw Z
    planes); it is only used in raw mode, where channel numbers match the raw
    planes -- stack channels may be a subset/reordering, so no mapping is assumed.
    """
    image_dir = resolve_image_dir(path)
    raw = build_index(image_dir)
    if raw:
        proj_dir = os.path.join(os.path.dirname(image_dir.rstrip("\\/")), "Projection")
        proj = build_index(proj_dir) if os.path.isdir(proj_dir) else {}
        return raw, {}, {}, "raw", proj
    index, names, sources = build_stack_index(path)
    return index, names, sources, "stacks", {}


# ----------------------------
# Measurement description (free text typed at the CQ1, e.g. the stains per channel)
# ----------------------------

def read_measurement_description(path: str):
    """The run's ``MeasurementDescription.xml`` (looked for in `path` and up to two parents, so a ``Stacks\\`` or
    ``Image\\`` folder works too). Returns ``(xml_path, [(date, user, text), ...])`` or None if no such file exists.
    Entries are in file order; `date` is the file's ISO time cut to minutes; an unreadable file gives one entry whose
    text says so."""
    import xml.etree.ElementTree as ET
    p = os.path.abspath(path)
    for _ in range(3):
        xml = os.path.join(p, "MeasurementDescription.xml")
        if os.path.isfile(xml):
            try:
                root = ET.parse(xml).getroot()
                out = []
                for el in root.iter():
                    if el.tag.split("}")[-1] != "Description":
                        continue
                    att = {k.split("}")[-1]: v for k, v in el.attrib.items()}
                    date = att.get("Date", "").replace("T", " ")[:16]
                    out.append((date, att.get("User", ""), (el.text or "").strip()))
                return xml, out
            except Exception as e:
                return xml, [("", "", f"(could not read: {e})")]
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


# ----------------------------
# Time points (time courses)
# ----------------------------

def _open_whole(path: str) -> TiffFile:
    """A TiffFile over the file's bytes, fetched in one read."""
    with open(path, "rb", buffering=0) as fh:
        return TiffFile(io.BytesIO(fh.read()))


def acquisition_time(path: str):
    """When the CQ1 took this raw plane (TIFF tag DateTimeOriginal, whole seconds), or None. The file's own dates are
    not used: copies change them, and on the time course checked on 2026-11-26 they were 108 s off."""
    try:
        with _open_whole(path) as tf:
            tag = tf.pages[0].tags.get(36867)
        return datetime.strptime(str(tag.value).strip(), "%Y:%m:%d %H:%M:%S") if tag is not None else None
    except (OSError, ValueError):
        return None


def protocol_interval_s(path: str):
    """The time-lapse interval set in MeasurementProtocol.xml (looked for in `path` and two parents), seconds, or None."""
    p = os.path.abspath(path)
    for _ in range(3):
        xml = os.path.join(p, "MeasurementProtocol.xml")
        if os.path.isfile(xml):
            try:
                with open(xml, "r", encoding="utf-8", errors="ignore") as fh:
                    m = re.search(r'Interval="P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)?"', fh.read())
            except OSError:
                return None
            if not m:
                return None
            d, h, mi, s = (float(g or 0) for g in m.groups())
            return (d * 86400 + h * 3600 + mi * 60 + s) or None
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def time_points(path: str, index, key):
    """Times of field `key`: ``(elapsed {T: seconds since the field's first T}, clock {T: datetime} or None, source)``.

    Measured: the DateTimeOriginal of each time point's first plane (lowest channel, lowest Z) of this field -- raw
    planes only. Otherwise nominal: protocol interval x (T - first T), and `source` says so. (None, None, reason) if
    neither is available; measured and nominal values are never mixed."""
    times = sorted(index[key])
    firsts = {}
    for t in times:
        c = min(index[key][t])
        firsts[t] = index[key][t][c][0][1]
    if all(isinstance(r, str) for r in firsts.values()):
        with ThreadPoolExecutor(max_workers=16) as ex:
            got = dict(zip(times, ex.map(acquisition_time, [firsts[t] for t in times])))
        if all(got.values()):
            return ({t: (got[t] - got[times[0]]).total_seconds() for t in times}, got,
                    "time stamps stored in the image files")
    step = protocol_interval_s(path)
    if step:
        return ({t: (t - times[0]) * step for t in times}, None,
                f"nominal: protocol interval {step / 60:g} min (not measured)")
    return None, None, "no time information found"


def format_elapsed(seconds: float, span: float = None) -> str:
    """'00:20 h', '2 d 03:40' (series of 100 h and more), or '04:10 min' for series shorter than an hour."""
    span = seconds if span is None else span
    if span < 3600:
        m, s = divmod(int(round(seconds)), 60)
        return f"{m:02d}:{s:02d} min"
    total = int((seconds + 30) // 60)
    h, m = divmod(total, 60)
    if span >= 360000:
        d, h = divmod(h, 24)
        return f"{d} d {h:02d}:{m:02d}"
    return f"{h:02d}:{m:02d} h"


# ----------------------------
# Plane cache
# ----------------------------

# ----------------------------
# Compressed stacks: reach a page without walking the file again for every plane
# ----------------------------
# A TIFF's page headers (IFDs) form a chain: page n is only found through pages 0..n-1. Each hop is a small random read
# (0.1-0.3 s on the share when not cached), so the positions found are remembered per file version: in memory, and in a
# small JSON file per stack on THIS computer (page_cache_dir; nothing is written beside the data), so that a later
# session starts with them. The disk copy is only a head start: any problem with it is ignored.

_CHAIN_SAVE_EVERY = 20   # hops between saves while walking, so closing the window loses little

_CHAINS: Dict[tuple, "_Chain"] = {}
_CHAINS_LOCK = threading.Lock()
_DECODERS = ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4))   # own pool: PlaneCache's threads call into it
_BLOCK_CODECS = (5, 8, 32773, 32946, 50000)   # LZW, deflate (2 codes), PackBits, zstd: segments decode on their own


class _Chain:
    def __init__(self, fh):
        head = fh.read(16)
        bo = {b"II": "<", b"MM": ">"}[head[:2]]
        version = struct.unpack(bo + "H", head[2:4])[0]
        if version == 42:      # classic TIFF: 2-byte tag count, 12 bytes per tag, 4-byte offsets
            self.count, self.tag, self.off = bo + "H", 12, bo + "I"
            first = struct.unpack(self.off, head[4:8])[0]
        elif version == 43:    # BigTIFF
            self.count, self.tag, self.off = bo + "Q", 20, bo + "Q"
            first = struct.unpack(self.off, head[8:16])[0]
        else:
            raise ValueError(f"unknown TIFF version {version}")
        self.offsets = [first]
        self.complete = False
        self.lock = threading.Lock()
        self.key = None            # (path, size, mtime_ns) of the file version, set by _chain
        self.saved = (1, False)    # (number of positions, complete) of the copy on disk

    def step(self, fh) -> None:
        """Follow the last known page header to the next one (call with `lock` held)."""
        at, n_count = self.offsets[-1], struct.calcsize(self.count)
        fh.seek(at)
        buf = fh.read(4096)
        end = n_count + struct.unpack(self.count, buf[:n_count])[0] * self.tag
        need = end + struct.calcsize(self.off)
        if need > len(buf):
            fh.seek(at)
            buf = fh.read(need)
        nxt = struct.unpack(self.off, buf[end:need])[0]
        if nxt == 0:
            self.complete = True
        elif nxt in self.offsets:
            raise ValueError("page headers form a loop")
        else:
            self.offsets.append(nxt)


def page_cache_dir() -> Optional[str]:
    """Folder of the page-position files: %CQ1_PAGE_CACHE% ("off" = none is read or written), else
    %LOCALAPPDATA%\\CQ1_StackBrowser\\page_cache. A few KB per stack file; the folder may be deleted at any time."""
    own = os.environ.get("CQ1_PAGE_CACHE")
    if own is not None:
        return None if own.strip().lower() in ("", "off") else own
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, "CQ1_StackBrowser", "page_cache") if base else None


def _chain_file(path: str) -> Tuple[Optional[str], str]:
    """(cache file of `path` or None, the normalised path stored in it)."""
    norm = os.path.normcase(os.path.abspath(path))
    d = page_cache_dir()
    return (os.path.join(d, hashlib.sha1(norm.encode("utf-8")).hexdigest() + ".json") if d else None), norm


def _load_chain(ch: _Chain) -> None:
    """Take over the positions saved for exactly this file version (path, size, modification time, TIFF kind and first
    page); anything else, including a damaged entry, is ignored."""
    try:
        cache, norm = _chain_file(ch.key[0])
        if not cache:
            return
        with open(cache, "r", encoding="utf-8") as fh:
            e = json.load(fh)
        off = e["offsets"]
        if (e["version"] != 1 or e["path"] != norm or e["size"] != ch.key[1] or e["mtime_ns"] != ch.key[2]
                or e["tiff"] != [ch.count, ch.tag] or not off or off[0] != ch.offsets[0]
                or not all(type(o) is int and 0 < o < ch.key[1] for o in off) or len(set(off)) != len(off)):
            return
        ch.offsets, ch.complete = list(off), e["complete"] is True
        ch.saved = (len(off), ch.complete)
    except Exception:
        pass


def _save_chain(ch: _Chain) -> None:
    """Write the positions known now (only if there are more than on disk). Temporary file + rename, so a second process
    never reads half a file."""
    try:
        with ch.lock:
            off, complete = list(ch.offsets), ch.complete
        cache, norm = _chain_file(ch.key[0])
        if not cache or (len(off), complete) <= ch.saved:
            return
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        tmp = f"{cache}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(dict(version=1, path=norm, size=ch.key[1], mtime_ns=ch.key[2], tiff=[ch.count, ch.tag],
                               complete=complete, offsets=off), fh, separators=(",", ":"))
            os.replace(tmp, cache)
            ch.saved = (len(off), complete)
        finally:
            if os.path.isfile(tmp):
                os.remove(tmp)
    except Exception:
        pass


def _chain(path: str) -> _Chain:
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime_ns)   # a rewritten file gets a new chain
    with _CHAINS_LOCK:
        ch = _CHAINS.get(key)
    if ch is None:
        with open(path, "rb", buffering=0) as fh:
            new = _Chain(fh)
        new.key = key
        _load_chain(new)
        with _CHAINS_LOCK:
            ch = _CHAINS.setdefault(key, new)
    return ch


def find_pages(path: str, upto: int = None, stop: threading.Event = None) -> _Chain:
    """Find the page headers of `path` up to page `upto` (None: all of them), continuing where an earlier call or
    another thread got to. `stop` ends a background walk early."""
    ch = _chain(path)
    done = lambda: ch.complete or (upto is not None and len(ch.offsets) > upto)  # noqa: E731
    if not done():
        try:
            with open(path, "rb", buffering=0) as fh:
                while not (stop is not None and stop.is_set()):
                    with ch.lock:  # held for one hop only, so a reader and the background walk advance together
                        if done():
                            break
                        ch.step(fh)
                    if len(ch.offsets) - ch.saved[0] >= _CHAIN_SAVE_EVERY:
                        _save_chain(ch)
        finally:
            _save_chain(ch)
    return ch


def _decode_page(path: str, page: int) -> np.ndarray:
    """Page `page` of `path`: jump to its header, read its compressed data as ONE block, decode the strips / tiles in
    parallel. Anything unusual (other codec, planar, scattered data) is left to tifffile's own reader for that page."""
    offsets = find_pages(path, page).offsets
    with TiffFile(path) as tf:
        tf.filehandle.seek(offsets[page])
        pg = TiffPage(tf, page)
        at, n = np.asarray(pg.dataoffsets, np.int64), np.asarray(pg.databytecounts, np.int64)
        if (int(pg.compression) not in _BLOCK_CODECS or pg.samplesperpixel != 1 or len(pg.shape) != 2
                or not len(n) or n.min() <= 0):
            return pg.asarray()
        lo, hi = int(at.min()), int((at + n).max())
        if hi - lo > 1.1 * int(n.sum()) + 65536:   # scattered data: one block would read far more than needed
            return pg.asarray()
        tf.filehandle.seek(lo)
        block = tf.filehandle.read(hi - lo)
        out = np.empty(pg.shape, pg.dtype.newbyteorder("="))

        def put(i):
            a = int(at[i]) - lo
            seg, where, _shape = pg.decode(block[a:a + int(n[i])], i)
            y, x = where[-3], where[-2]
            h, w = min(seg.shape[1], out.shape[0] - y), min(seg.shape[2], out.shape[1] - x)   # edge tiles are padded
            out[y:y + h, x:x + w] = seg[0, :h, :w, 0]

        list(_DECODERS.map(put, range(len(n))))
        return out


def _read_plane(ref) -> np.ndarray:
    """Read one plane: `ref` is a single-plane file path, or a stack plane ref from `_index_one_stack`."""
    if isinstance(ref, str):
        # fetch the file in ONE read and decode from memory: tifffile on the share asks for header, tags and ~40 strips
        # one after the other (1.5-2.1 s against 0.3-0.8 s per 500 px plane, measured 2026-11-26)
        with _open_whole(ref) as tf:
            if len(tf.pages) == 1:
                return tf.pages[0].asarray()
        return imread(ref)
    path, page, offset, yx, dtype = ref
    if offset is None:  # compressed / non-contiguous
        try:
            arr = _decode_page(path, page)
            if arr.shape == tuple(yx):
                return arr
        except Exception:
            pass        # fall back to the plain reader below (which reports a real file problem)
        with TiffFile(path) as tf:
            return tf.pages[page].asarray()
    dt = np.dtype(dtype)
    with open(path, "rb") as fh:
        fh.seek(offset)
        buf = fh.read(int(np.prod(yx)) * dt.itemsize)
    return np.frombuffer(buf, dtype=dt).reshape(yx).astype(dt.newbyteorder("="), copy=False)


class PlaneCache:
    """Thread-safe LRU of decoded planes keyed by plane ref, capped by total bytes."""

    def __init__(self, max_mb: int = None):
        self.max_bytes = (CACHE_MB if max_mb is None else max_mb) * 1024 * 1024
        self._d: "OrderedDict[object, np.ndarray]" = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._busy: Dict[object, threading.Event] = {}   # planes / MIPs being read right now (never read one twice at once)
        self._wanted: set = set()              # MIP keys a caller is waiting for (a read-ahead must then finish them)
        self._pool = ThreadPoolExecutor(max_workers=IO_THREADS)
        self._pf: list = []                    # queued prefetch futures (see cancel_prefetch)
        self._pf_lock = threading.Lock()

    def _put(self, key, arr: np.ndarray) -> None:
        with self._lock:
            if key not in self._d:
                self._d[key] = arr
                self._bytes += arr.nbytes
                while self._bytes > self.max_bytes and len(self._d) > 1:
                    _, old = self._d.popitem(last=False)
                    self._bytes -= old.nbytes

    def get(self, path) -> np.ndarray:
        while True:
            with self._lock:
                arr = self._d.get(path)
                if arr is not None:
                    self._d.move_to_end(path)
                    return arr
                busy = self._busy.get(path)
                if busy is None:
                    busy = self._busy[path] = threading.Event()
                    break
            busy.wait()        # another thread (a prefetch) is reading it: then take it from the cache
        try:
            arr = _read_plane(path)
            self._put(path, arr)
            return arr
        finally:
            with self._lock:
                self._busy.pop(path, None)
            busy.set()

    def get_many(self, paths: List[str]) -> List[np.ndarray]:
        """Read `paths` in parallel (network shares benefit a lot from this)."""
        return list(self._pool.map(self.get, paths))

    def get_now(self, paths: List) -> List[np.ndarray]:
        """`get_many` for what is about to be shown (the channels of one view): own threads per call, so it never queues
        behind prefetch reads or behind the reads of a view the user has already left."""
        if len(paths) < 2:
            return [self.get(p) for p in paths]
        with ThreadPoolExecutor(max_workers=min(len(paths), IO_THREADS)) as ex:
            return list(ex.map(self.get, paths))

    def get_mip(self, refs: List, stop=None) -> Optional[np.ndarray]:
        """Max over the planes `refs` (a field's Z planes) without caching the planes themselves and with a running max
        (memory stays at ~2 planes + one chunk in flight, not 40 planes stacked); only the resulting MIP is cached, so
        switching MIP on/off again is instant and the plane cache is not flushed by one MIP.

        One MIP is never computed twice at once: a second caller waits for the first (2026-11-28: quick channel ticks
        read the same stack several times side by side).

        `stop` (a function) marks a background read-ahead: it returns None at once if the MIP is already being computed,
        and gives up (None) between chunks once `stop()` is true, unless a caller is waiting for this MIP by then."""
        key = self.mip_key(refs)
        while True:
            with self._lock:
                hit = self._d.get(key)
                if hit is not None:
                    self._d.move_to_end(key)
                    return hit
                busy = self._busy.get(key)
                if busy is None:
                    busy = self._busy[key] = threading.Event()
                    break
                if stop is not None:
                    return None
                self._wanted.add(key)
            busy.wait()        # then take it from the cache (or compute it here if that other read failed / gave up)
        try:
            out = None
            chunk = max(2, IO_THREADS if stop is not None else IO_THREADS * 2)   # read-ahead: gives way sooner

            def plane(r):   # a plane already in the cache is not read again (2026-11-27: the in-focus MIP after its energy pass)
                with self._lock:
                    hit = self._d.get(r)
                return hit if hit is not None else _read_plane(r)
            for i in range(0, len(refs), chunk):
                if stop is not None and stop():
                    with self._lock:
                        if key not in self._wanted:
                            return None
                for arr in self._pool.map(plane, refs[i:i + chunk]):
                    if out is None:
                        out = np.array(arr)            # own, writable copy
                    else:
                        np.maximum(out, arr, out=out)
            self._put(key, out)
            return out
        finally:
            with self._lock:
                self._busy.pop(key, None)
                self._wanted.discard(key)
            busy.set()

    @staticmethod
    def mip_key(refs: List) -> tuple:
        """The cache key of `get_mip(refs)`."""
        return ("mip", refs[0], refs[-1], len(refs))

    def has(self, key) -> bool:
        """True if `key` (a plane ref or a get_mip key) is cached; does not change the LRU order."""
        with self._lock:
            return key in self._d

    def prefetch(self, paths: List) -> None:
        """Read `paths` into the cache in the background (skips what is cached already)."""
        with self._lock:
            todo = [p for p in dict.fromkeys(paths) if p not in self._d]
        with self._pf_lock:
            self._pf = [f for f in self._pf if not f.done()]
            self._pf += [self._pool.submit(self.get, p) for p in todo]

    def cancel_prefetch(self) -> None:
        """Drop prefetch reads that have not started yet. Called when the user moves on: a stale queue would otherwise
        keep the read threads busy and make the NEXT image wait behind guesses about the previous one."""
        with self._pf_lock:
            for f in self._pf:
                f.cancel()
            self._pf = []

    @property
    def used_mb(self) -> float:
        return self._bytes / 1024 / 1024
