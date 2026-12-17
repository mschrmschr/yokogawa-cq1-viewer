"""Temporary store of 'Load all + play' for a time course that does not fit in memory (2026-11-29).

One temporary file per opened folder, in the Windows temp folder. It is made with `tempfile.TemporaryFile`, so Windows
deletes it when it is closed: another folder is opened, the browser is closed, and also if the browser is killed or
crashes. Nothing is kept for a later session. Pictures are stored as they are (full size, no compression).
Used by stack_browser.py only; cq1_data.PlaneCache is unchanged.
"""
import os
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import numpy as np

import keep_mips
from cq1_data import PlaneCache

KEEP_FREE = 5 * 1024 ** 3   # bytes that stay free on the disk of the temp folder


def room(need: int, folder: Optional[str] = None):
    """May `need` more bytes be written to the temp folder? -> (True, "") or (False, why)."""
    folder = os.path.abspath(folder or tempfile.gettempdir())
    if os.name == "nt":
        import ctypes
        drive = os.path.splitdrive(folder)[0] + "\\"
        if ctypes.windll.kernel32.GetDriveTypeW(drive) not in (3, 6):   # fixed disk or RAM disk
            return False, f"the temp folder {folder} is not on a disk of this computer"
    free = shutil.disk_usage(folder).free
    if need > free - KEEP_FREE:
        return False, (f"the temp folder's disk has {free / 1024 ** 3:.1f} GB free, {need / 1024 ** 3:.1f} GB are needed and "
                       f"{KEEP_FREE / 1024 ** 3:.0f} GB are kept free")
    return True, ""


class TempStore:
    """Arrays by cache key in one temporary file (appended, never rewritten). Thread-safe; after close() it is empty."""

    def __init__(self, folder: Optional[str] = None):
        self._f = tempfile.TemporaryFile(prefix="cq1_play_", dir=folder, buffering=0)
        self.path = self._f.name
        self._lock = threading.Lock()
        self._at: dict = {}   # key -> (offset, shape, dtype)
        self.bytes = 0

    def has(self, key) -> bool:
        with self._lock:
            return key in self._at

    def save(self, key, arr: np.ndarray) -> None:
        a = np.ascontiguousarray(arr, dtype=arr.dtype.newbyteorder("="))
        view = memoryview(a).cast("B")
        with self._lock:
            if self._f.closed or key in self._at:
                return
            self._f.seek(self.bytes)
            done = 0
            while done < view.nbytes:
                done += self._f.write(view[done:])
            self._at[key] = (self.bytes, a.shape, a.dtype)
            self.bytes += view.nbytes

    def load(self, key) -> Optional[np.ndarray]:
        with self._lock:
            entry = self._at.get(key)
            if entry is None or self._f.closed:
                return None
            offset, shape, dtype = entry
            out = np.empty(shape, dtype)
            view = memoryview(out).cast("B")
            self._f.seek(offset)
            done = 0
            while done < view.nbytes:
                k = self._f.readinto(view[done:])
                if not k:
                    raise OSError(f"temporary file {self.path} is shorter than expected")
                done += k
            return out

    def close(self) -> None:
        with self._lock:
            self._at.clear()
            self.bytes = 0
            self._f.close()   # Windows deletes the file here


class PlayCache(PlaneCache):
    """PlaneCache that looks in the temporary store of 'Load all', and for a MIP also among the copies kept on request
    (keep_mips.py), before it reads from the source folder."""

    temp: Optional[TempStore] = None
    kept_hits = 0   # MIPs served from a kept copy (status line / tests)

    def _from_temp(self, key) -> Optional[np.ndarray]:
        store = self.temp
        if store is None or PlaneCache.has(self, key):
            return None
        arr = store.load(key)
        if arr is not None:
            self._put(key, arr)   # the RAM cache keeps its size limit; the oldest pictures leave it
        return arr

    def get(self, path) -> np.ndarray:
        arr = self._from_temp(path)
        return arr if arr is not None else super().get(path)

    def get_mip(self, refs, stop=None) -> Optional[np.ndarray]:
        key = self.mip_key(refs)
        arr = self._from_temp(key)
        if arr is None and not PlaneCache.has(self, key):
            arr = keep_mips.load(refs)
            if arr is not None:
                self.kept_hits += 1
                self._put(key, arr)
        return arr if arr is not None else super().get_mip(refs, stop=stop)

    def has(self, key) -> bool:
        """True if reading `key` needs no access to the planes in the source folder (in memory, in the temporary file,
        or a kept MIP copy)."""
        return self.ready(key) or keep_mips.exists(key)

    def ready(self, key) -> bool:
        """True if `key` is in memory or in the temporary file of this session."""
        store = self.temp
        return PlaneCache.has(self, key) or (store is not None and store.has(key))

    def load_ahead(self, stacks, wanted) -> None:
        """Play T: bring the kept copies of `stacks` (plane refs of each MIP, next picture first) into memory in the
        background, four at a time (a copy needs two questions to the server, up to ~1 s); never computes a MIP.
        `wanted()` false = stop."""
        if self._ahead_pool is None:
            self._ahead_pool = ThreadPoolExecutor(max_workers=4)
        for refs in stacks:
            key = self.mip_key(refs)
            if key in self._ahead_busy or PlaneCache.has(self, key):
                continue
            self._ahead_busy.add(key)

            def job(refs=refs, key=key):
                try:
                    if wanted() and not PlaneCache.has(self, key):
                        arr = keep_mips.load(refs)
                        if arr is not None:
                            self.kept_hits += 1
                            self._put(key, arr)
                except Exception:
                    pass   # only a head start: showing the picture loads or computes it
                finally:
                    self._ahead_busy.discard(key)
            self._ahead_pool.submit(job)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._ahead_pool = None
        self._ahead_busy: set = set()

    def drop_temp(self) -> None:
        store, self.temp = self.temp, None
        if store is not None:
            store.close()
