"""MIPs kept on this computer ON REQUEST (button 'Keep for fast reopening', 2026-11-29; same idea as the sibling browser).

Nothing is written unless the button is pressed. %LOCALAPPDATA%\\CQ1_StackBrowser\\kept_mips holds one file per kept MIP
(exact uint16 values, zlib-packed) and, for clean + MIP, a small record of the in-focus window that was chosen
(*.win.json), so that another session needs no pass over all planes. No size limit; removed with the button or by deleting
the folder.

A copy is named by the paths of the FIRST and LAST plane (and the number of planes) and holds their file size and date:
if one of those two files has changed, the copy is not used. (The planes in between are not checked: asking the server
for every file would cost as much as the speed-up gains.) `exists()` only looks on this computer; the size and date are
checked when the copy is loaded.
"""
import hashlib
import json
import os
import threading
import zlib
from typing import Dict, Optional

import numpy as np

_BASE = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
KEEP_DIR = os.path.join(_BASE, "CQ1_StackBrowser", "kept_mips")
_MAGIC = b"CQ1MIP1\n"
_STAMPS: Dict[str, Optional[list]] = {}   # source file -> [size, mtime], asked once per session


def _split(ref):
    """(file, page) of a plane ref (a plane file path, or a stack plane tuple (path, page, ...))."""
    return (ref, "") if isinstance(ref, str) else (ref[0], ref[1])


def _ends(refs) -> str:
    (a, pa), (b, pb) = _split(refs[0]), _split(refs[-1])
    return f"{os.path.normcase(os.path.abspath(a))}|{pa}|{os.path.normcase(os.path.abspath(b))}|{pb}|{len(refs)}"


def _stamp(path: str) -> Optional[list]:
    s = _STAMPS.get(path)
    if s is None:
        try:
            st = os.stat(path)
            s = _STAMPS[path] = [int(st.st_size), int(st.st_mtime)]
        except OSError:
            return None
    return s


def _stamps(refs) -> Optional[list]:
    s = [_stamp(_split(refs[0])[0]), _stamp(_split(refs[-1])[0])]
    return None if None in s else s


def _file(text: str, ext: str) -> str:
    return os.path.join(KEEP_DIR, hashlib.sha1(text.encode("utf-8")).hexdigest()[:32] + ext)


def mip_path(refs) -> str:
    return _file("mip|" + _ends(refs), ".mip")


def exists(key) -> bool:
    """True if there is a copy for the cache key `key` = ("mip", first ref, last ref, number of planes). Local look only."""
    if not (isinstance(key, tuple) and len(key) == 4 and key[0] == "mip"):
        return False
    refs = [key[1]] + [None] * (key[3] - 2) + [key[2]] if key[3] > 1 else [key[1]]
    return os.path.isfile(mip_path(refs))


def load(refs) -> Optional[np.ndarray]:
    """The kept MIP of `refs`, or None (not kept, damaged, or its first / last source file has changed)."""
    path = mip_path(refs)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            b = f.read()
        if not b.startswith(_MAGIC):
            return None
        head_end = b.index(b"\n", len(_MAGIC))
        head = json.loads(b[len(_MAGIC):head_end].decode("ascii"))
        if head["source"] != _stamps(refs):
            return None
        raw = bytearray(zlib.decompress(b[head_end + 1:]))
        dt, shape = np.dtype(head["dtype"]), tuple(head["shape"])
        if len(raw) != int(np.prod(shape)) * dt.itemsize:
            return None
        return np.frombuffer(raw, dtype=dt).reshape(shape)
    except Exception:
        return None


def keep(refs, a: np.ndarray) -> int:
    """Keep the MIP `a` of `refs`. -> bytes newly written (0: a good copy is there already). Raises if it cannot be kept."""
    if load(refs) is not None:
        return 0
    source = _stamps(refs)
    if source is None:
        raise OSError(f"cannot ask for the size and date of {_split(refs[0])[0]}")
    a = np.ascontiguousarray(a)
    body = zlib.compress(a.tobytes(), 1)
    head = json.dumps({"dtype": a.dtype.str, "shape": list(a.shape), "source": source}).encode("ascii")
    os.makedirs(KEEP_DIR, exist_ok=True)
    path = mip_path(refs)
    tmp = f"{path}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(_MAGIC + head + b"\n" + body)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):   # only after a failed write
            os.remove(tmp)
    return len(_MAGIC) + len(head) + 1 + len(body)


def window_path(zl: dict, n: int) -> str:
    """Record of the in-focus window of `n` planes chosen on the stacks `zl` = {channel: [plane refs]} (all shown channels)."""
    return _file(f"win{int(n)}|" + "|".join(f"{c}:{_ends(zl[c])}" for c in sorted(zl)), ".win.json")


def window_load(zl: dict, n: int) -> Optional[tuple]:
    path = window_path(zl, n)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if d["source"] != [_stamps(zl[c]) for c in sorted(zl)]:
            return None
        return int(d["z0"]), int(d["z1"])
    except Exception:
        return None


def keep_window(zl: dict, n: int, win) -> None:
    source = [_stamps(zl[c]) for c in sorted(zl)]
    if None in source:
        raise OSError("cannot ask for the size and date of the source files")
    os.makedirs(KEEP_DIR, exist_ok=True)
    with open(window_path(zl, n), "w", encoding="utf-8") as f:
        json.dump({"z0": int(win[0]), "z1": int(win[1]), "source": source}, f)


def total() -> tuple:
    """(number of kept MIPs, bytes of all files) in KEEP_DIR."""
    try:
        files = [e for e in os.scandir(KEEP_DIR) if e.is_file()]
    except OSError:
        return 0, 0
    return sum(e.name.endswith(".mip") for e in files), sum(e.stat().st_size for e in files)
