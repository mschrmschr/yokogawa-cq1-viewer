<img src="assets/logo_128.png" width="96" align="right" alt="">

# Yokogawa CQ1 viewer

A quick-look viewer for **Yokogawa CQ1** acquisitions. It opens a CQ1 run folder as the microscope wrote it, so you don't
need to assemble stacks first. Use it to find good fields, compare images, follow time courses, and save pictures,
crops or videos for figures. **Raw data are only read, never changed.**

Companion to the [CQ1 image processing toolkit](https://github.com/mschrmschr/yokogawa-cq1-image-processing-toolkit)
(stack assembly and stitching); this viewer also opens the `Stacks\` that toolkit writes.

## Install

You need Python 3.10 or newer with numpy, tifffile, matplotlib and Pillow (tkinter is part of standard Python).

With conda (recommended):

```
conda env create -f environment.yml
conda activate cq1-viewer
```

With pip:

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

`imageio-ffmpeg` is optional. It is only needed to save time courses as MP4 videos; without it you can still save TIFF
videos.

## Start

- **Windows:** double-click `start_viewer.bat`, or drag a run folder onto it. It finds a conda env named `cq1-viewer`
  in the usual Anaconda / Miniconda folders by itself. To use another Python, set `CQ1_PYTHON` to its `python.exe`.
- **Any system:** `python stack_browser.py ["<run folder>"]`

Then use **Browse...** and **Load**, or **Recent folders**.

Tested on Windows 10 with Python 3.10. Other systems are untested.

## What you can open

| Folder | You get |
|---|---|
| the run folder (contains `Image\`) | the single planes `W####F####T####Z###C#.tif`. **The usual choice**: fastest, uses the CQ1's own max projections, well map, tile positions; needed for time courses |
| `Image\` itself (flat or `Field####\`) | the single planes |
| `Stacks\` (also with `W####\` subfolders) | assembled stacks / pre-stitched mosaics (`*.ome.tif`) |

The folder type is detected automatically. When a run has both raw tiles and stitched stacks, one button switches
between them.

## Keys and mouse

Click the image first so it has the keyboard focus.

| Key / mouse | Action |
|---|---|
| ↑ / ↓ | previous / next field |
| Shift + ↑ / ↓ | previous / next well (slide) |
| ← / →, or Ctrl + wheel | Z −1 / +1 |
| PgUp / PgDn | time point −1 / +1 |
| Space | single plane ↔ max projection (MIP) over Z |
| z / t | play or stop through Z or time |
| mouse wheel / drag | zoom at the cursor / move the zoomed image (right or middle button always) |
| r | reset the zoom |
| g / x / o / s / v | channels of this image / Ortho (XY + XZ + YZ) / all images / stitched tile scan / cycle the views |
| a | auto contrast, then lock it for all Z, T and fields |
| m | mark / unmark the field on screen |
| c / u | crop picker on or off / undo the last box |
| k / j | keep or remove a montage frame / undo the last one |
| e / f | save PNG or TIFF / save a video of a time course |
| p / w / d | well map (needs the run's `Map\` folder) / plate window / measurement description |

## Features

- **Views:** single image (merged channels), one panel per channel, Ortho view, a sheet of all fields, stitched tile scans,
  and a side-by-side **Compare** view.
- **Plate window:** opens by itself for plate runs (6 to 384 wells) and 4-slide holder runs. It shows the plate as the CQ1
  software does; click a well, then a field.
- **Well map:** every field outline on the low-magnification `Map\` overview. Click an outline to open that field.
- **Contrast and colours:** percentiles per image or locked min / max, γ and asinh tone curves, a histogram with draggable
  limits, and colours set from the excitation line in the run's XML.
- **'clean' display** (display and export only, never for measurements): top-hat haze removal plus optional smoothing.
  The in-focus MIP uses the sharpest planes only. Exports state the settings used, so they can go into a figure legend.
- **Time courses:** play, follow-contrast against bleaching, MP4 or TIFF videos with time stamps.
- **Picking for figures:** marks, crop boxes and montage frames, saved as CSV, plus high-resolution PNG / TIFF export.

## Files it writes

Nothing is written next to the data.

| File | When | Where |
|---|---|---|
| marks, crop and montage CSVs | when you press Save | where you choose |
| `recent_folders.txt`, `last_save_folder.txt` | when a folder is opened / a CSV is saved | `%LOCALAPPDATA%\CQ1_StackBrowser\` |
| page positions of compressed stacks (a few KB each) | automatically | `%LOCALAPPDATA%\CQ1_StackBrowser\page_cache\` |
| MIP copies | only with **Keep for fast reopening** | `%LOCALAPPDATA%\CQ1_StackBrowser\kept_mips\` |
| one temporary file `cq1_play_*` | **Load all + ▶ T** on a time course too big for memory | system temp folder; deleted on close |
| PNG / TIFF, videos and their `.txt` notes | when you export | where you choose |

Everything in `%LOCALAPPDATA%\CQ1_StackBrowser\` is safe to delete.

## Settings

Environment variables, set before starting:

| Variable | Effect |
|---|---|
| `CQ1_LITE=1` | lighter profile for weak computers (it switches on by itself below 8 GB RAM or with 2 cores or fewer) |
| `CQ1_CACHE_MB=512` | memory cache size (default: a quarter of the free RAM, 256 MB to 2 GB) |
| `CQ1_PAGE_CACHE=off` or `=<folder>` | don't save stack page positions, or save them elsewhere |
| `CQ1_FFMPEG=<path to ffmpeg>` | use another video encoder |

## If something looks wrong

| What you see | What to do |
|---|---|
| Keys do nothing | click the image once |
| The window closes at once without a message (Windows, conda) | start it with `start_viewer.bat`, or activate the env first |
| "Nothing found" | open the run folder, `Image\` or `Stacks\` |
| Z and time look mixed up | a time course opened from `Stacks\`: open the run folder instead |
| MP4 is greyed out | install `imageio-ffmpeg`, or save TIFF |
| Status line starts with `⚠ ... could not be read` | that part of the run (description, well map, tile layout) is unreadable; the images still work |

## Code

| File | Role |
|---|---|
| `stack_browser.py` | the main window |
| `cq1_data.py`, `tile_scan.py` | reading CQ1 folders and stacks, tile-scan geometry |
| `plate_view.py`, `slide_holder.py`, `roi_map.py` | plate window, 4-slide holder runs, well map |
| `browse_extras.py`, `compare_view.py`, `ortho_clean.py` | extras (recent folders, histogram, ...), Compare view, 'clean' in Ortho |
| `video_export.py`, `play_temp.py`, `keep_mips.py`, `montage_frames.py` | videos, playback buffer, kept MIPs, montage CSV |
| `ui_layout.py`, `cq1_icon.py`, `assets\` | window style and icon |
| `cq1map\` | the two modules of the cq1map library used here (`acquisition`, `pretty`) |
| `tests\test_synthetic.py` | smoke test on a made-up run: `python tests/test_synthetic.py` |

## License

MIT, see [LICENSE](LICENSE).
