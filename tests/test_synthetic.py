"""Smoke test on a made-up CQ1 run (no real data needed).

    python tests/test_synthetic.py

Writes a tiny run folder (Image\\W0001F000nT0001Z00zC0c.tif: 1 well, 2 fields, 5 Z, 2 channels) into a temporary folder,
then checks:
  1. the data layer finds every plane and reads it back unchanged;
  2. the vendored cq1map package is the one inside this repository;
  3. (if a display is available) the window opens the run, shows an image, switches MIP, Ortho, all images and 'clean'
     without an error, and closes. Windows are placed off-screen.
Ends with "synthetic test ok".
"""
import os
import re
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

import numpy as np  # noqa: E402
import tifffile  # noqa: E402

N_FIELDS, N_Z, N_C, SIZE = 2, 5, 2, 96


def make_run(root):
    img = os.path.join(root, "Image")
    os.makedirs(img)
    rng = np.random.default_rng(0)
    planes = {}
    yy, xx = np.mgrid[:SIZE, :SIZE]
    for f in range(1, N_FIELDS + 1):
        for z in range(1, N_Z + 1):
            for c in range(1, N_C + 1):
                blob = np.exp(-((yy - 30 * c) ** 2 + (xx - 20 * f - 10 * z) ** 2) / 60.0)
                a = (200 + 3000 * blob * (1 + (z == 3)) + rng.normal(0, 20, blob.shape)).clip(0, 65535).astype(np.uint16)
                name = f"W0001F{f:04d}T0001Z{z:03d}C{c}.tif"
                tifffile.imwrite(os.path.join(img, name), a)
                planes[(f, z, c)] = a
    return planes


def check_data_layer(run, planes):
    import cq1_data
    index = cq1_data.build_index(cq1_data.resolve_image_dir(run))
    assert sorted(index) == [(1, f) for f in range(1, N_FIELDS + 1)], sorted(index)
    n = 0
    for (w, f), tdict in index.items():
        for t, cdict in tdict.items():
            for c, zlist in cdict.items():
                for z, path in zlist:
                    assert np.array_equal(cq1_data._read_plane(path), planes[(f, z, c)]), path
                    n += 1
    assert n == N_FIELDS * N_Z * N_C, n
    print(f"data layer ok: {n} planes")


def check_vendored():
    import cq1map
    from cq1map import acquisition, pretty  # noqa: F401
    where = os.path.dirname(os.path.abspath(cq1map.__file__))
    assert os.path.normcase(where) == os.path.normcase(os.path.join(REPO, "cq1map")), where
    print("vendored cq1map ok:", where)


def check_icon():
    import cq1_icon
    with open(os.path.join(REPO, "assets", "logo_32.png"), "rb") as f:
        assert cq1_icon.png_bytes(32) == f.read(), "window icon is not assets/logo_32.png"
    print("icon ok")


def check_window(run):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError as e:
        print("no display, window test skipped:", e)
        return
    geometry = tk.Wm.wm_geometry

    def away(self, new=None):   # every window off-screen
        if new is None:
            return geometry(self)
        return geometry(self, re.sub(r"[+-]-?\d+[+-]-?\d+$", "", new) + "+4000+4000")
    tk.Wm.wm_geometry = tk.Wm.geometry = away
    root.geometry("+4000+4000")

    import stack_browser as sb
    assert not hasattr(sb.StackBrowser, "_open_napari") and not hasattr(sb.StackBrowser, "_open_cq1map")
    errors = []
    root.report_callback_exception = lambda *a: errors.append(a)
    app = sb.StackBrowser(root, run)

    def pump(timeout=60):
        t0 = time.time()
        while time.time() - t0 < timeout:
            root.update()
            s = app.status_var.get()
            if getattr(app, "_im", None) is not None and "oading" not in s:
                return
            time.sleep(0.02)
        raise SystemExit(f"timeout, status: {app.status_var.get()}")

    pump()
    assert app.channels and len(app.channels) == N_C, app.channels
    steps = [("MIP", lambda: (app.mip_var.set(True), app._render())),
             ("Ortho", lambda: app._set_view("ortho")),
             ("all images", lambda: app._set_view("all")),
             ("single", lambda: app._set_view("single")),
             ("clean", lambda: (app.clean_var.set(True), app._render())),
             ("next field", lambda: app._step_list(1))]
    for label, action in steps:
        action()
        pump()
        print(f"  {label:12} | {app.status_var.get()[:100]}")
    root.destroy()
    assert not errors, errors
    print("window ok")


def main():
    tmp = tempfile.mkdtemp(prefix="cq1_viewer_test_")
    try:
        run = os.path.join(tmp, "20260101T000000_synthetic")
        planes = make_run(run)
        check_vendored()
        check_data_layer(run, planes)
        check_icon()
        check_window(run)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("synthetic test ok")


if __name__ == "__main__":
    main()
