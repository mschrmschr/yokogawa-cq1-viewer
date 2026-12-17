# file: compare_view.py
"""Compare view of the Stack Browser (2026-12-07, user: compare view "yes"): the field on screen on the left, the same field
number of another well, or of a second run, on the right. Same channels, colours, tone and contrast; Z / MIP follows the main
controls; zoom and pan move together (both panels share their axes, in um when the pixel size is known).

Contrast: locked values when 'lock' is on, otherwise the low / high % of the LEFT picture, used for BOTH. So the two sides are
always on one scale. Display only; marks, crops, montage frames and exports belong to the normal views.

The panel takes the place of the main picture. The browser calls `refresh()` with everything read on the Tk thread; reading and
composing happen in a worker, the result comes back through the browser's message queue (`on_result`)."""
from __future__ import annotations

import os
import re
import threading
import tkinter as tk
from tkinter import filedialog, ttk

import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from mpl_toolkits.axes_grid1.anchored_artists import AnchoredSizeBar


class CompareView:
    def __init__(self, app, sb, parent):
        """`app` = the browser, `sb` = its stack_browser module, `parent` = the frame that holds the main picture."""
        self.app, self.sb = app, sb
        T = sb.T
        self.frame = tk.Frame(parent, bg=T["bg"])
        bar = ttk.Frame(self.frame)
        bar.pack(side="top", fill="x", pady=(0, 3))
        ttk.Label(bar, text="Right side: well").pack(side="left")
        self.well_var = tk.StringVar()
        self.well_cb = ttk.Combobox(bar, textvariable=self.well_var, state="readonly", width=22, style="Slim.TCombobox")
        self.well_cb.pack(side="left", padx=(4, 10))
        self.well_cb.bind("<<ComboboxSelected>>", lambda e: self._pick_well())
        ttk.Button(bar, text="Other run...", style="Grey.TButton", command=self._pick_run).pack(side="left")
        self.same_btn = ttk.Button(bar, text="Back to this run", style="Grey.TButton", command=self._same_run)
        self.run_label = ttk.Label(bar, text="", style="Muted.TLabel")
        self.run_label.pack(side="left", padx=(8, 0))
        self.fig = Figure(facecolor=T["image_bg"])
        self.axes = self.fig.subplots(1, 2, sharex=True, sharey=True)
        self.fig.subplots_adjust(left=0.003, right=0.997, bottom=0.003, top=0.955, wspace=0.012)
        self.canvas = FigureCanvasTkAgg(self.fig, master=self.frame)
        w = self.canvas.get_tk_widget()
        w.configure(bg=T["image_bg"], highlightthickness=0)
        w.pack(side="top", fill="both", expand=True)
        w.bind("<Button-1>", lambda e: w.focus_set(), add="+")
        self.canvas.mpl_connect("scroll_event", self._scroll)
        self.canvas.mpl_connect("button_press_event", self._press)
        self.canvas.mpl_connect("button_release_event", lambda e: setattr(self, "_pan", None))
        self.canvas.mpl_connect("motion_notify_event", self._motion)
        self._pan = None
        self.well = None          # chosen well of the right side; None = the first other well
        self._ids = {}            # run folder -> {well number: plate name}
        self.other = None         # second run: dict(path, index, proj, voxel, names); None = this run
        self._loading = None      # path of a second run being read
        self._gen = 0
        self._full = None         # full view (xlim, ylim) of the picture on screen
        self._shape = None        # what the axes were built for: a change resets the zoom
        self.last = None          # what is on screen (tests): dict(left, right, ranges)

    # ---- the right side's source ----
    def _source(self) -> dict:
        a = self.app
        return self.other or dict(path=a._loaded_path, index=a.index, proj=a.proj, voxel=a.voxel, names=a.ch_names)

    def reset(self) -> None:
        """The main window opened another folder."""
        self.well, self.other, self._loading, self._shape = None, None, None, None
        self._gen += 1

    def _pick_well(self) -> None:
        m = re.search(r"W(\d+)", self.well_var.get())
        if m:
            self.well = int(m.group(1))
            self.app._render()

    def _same_run(self) -> None:
        self.other, self._loading, self.well, self._shape = None, None, None, None
        self.app._render()

    def _pick_run(self) -> None:
        d = filedialog.askdirectory(initialdir=os.path.dirname(self.app._loaded_path) or None,
                                    title="Run to show on the right side")
        if d:
            self.open_run(os.path.normpath(d))

    def open_run(self, path: str) -> None:
        self._loading = path
        self.run_label.configure(text=f"reading {os.path.basename(path)} ...")
        app, sb = self.app, self.sb

        def work():
            try:
                index, names, _sources, _mode, proj = sb.build_source(path)
                if not index:
                    raise ValueError("no CQ1 images found there")
                voxel = sb.tile_scan.read_voxel_size(path, index) if sb.tile_scan else None
                app._results.put(("compare_run", path, dict(path=path, index=index, proj=proj, voxel=voxel, names=names), None))
            except Exception as e:
                app._results.put(("compare_run", path, None, e))
        threading.Thread(target=work, daemon=True).start()

    def on_run(self, path, source, error) -> None:
        if path != self._loading:
            return
        self._loading = None
        if error is not None:
            self.run_label.configure(text="")
            self.app.status_var.set(f"Compare: {os.path.basename(path)} could not be opened: {error}")
            return
        self.other, self.well, self._shape = source, None, None
        self.app._render()

    def _well_ids(self, source) -> dict:
        """{CQ1 well number: plate name} of the run of `source` (read once per run); {} for slide runs / no plate data."""
        path = source["path"]
        if path not in self._ids:
            try:
                import plate_view
                run = plate_view.find_run(path)
                plate = plate_view.load_plate(run) if run else None
                self._ids[path] = {} if plate is None or plate.slides else {n: w.name for n, w in plate.wells.items()}
            except Exception:
                self._ids[path] = {}   # no readable plate file: the W number alone
        return self._ids[path]

    # ---- rendering ----
    def right_key(self, key):
        """The right side's (well, field): the chosen well (default: the first other one), the same field number; that well's
        first field when it has no such number."""
        src = self._source()
        wells = sorted({w for w, _f in src["index"]})
        if self.well in wells:
            well = self.well
        else:
            others = [w for w in wells if w != key[0]] if self.other is None else []
            same = key[0] in wells and self.other is not None
            well = key[0] if same else (others[0] if others else wells[0])
        fields = sorted(f for w, f in src["index"] if w == well)
        return well, (key[1] if key[1] in fields else fields[0])

    def refresh(self) -> None:
        """Read the settings on the Tk thread, then read and compose both pictures in a worker."""
        app, sb = self.app, self.sb
        key = app._current_key()
        if key is None or key not in app.index:
            return
        src = self._source()
        wells = sorted({w for w, _f in src["index"]})
        rkey = self.right_key(key)
        ids = self._well_ids(src)
        both = lambda w: (f"{ids[w]}  " if w in ids else "") + f"W{w:04d}"  # noqa: E731
        label = lambda w: f"{both(w)} ({sum(1 for k in src['index'] if k[0] == w)} fields)"  # noqa: E731
        self.well_cb["values"] = [label(w) for w in wells]
        self.well_var.set(label(rkey[0]))
        if self.other is None:
            self.run_label.configure(text="same run")
            self.same_btn.pack_forget()
        else:
            self.run_label.configure(text=os.path.basename(self.other["path"]))
            if not self.same_btn.winfo_ismapped():
                self.same_btn.pack(side="left", padx=(8, 0), before=self.run_label)
        chans = [c for c in app.channels if app.ch_vars[c].get()]
        if not chans:
            app.status_var.set("Compare: tick at least one channel.")
            return
        ti = app.t_var.get()
        mip, zi = app.mip_var.get(), app.z_var.get()
        left = dict(path=app._loaded_path, index=app.index, proj=app.proj, voxel=app.voxel, names=app.ch_names)
        settings = dict(chans=chans, ti=ti, mip=mip, zi=zi, colors={c: app.ch_colors[c] for c in chans},
                        plow=app.plow_var.get(), phigh=app.phigh_var.get(), locked=app._ranges(), tones=app._tones(),
                        bfs=set(app._bf), clean=app._clean_settings(), smooth=app._smoothing())
        self._gen += 1
        gen = self._gen
        w = app.canvas.get_tk_widget()   # the main picture area (the panel stands in its place): same size rule as there
        disp_px = max(400, w.winfo_width(), w.winfo_height())
        app.status_var.set(f"Compare: loading {app._key_text(*key)} and {both(rkey[0])} F{rkey[1]:04d} ...")
        cache = app.cache

        def planes_of(side, k):
            times = sorted(side["index"][k])
            t = times[min(settings["ti"], len(times) - 1)]
            cdict = side["index"][k][t]
            out, notes = {}, []
            clean = settings["clean"]
            focus, window = None, None   # 'clean' + MIP: in-focus planes only, as in the single image (each side its own)
            if settings["mip"] and clean is not None and clean.focus_planes > 0:
                focus = app._focus_planes(k, t, [c for c in settings["chans"] if cdict.get(c)], cdict, clean.focus_planes)
                window = focus[1] if focus else None
            for c in settings["chans"]:
                zl = cdict.get(c)
                if not zl:
                    notes.append(f"no C{c}")
                    continue
                if focus and c in focus[0]:
                    out[c] = focus[0][c]
                elif settings["mip"]:
                    pe = side["proj"].get(k, {}).get(t, {}).get(c)
                    out[c] = cache.get(pe[0][1]) if pe else cache.get_mip([p for _z, p in zl])
                elif settings["zi"] < len(zl):
                    out[c] = cache.get(zl[settings["zi"]][1])
                else:
                    notes.append(f"C{c} has only {len(zl)} z")
            return t, out, notes, window

        def work():
            try:
                sides, ranges = [], dict(settings["locked"])
                for side, k in ((left, key), (src, rkey)):
                    if gen != self._gen:
                        return
                    t, planes, notes, window = planes_of(side, k)
                    planes = sb.smooth_planes(planes, settings["smooth"])   # camera pixels: before the downscaling
                    step = 1
                    full = next(iter(planes.values())).shape if planes else None
                    if planes and sb.tile_scan:
                        longest = max(full)
                        step = max(1, int(round(longest / (sb.DISPLAY_OVERSAMPLE * disp_px))))
                        if step > 1:
                            planes = {c: sb.tile_scan.downsample(a, step) for c, a in planes.items()}
                    px = side["voxel"][2] * step if side["voxel"] else None
                    planes = sb.clean_planes(planes, px, settings["clean"])
                    if not sides:   # the left picture sets the contrast of every channel that is not locked
                        for c, a in planes.items():
                            if c not in ranges:
                                lo, hi = np.percentile(a[::4, ::4], [settings["plow"], settings["phigh"]])
                                ranges[c] = (float(lo), float(hi))
                    use = [c for c in settings["chans"] if c in planes]
                    rgb = None
                    if use:
                        rgb = sb.composite([planes[c] for c in use], [settings["colors"][c] for c in use], settings["plow"],
                                           settings["phigh"], as_uint8=True, ranges=[ranges.get(c) for c in use],
                                           tones=[settings["tones"].get(c) for c in use],
                                           underlay=[c in settings["bfs"] for c in use])
                    differ = [f"C{c} is '{side['names'].get(c, '')}' here, '{left['names'].get(c, '')}' left" for c in use
                              if str(side["names"].get(c, "")).strip().lower() != str(left["names"].get(c, "")).strip().lower()]
                    wid = (ids if side is src else self._well_ids(side)).get(k[0], "")
                    sides.append(dict(well_id=wid, rgb=rgb, px=px, step=step, full=full, window=window, key=k, t=t, path=side["path"], notes=notes + differ,
                                      planes=planes))
                app._results.put(("compare", gen, sides, ranges, settings))
            except Exception as e:
                app._results.put(("error", f"Compare: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def on_result(self, gen, sides, ranges, settings) -> None:
        if gen != self._gen:
            return
        app, T = self.app, self.sb.T
        both_um = all(s["px"] for s in sides)
        # what the zoom belongs to: the runs and their image sizes, not the size the pictures were reduced to
        shape_key = tuple((s["path"], s["full"], round(s["px"] / s["step"], 9) if both_um else None) for s in sides)
        keep = (self.axes[0].get_xlim(), self.axes[0].get_ylim()) if self._shape == shape_key else None
        wmax = hmax = 1.0
        for ax, s in zip(self.axes, sides):
            ax.clear()
            ax.set_axis_off()
            wid = f"{s['well_id']}  " if s["well_id"] else ""
            where = f"{wid}W{s['key'][0]:04d} F{s['key'][1]:04d}  T{s['t']:04d}"
            if s["window"]:
                where += f"  in-focus Z {s['window'][0]}-{s['window'][1]}"
            if ax is self.axes[1] and self.other is not None:
                where = f"{os.path.basename(s['path'])}:  {where}"
            ax.set_title(where, color=T["fg"], fontsize=9, loc="left", pad=3)
            if s["rgb"] is None:
                ax.text(0.5, 0.5, "\n".join(s["notes"]) or "nothing to show", transform=ax.transAxes, color=T["fg"],
                        ha="center", va="center")
                continue
            h, w = s["rgb"].shape[:2]
            px = s["px"] if both_um else s["step"]
            ax.imshow(s["rgb"], extent=(0, w * px, h * px, 0), interpolation="nearest")
            wmax, hmax = max(wmax, w * px), max(hmax, h * px)
            if s["notes"]:
                ax.text(0.01, 0.99, "\n".join(s["notes"]), transform=ax.transAxes, color=T["mark"], fontsize=8, va="top")
        self._full = ((0.0, wmax), (hmax, 0.0))
        self.axes[0].set_aspect("equal")
        self.axes[1].set_aspect("equal")
        self.axes[0].set_xlim(*(keep[0] if keep else self._full[0]))
        self.axes[0].set_ylim(*(keep[1] if keep else self._full[1]))
        self._shape = shape_key
        if app.scale_var.get() and both_um:
            self._bars()
        self.canvas.draw_idle()
        self.last = dict(left=sides[0], right=sides[1], ranges=ranges)
        app._compare_shown_sides(sides[0], sides[1], same_run=self.other is None)
        used = ", ".join(f"C{c} {ranges[c][0]:.0f}-{ranges[c][1]:.0f}" for c in settings["chans"] if c in ranges)
        app.status_var.set(("Compare, MIP" if settings["mip"] else f"Compare, Z {settings['zi'] + 1}")
                           + f"   |   same contrast on both sides: {used} "
                           + ("(locked)" if settings["locked"] else "(low / high % of the left picture)")
                           + ("" if both_um else "   |   pixel size unknown: zoom is linked in pixels, no scale bar")
                           + "   |   wheel = zoom, drag = pan, r = whole image")

    def _bars(self) -> None:
        """One scale bar per panel, bottom right, in um (stays true when zoomed; its length follows the zoom)."""
        for ax in self.axes:
            for art in [a for a in ax.artists if isinstance(a, AnchoredSizeBar)]:
                art.remove()
            if not ax.images:
                continue
            x0, x1 = ax.get_xlim()
            length = self.sb._nice_bar_um(abs(x1 - x0), 1.0)
            text = f"{length:g} µm" if length < 1000 else f"{length / 1000:g} mm"
            ax.add_artist(AnchoredSizeBar(ax.transData, length, text, "lower right", color="white", frameon=False,
                                          size_vertical=abs(x1 - x0) * 0.006, pad=0.4, sep=3))

    # ---- zoom / pan (both panels share the axes) ----
    def reset_zoom(self) -> None:
        if self._full:
            self.axes[0].set_xlim(*self._full[0])
            self.axes[0].set_ylim(*self._full[1])
            self._after_zoom()

    def _after_zoom(self) -> None:
        if self.app.scale_var.get() and self.last and all(s["px"] for s in (self.last["left"], self.last["right"])):
            self._bars()
        self.canvas.draw_idle()

    def _scroll(self, e) -> None:
        if e.inaxes is None or e.xdata is None or self._full is None:
            return
        if e.key and "control" in e.key:   # Ctrl + wheel is Z (bound by the browser)
            return
        k = 0.8 if e.button == "up" else 1.25
        x0, x1 = self.axes[0].get_xlim()
        y1, y0 = self.axes[0].get_ylim()
        if (x1 - x0) * k >= self._full[0][1]:
            self.reset_zoom()
            return
        self.axes[0].set_xlim(e.xdata - (e.xdata - x0) * k, e.xdata + (x1 - e.xdata) * k)
        self.axes[0].set_ylim(e.ydata + (y1 - e.ydata) * k, e.ydata - (e.ydata - y0) * k)
        self._after_zoom()

    def _press(self, e) -> None:
        if e.inaxes is not None and e.xdata is not None:
            self._pan = (e.xdata, e.ydata)

    def _motion(self, e) -> None:
        if self._pan is None or e.inaxes is None or e.xdata is None:
            return
        dx, dy = self._pan[0] - e.xdata, self._pan[1] - e.ydata
        x0, x1 = self.axes[0].get_xlim()
        y1, y0 = self.axes[0].get_ylim()
        self.axes[0].set_xlim(x0 + dx, x1 + dx)
        self.axes[0].set_ylim(y1 + dy, y0 + dy)
        self.canvas.draw_idle()
