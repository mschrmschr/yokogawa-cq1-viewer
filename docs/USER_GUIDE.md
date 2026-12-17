# Yokogawa CQ1 viewer: user guide

Look through CQ1 acquisitions **without writing stacks**: find good fields, compare images, follow time courses, and pick
or save what you need for figures. Raw data are only read.

[Back to the README](../README.md)

**Contents:** [Start](#start) · [Open a folder](#open-a-folder) · [The window](#the-window) ·
[Keys and mouse](#keys-and-mouse) · [Views](#views) · [Ortho view](#ortho-view) ·
[Contrast and colours](#contrast-and-colours) · [Marking fields](#marking-fields) ·
[Time courses and videos](#time-courses-and-videos) · [A good video of faint live signal](#a-good-video-of-faint-live-signal-recipe) ·
[Montage frames](#montage-frames) · [Crop picker](#crop-picker) · [Save PNG or TIFF](#save-png-or-tiff) ·
[Compare view](#compare-view) · [Stitched tile scans](#stitched-tile-scans) · [Well map](#well-map) · [Plate](#plate) ·
[Slide holder runs](#slide-holder-runs) · [Speed](#speed) · [If something looks wrong](#if-something-looks-wrong) ·
[Files it writes](#files-it-writes) · [Settings](#settings)

## Start

- Windows: double-click `start_viewer.bat`, or drag a run folder onto it. It uses, in this order: the Python in the
  variable `CQ1_PYTHON`, a conda env named `cq1-viewer` in the usual Anaconda / Miniconda folders, or `python` on PATH.
- Any system: `python stack_browser.py ["<run folder>"]` (with the env active).
- With the folder field at the top: **Browse...**, then **Load**. **Recent folders ▾** lists the last 10 folders you
  opened (newest first).
- Calling a conda env's `python.exe` without activating the env needs the env's DLL folders on `PATH` (the `.bat` does
  this); otherwise the window closes at once with no message.

## Open a folder

| Folder | What you get | Good for |
|---|---|---|
| The run folder (contains `Image\`) | the single planes (`W####F####T####Z###C#.tif`) | **the usual choice**: fastest, uses CQ1's max projections (`Projection\`), well map and tile positions; **needed for time courses** |
| `Image\` itself (flat or `Field####\`) | the single planes | |
| `Stacks\` (also with `W####\` subfolders) | finished stacks / pre-stitched mosaics (`*.ome.tif`), e.g. from the [CQ1 toolkit](https://github.com/mschrmschr/yokogawa-cq1-image-processing-toolkit) | looking at the mosaics; picking crops for a stitched stack |

Everything is detected automatically.

- When a run has both, the left button **Stitched Stacks\ (n)** / **Raw tiles (Image\)** (under **Open in**) switches
  between them. Your marks are carried over (see [Marking fields](#marking-fields)); unsaved crop boxes and montage
  frames belong to one source, so you are asked to save them first.
- Mosaics of runs with several wells are listed by file name: `A-02_F0001` = well A-02, first area of that well.
- Time courses: open the run folder, not `Stacks\` (stack assembly puts the time points into the Z axis).

## The window

![The main window, numbered](images/guide_main_window.png)

1 folder (path, **Recent folders**, **Browse...**, **Load**) · 2 **Fields** / **Tile scans** tabs, well picker, field list,
**go to field** · 3 [Mark and crop](#marking-fields) · 4 Montage and export ([montage frames](#montage-frames),
[PNG](#save-png-or-tiff), [video](#save-a-video-f), [keep](#keep-for-fast-reopening)) · 5 Open in (Copy path, Explorer, other
source) · 6 [View](#views) · 7 Z and time ([time courses](#time-courses-and-videos)) · 8 Channels ·
9 [Brightness and contrast](#contrast-and-colours) · 10 Image enhancement (clean, scale bar, time stamp) · 11 Histogram ·
12 status line. Shown: DAPI only (C1, 405 nm), MIP, auto contrast.

One pastel colour per job, each group with a header. Left = handling, right = how the picture looks.

| Where | Groups |
|---|---|
| Left | tabs **Fields** (a **well picker** on top, then the fields of that well, `*` = marked; slide holder runs: see [Slide holder runs](#slide-holder-runs)) / **Tile scans** (one line per grid, click = stitched, see [Stitched tile scans](#stitched-tile-scans)); **go to field** box (`12` = field 12 of the shown well; `W2 F12` = field 12 of well 2); **Mark and crop** (with **Load marks...**); **Montage and export** (montage frames, PNG, video, Keep for fast reopening); **Open in** (**Copy path**, **Explorer**, and the other source `Stitched Stacks\` / `Raw tiles`) |
| Middle | the image |
| Under the image | **View** (single, channels, Ortho, all images, stitched; Well map, Plate, Description, Compare); **Z and time** (MIP over Z, **Z** and **T** sliders with the position / number beside them, e.g. `3/25`, **Play Z / Play T**, fps, loop); **Ortho** (only in that view) |
| Right | **Channels** (one row each, colour chip, smoothing; grey panels, merge panel); **Brightness and contrast** (low / high %, Auto, Auto T/Z, lock, follow ±, Min/Max/γ, tone); **Image enhancement (display only)** (clean = remove haze, haze size, scale bar, tile numbers, time stamp); **Histogram** |
| Bottom | status line: what is shown, what is still loading, warnings, cache use, number of marks |

- **Copy path** puts the full path of the file on screen (first ticked channel, shown Z) on the clipboard, then run, well,
  field, T, Z, channel. **Explorer** opens the file's folder with the file selected.
- Fields you have already looked at are **grey** in the Fields list and in the plate window (since the folder was opened;
  not saved).
- The window works down to about 1400 x 700 px.

## Keys and mouse

Click the image first so it has the keyboard focus.

| Key / mouse | Action |
|---|---|
| ↑ / ↓ | previous / next field |
| Shift + ↑ / ↓ | previous / next well (slide): opens its first field |
| ← / →, or Ctrl + wheel | Z −1 / +1 |
| PgUp / PgDn | time point −1 / +1 |
| Space | single plane ↔ MIP |
| z / t | play or stop through Z (switches MIP off) or time |
| mouse wheel | zoom in at the cursor |
| drag | move the zoomed image (left button when zoomed in; right or middle button always). In the [Ortho view](#ortho-view) a left drag moves the crosshair |
| r | reset the zoom |
| g / x / o / s / v | channels view (in the stitched view: of the whole scan) / [Ortho view](#ortho-view) / all images / stitched tile scan / cycle through the views |
| a | auto contrast and lock it |
| m | mark / unmark what is on screen |
| c / u | crop mode on or off / undo the last box |
| k / j | keep or remove a montage frame / undo the last one |
| e / f | save PNG or TIFF / save a video |
| p / w / d | well map (slide map on slide runs; not opened by itself) / plate window (opens by itself on plate and slide runs) / measurement description |

The zoom stays while you step or play through Z and time.

## Views

| View | Key | Shows |
|---|---|---|
| Single image | – | the current field, ticked channels merged |
| Channels (of this image) | `g` | one panel per channel, plus a merge panel when two or more are ticked ("merge panel" hides it); "grey channel panels". Pressed in the stitched view: channel panels of the whole tile scan |
| Ortho | `x` | XY with the XZ section above and the YZ section to the right, see [Ortho view](#ortho-view) |
| All images (in folder) | `o` | one tile per field at the current time point, each shown whole; click a tile to open it |
| Stitched tile scan | `s` | all tiles of the current field's area stitched; click a tile to open it. Greyed out if the run has no multi-tile areas. See [Stitched tile scans](#stitched-tile-scans) |
| Compare | tick box | two fields side by side, see [Compare view](#compare-view) |

Other switches:

- **MIP over Z** (Space): every view follows it.
- **scale bar**: bottom right in the single, channels and tile-scan views (in Ortho: bottom right of XY); it adjusts when you
  zoom. No bar in the all-images sheet (its tiles are scaled differently) or when the pixel size is unknown.
- **Description (d)**: shows the text typed at the CQ1 for this run (for example which stain is on which channel). You
  can select and copy it.
- **Channels with fewer Z planes** (a camera dropout can cut a channel short): past its last plane such a channel is shown
  **blank**, and the status line says so (`⚠ C1 has only 14 z: blank at Z 50`). Exports do the same.

## Ortho view

Look at one field in three directions. Press `x` (or **View: Ortho**); `x` again goes back.

Middle = XY (the Z slider's plane, or the MIP), above = XZ, right = YZ. Green line = where the XZ section is cut, red
line = where the YZ section is cut, blue line = the Z plane shown in XY (not drawn with MIP).

| Action | How |
|---|---|
| Move the cuts | click in a panel, or **drag** the crosshair. XY sets x and y; XZ sets x and Z; YZ sets y and Z. A click in XZ / YZ switches MIP off |
| Step Z | ← / →, Ctrl + wheel, the Z slider |
| Zoom | mouse wheel: XY shows a smaller region and XZ / YZ follow it. Right or middle drag moves the region. `r` = whole image |
| Thickness | "thickness ... px": the sections show the maximum over that many rows / columns (1 = a single row / column) |
| Cuts back to the middle | **Centre** |
| Save | **Save ortho PNG...** or `e`: full resolution, the three panels and the cut lines as on screen, plus a `.txt` with the cut positions, contrast, z step and source files. A zoomed view is saved as **the zoomed area** at full resolution (`r` first for the whole image) |

- **Z is drawn to scale:** the plane spacing is the field's `PhysicalSizeZ` / pixel size from the run's
  `MeasurementResult.ome.xml` (the status line names both). Planes are repeated, not interpolated. If the value is missing,
  the status line says "NOT to scale".
- One contrast for all three panels: the low / high % of the XY panel, with the maximum raised to that of XZ + YZ when
  theirs is higher (so a dim plane looks dim instead of saturating the sections), or the locked range (`a` = auto by the
  same rule, and lock). Channel colours, γ / asinh and the brightfield underlay work as in the single image.
- **clean** works here: every XY plane is cleaned and XZ / YZ are cut from the cleaned planes. The first picture of a field
  takes longer (every plane is cleaned once; moving the cuts is then immediate). A locked contrast stays when clean is
  switched on and then looks dim: press `a`. Zoomed with clean, the zoomed area is cleaned again at its own resolution; a
  PNG export cleans at full resolution and takes much longer. With MIP, XY = the in-focus planes as in the single image.
  **follow** is not applied here; videos and montage frames are made from the single image.
- The first look at a field reads all its Z planes (a few seconds on a network drive); after that, moving the cuts is
  immediate.
- Not available for the stitched tile scan (one field at a time).

## Contrast and colours

| Control | Action |
|---|---|
| default colours | from the run's `MeasurementProtocol.xml`: brightfield white and **not ticked on open** (tick it to add it; together with fluorescence it is drawn as a **dim grey underlay**, 35 % of its range, alone at full range); 405 nm blue `#3D59FF`, 488 nm green, 561 nm magenta `#FF00FF`, 640 nm cyan `#00E6E6`. A colour you pick on the chip is kept for that channel number. No XML = by channel order |
| channel box / colour chip | show a channel / choose its colour. The popup has headed columns of stain, classic, warm and cool colours, plus "custom...". The merge hint in the popup (green + magenta, blue + yellow, magenta + yellow + cyan) follows the NEUBIAS training resources. **gray_r** shows bright signal dark on white; use it for one channel |
| low % / high % | default: each image is scaled by its own percentiles, so **brightness is not comparable between images** |
| **Auto (a)** | per channel from the image on screen, then **locked**. Fluorescence: minimum = the **25th percentile** (darker background, so several channels do not add up to a pale merge; **the dimmest quarter of the pixels turns black**), maximum with 0.175 % saturated. Brightfield: its low % / high %. Wanting faint signal back: lower the minimum in **Min/Max/γ...** |
| **smooth σ px** (box on each channel row) | smooths **that channel only** (Gaussian, σ in camera pixels): less grain on a noisy reporter, fine detail a little blurred. `0` = off, `1` = mild, 0.3-10; type and press Enter. Works with **clean** on or off; never on brightfield; **Auto** measures the smoothed picture. Applies to the screen (not the all-images sheet), PNG / TIFF, Ortho, videos and montage frames; status line, export notes and the montage CSV (`smooth_sigma_px`) name it. **Display only:** say it in the figure legend |
| **Auto T/Z** | the same Auto, but over **all time points** of this field (up to 60, spread evenly) in the current view: MIP, clean in-focus MIP, or in a single-plane view 5 Z planes per T spread over the stack. Then **locked**. Runs in the background (the status line counts the frames) |
| **lock** | the same min / max for every Z, time point, field and folder; untick to go back to per-image scaling |
| **follow ±k** | each time point gets its own low / high %, **smoothed** as the median over T-k .. T+k (k 0-5, default 2), so Play T does not flicker; = the video's "follows each frame". Faint structures stay visible when the signal bleaches, but **fading is hidden**. Excludes **lock** (ticking one unticks the other). Single image view; the status line shows "contrast follows ±k T" and the range used |
| **Min/Max/γ...** | set min and max per channel by hand, and each channel's **tone** curve (see below) |
| **Histogram** (right column) | pixel counts of each ticked channel (log height); **drag** the min or max line to set that channel's range. Dragging **locks** the contrast; untick **lock** to go back |
| **γ / asinh** drop-down + value field | tone for **all** channels. **γ**: type e.g. `0.6`, Enter; `1` = linear. **asinh**: choosing it fills in **50** and applies it at once (type another value, Enter; 5 mild, 50 strong); choosing γ again fills in 0.6. Shows `mix` when channels differ (set per channel in **Min/Max/γ...**) |

**Tone (gamma / asinh)**, for images where faint structures and bright cells sit far apart in brightness (e.g. a live
reporter with bright cell bodies and very faint processes). Applied **after** min / max, so min and max keep their meaning:

| Curve | What it does | Typical value |
|---|---|---|
| linear | unchanged | 1 |
| gamma | lifts faint structures (value < 1), or darkens them (> 1) | 0.4-0.7 |
| asinh | keeps bright cells from burning out while faint processes stay visible: stronger than gamma for a long bright tail | 5-50 (larger = stronger) |

**What asinh does** ("inverse hyperbolic sine"): each pixel's brightness n (0 = min, 1 = max) becomes `asinh(k·n) / asinh(k)`.
Dim pixels are scaled up almost evenly (faint processes brighter, background stays fairly dark); bright pixels are squeezed
together like a logarithm (bright cell bodies keep their differences instead of all turning white). k = strength: 5 mild, 50 strong.
Output (0 = black, 1 = full brightness):

| pixel (share of the min-max range) | linear | γ 0.6 | asinh 10 | asinh 50 |
|---|---|---|---|---|
| background, 0.01 | 0.01 | 0.06 | 0.03 | 0.10 |
| faint process, 0.05 | 0.05 | 0.17 | 0.16 | 0.36 |
| middle, 0.5 | 0.50 | 0.66 | 0.77 | 0.85 |

For bright cell bodies next to very faint processes, **asinh 50** shows the processes best. On fixed tissue with several
bright stains (e.g. 4 channels incl. DAPI) asinh 50 turns large areas white: use γ 0.6, a milder asinh (5-10) or linear
there, and for videos of such data choose **as on screen** in the video dialog.

Set γ or asinh for all channels with the **γ / asinh** drop-down and the value field, or curve and value per channel in
**Min/Max/γ...**. It applies to the screen, all views, PNG / TIFF, videos and montage frames. The status line shows
**TONE ... (non-linear)**, and the export notes and the montage CSV (`tone`) say it. A non-linear curve is for **display
only**: say it in the figure legend.

**clean** (with the field `µm`, default 25): a crisper look for noisy maximum projections. It removes haze with a
morphological top-hat (radius in µm) and sharpens with an unsharp mask (0.6; this also makes noise stronger: smooth a
noisy channel with its **smooth σ** box). **With MIP on, it projects only the 11 in-focus planes** (the status line shows
"in-focus Z a-b"). It applies to everything on screen and to PNG / TIFF exports, and the status line and the export note
say so. **Brightfield channels are not cleaned.** **For display only**, never for measurements; say it in the figure
legend (the export note has the sentence). Videos: tick **clean** in the video dialog (with Z = MIP of all it uses the
in-focus planes, one window for the whole video).

**To compare images, lock the contrast.** The lock is kept when you open another folder with the same kind of data and
channel names; ranges whose channel now means something else are dropped, and the status line says so.

## Marking fields

`m` marks **exactly what is on screen**: field, time point, and the Z plane or the MIP. Each is its own mark.

- A marked view shows **★ MARKED**; the list shows for example `* F0001  W0001 (3)` = three marked views.
- In the tile-scan view, `m` marks the whole scan. In the all-images sheet it marks the tile under the mouse, or else
  the selected field (outlined in blue).
- **Load marks...** reads such a CSV back and adds its marks. Rows that belong to another folder, or to images not in this
  data, are skipped and counted in the status line. Loaded marks do not count as unsaved.
- **Save marks...** writes a CSV (dataset, well, field, timepoint, z = plane number or `MIP`, view, file) and shows the
  `"fields"` / `"only_wells"` text for the `jobs_ome.json` of the
  [CQ1 toolkit's](https://github.com/mschrmschr/yokogawa-cq1-image-processing-toolkit) stack assembly, to assemble only those fields.
- **Save marks...** and **Save crops...** open in the folder where you last saved one of the two, also after a restart.
  The first time, or if that folder cannot be reached, they open in the loaded folder.
- Switching between raw tiles and `Stacks\` keeps your marks: tile marks move to the mosaic and back. Marks without a
  counterpart are kept aside, come back when you return, and are saved too.
- Opening a different run or closing the window asks whether to save unsaved marks.

## Time courses and videos

Move through time with the **T** slider, PgUp / PgDn or **Play T (t)** (frames per second and loop next to it).
**The first pass of Play T can stutter**, because the pictures are still being read (without `Projection\`, a MIP can take
about a second per time point from a network drive). The status line counts "n of N T in memory"; once the loop is in
memory it plays evenly. With **clean** the second pass is even but slower and shows no count. A loop too large for the
memory cache (status "cache", at most 2 GB unless set higher) stays uneven with Play T alone.

**Load all + ▶ T** (button next to Play T) gives an even first loop: it reads every time point of the image on screen
first (count and time left on the button / status line; press again to cancel), then plays. The wait is the same reading
time, only moved to the front. What does not fit in memory goes into **one temporary file** on this computer (full-size
pictures), which is deleted when the viewer closes or another folder is opened; nothing is kept for next time. Works in
the Single image, Channels and Tile scan views; changing field, channels, MIP / Z or view stops the loading. In the Tile
scan view it reads every tile of every time point and measures the tile positions of the first one, which Play T then
uses for all. With **clean** each picture is still cleaned while playing, so it is even but slower.

For a steady picture during playback, **lock the contrast first** (`a`, or **Auto T/Z** for a range that fits all time
points), or tick **follow ±2** (each frame its own range, smoothed; bleaching hidden). Without either it flickers.

With **clean + MIP**, Play T keeps the in-focus planes of the first played frame for the whole playback (status: "kept from
the first played frame") and reads the next frames ahead. Stepping T by hand chooses the in-focus planes per time point.
If playback still stutters, lower the frames per second or play once through (frames already seen come from memory).

**Time stamp** (drop-down in **Image enhancement**, right), drawn top left: `elapsed` (since this field's first time point,
default), `date + time`, or `off`. The times come from the image files themselves. If the files have none (stacks), they
are calculated from the protocol interval and marked **(nominal)**; the status line names the source. Folder names are
not used (a folder name can be wrong about the interval).

### Keep for fast reopening

Saves **MIP copies of what is on screen** on this computer, only when you press it, so that another session need not read
all planes again. Useful for runs **without** `Projection\` (and for clean + in-focus MIPs); with CQ1's ready-made MIPs
there is nothing to keep and it says so. Single image and Channels view: the shown channels; Tile scan: every tile (all
channels when its channel panels are shown). With several time points it asks: all, or only the one on screen (with the
estimated size). Exact copies (no quality loss), about 3-5 MB per field, channel and time point.

- **It keeps what you look at:** with **clean + MIP** the in-focus MIP of the ticked channels; without clean the MIP of
  all planes. Another channel choice or the other clean setting reads the planes again.
- Single Z planes, Ortho and videos still read the planes.
- A copy is not used if the first or the last plane file of its stack has changed (size or date); the planes between are
  not checked.
- **Remove:** press the button again on the same view (all kept = it offers to remove them), or delete the folder
  `%LOCALAPPDATA%\CQ1_StackBrowser\kept_mips\`. No size limit; the status line shows the total after saving. While it
  runs the button cancels.

### Save a video (`f`)

1. Open the single image view, tick the channels, set colours and contrast.
2. To export only a region, zoom to it with the mouse wheel.
3. Press `f` (**Save video...**) and choose:

![The Save video dialog, numbered](images/guide_save_video.png)

1 time points · 2 Z · 3 area · 4 video size · 5 speed · 6 time stamp · 7 scale bar · 8 contrast (follows each frame / fixed) ·
9 clean · 10 tone · 11 format. (Dialog of a small made-up time course.)

| Setting | Meaning |
|---|---|
| Time points | from / to / every n-th |
| Z | one plane, MIP of all Z, or MIP of a Z range |
| Area | the zoomed area on screen, or the whole image |
| Video size | larger or smaller than the original; whole-number enlargements keep sharp original pixels ("smooth" interpolates) |
| Speed | frames per second, 0.5-60 in steps of 0.5; starts at the main window's **Play T** speed (default 5). Video length = frames / fps, e.g. 50 frames: 4 fps = 12.5 s, 10 fps = 5 s |
| Time stamp, scale bar | written into every frame; bar length automatic or chosen |
| Contrast | **follows each frame ±2** (default) or **fixed** (default only when the contrast is locked in the main window); **clean** on / off |
| tone | **asinh 50** (default for videos, fluorescence channels; brightfield keeps its screen tone; file name `_asinh50`) or **as on screen** (γ / asinh / linear as set in the main window; file name `_tone` when not linear) |
| Format | **MP4** (plays in PowerPoint; needs `imageio-ffmpeg`) or **TIFF time series** (lossless; Fiji reads pixel size and frame interval) |

- **Contrast follows each frame**: every frame gets its own low / high % (the main window's sliders), smoothed as the
  median over ±n neighbouring frames (n = 0-5, default 2) so it does not flicker. Faint structures stay visible when the
  signal bleaches, but **fading is hidden**: do not read brightness changes from such a video. The lock is not used. The
  file name ends `_follow<n>`.
- **Contrast fixed** (for **showing bleaching** or other real brightness changes): one range for the whole video: your
  locked min / max (the dialog starts in "fixed" when the contrast is locked, e.g. after **Auto T/Z**), otherwise one range
  per channel from the first, middle and last frame. Brightness can be compared over time.
- **clean** with Z = MIP of all: the video uses the **in-focus planes** like the screen, ONE window for all frames, chosen
  at the time point on screen (file name `_MIP_infocus_Z07-17_`, the `.txt` says which planes).
- A `.txt` beside each video lists the source folder, settings, contrast, tone, clean, and every frame's time, source
  file and the **min / max used for each channel** in that frame.
- While it runs, the button reads **Cancel video export**.
- **Stitched tile scans:** open the grid (tab Tile scans) and press `f`. Whole scan or zoomed area; a frame is full
  resolution divided by a whole number, so that it stays about 2200 px or less. Tile positions are measured once, at the
  time point on screen, for every frame. clean = each tile, MIP of all planes. The `.txt` lists the first tile's file per frame.
- Not possible: videos of the all-images sheet or Ortho. From the channels view (single image or tile scan) the whole
  merged image is saved (not the zoom).
- For fine one-pixel colour detail, enlarge at least 2x or save TIFF (MP4 softens colour edges).

### A good video of faint live signal (recipe)

For a live run with bright cell bodies, very faint processes and signal that bleaches over the run:

1. Open the folder, choose the field, tick **only the channel** you want.
2. Tick **MIP over Z** and **clean**: haze removed, only the 11 in-focus planes projected.
3. Drop-down **γ / asinh**: choose **asinh**; it fills in **50** and the screen shows it at once (milder: type 20, Enter;
   or choose γ = 0.6). Videos use asinh 50 anyway, so this step shows on screen what the video will look like.
4. Tick **follow ±** with **2**: each frame its own range, smoothed. Check with **Play T** that it looks right.
   - For a video where fading must stay visible (bleaching, real signal changes): untick follow and use **Auto T/Z**
     instead: one range for all frames that fits every time point; the video dialog then starts in **fixed**.
5. Press `f`. The dialog already says **follows each frame ±2** and **tone asinh 50** (the video defaults). Set
   **Z = MIP of all Z**, tick **clean**, choose **frames per second** (4 fps = 12.5 s for 50 frames), time stamp
   `elapsed`, scale bar on, **MP4**. Save.
6. The `.txt` next to the video lists the in-focus planes used, the tone, clean, and every frame's time and range: keep it
   with the video, and put "display only: clean, asinh 50, contrast per frame" into the legend.

## Montage frames

Pick the frames of a figure montage while browsing and save them as a list. **The viewer does not draw the montage**;
the CSV holds what is needed to build it from the raw data.

1. Tick the channels and press `a` (lock the contrast).
2. Zoom to the area with the mouse wheel.
3. Go through time (or Z, or fields) and press `k` (**Montage frame**) on each view you want. `k` again removes it, `j`
   removes the one kept last.
4. Press **Save montage...**. The dialog opens in the loaded folder and suggests `montage_frames_<date>_<time>.csv`.

- A kept view shows **MONTAGE M2 of 5** (top right) and, if the kept area is not the whole image, a dotted outline.
- Each frame keeps the field, time point, Z plane or MIP, zoomed area, channels, colours and contrast.
- Panels are numbered M1, M2 ... **by well, field, time and Z** (MIP first), not by the order of picking.
- You are warned when frames are not comparable (contrast not locked or changed, different area size, an area moved
  between frames of the same image, other channels, colours or pixel size), when picking and when saving. The warning is
  written into the CSV.
- Frames are picked on a single image (a `Stacks\` mosaic counts), not in the channels, all-images or tile-scan view.
- Frames are not reloaded from a CSV. Opening another folder clears them (after asking), so save one CSV per run.
- Large images are shown reduced on screen, and the contrast is set on that reduced copy. At full resolution the same
  min / max clip more single noise pixels.
- With only one time point the time columns stay empty (a raw image's acquisition date is still given).

**CSV columns:** dataset, well, field, timepoint, name, z, y0, x0, height_px, width_px, height_um, width_um,
um_per_px, z0, z1, file (stack), shown_channels, crop_arg (`z0:z1,y0:y1,x0:x1`, counted from 0, end not included, as in
the crop CSV), channel_names, colors, contrast (`locked` / `per image`), contrast_min_max (`C1=min:max;...`),
low_percent, high_percent, elapsed_s, acquired, time_label, time_source, area, source_files (the files read per channel;
for a stack `[file, page]`; several files = take their maximum), note, set_warning, picked_order, tone
(`C1=gamma:0.6;C2=linear:1`, applied after min / max), smooth_sigma_px (last column). Positions are in full-resolution pixels.

## Crop picker

For marking **where** on an image a crop goes (for example boxes to annotate). For a stitched stack, open the `Stacks\`
mosaics first: the coordinates belong to the image you click on.

| Control | Action |
|---|---|
| `c` / **Pick crops** | crop mode on or off (single view). A dashed box follows the mouse |
| click | puts a box centred on the click; a click **inside a box removes it**; dragging moves the image |
| **box ... µm** | box side in **µm** (default 83 µm); under it the side in pixels of this folder. Larger than the image: the whole side, said there and in the status line. Pixel size unknown: the field is in **px** |
| **positive / empty** | structure inside / none (crops without the structure) |
| `u` / **Undo** | removes the last box |
| **Save crops...** | writes `crop_picks_<date>_<time>.csv`, starting in the folder of your last marks / crops save (first time: the loaded folder) |

- A box belongs to the field and time point on screen and takes **all Z planes**. Boxes are named P1, P2 ... (positive,
  gold) and E1 ... (empty). They are separate from marks.
- Boxes are not reloaded; opening another folder or closing asks to save them.
- Each box keeps the folder, pixel size and file of the picture it was drawn on. A box, a mark (`m`) and a montage frame
  (`k`) are taken only when the picture of what is selected is on screen; otherwise the status line says "Not done" (try
  again; stop Play first for boxes and frames). During Play, `m` marks the time point or plane that is on screen.
- CSV columns: dataset, well, field, timepoint, kind, name, y0, x0, size_px, size_um, z0, z1, file, shown_channels,
  **crop_arg** (`z0:z1,y0:y1,x0:x1`, counted from 0, end not included). Channels are counted from 1 here; tools that count
  from 0 need channel − 1.

## Save PNG or TIFF

`e` (**Save PNG...**) saves the current image, or the whole stitched scan in the tile-scan view, at full resolution. In the
[Ortho view](#ortho-view) it saves the three panels with their cut lines (the button then reads **Save ortho PNG...**); there
is no settings dialog, only the file name. The table below is for the other views.

![The Save PNG dialog, numbered](images/guide_save_png.png)

1 Z · 2 size (with the memory needed) · 3 scale bar · 4 one grey image per channel · 5 format.

| Setting | Choice |
|---|---|
| Z | one plane, MIP of all Z, or MIP of a Z range |
| Size | full, 1/2, 1/4 or 1/8 |
| Scale bar | optional; bar only (its length goes into the file name, e.g. `_bar100um`), or with µm text |
| Channels | the ticked ones merged; optionally also one grey image per channel |
| Format | **PNG**, or **TIFF** that Fiji opens with the µm pixel size (Fiji ignores it in a PNG) |

It uses your colours and the current contrast (written into the file's description). No other text is drawn. The dialog
shows the memory needed (orange when it is a lot for this computer); a running export can be cancelled. Not available in
the all-images sheet.

## Compare view

Tick **Compare** (View row): the field on screen is on the left, the **same field number** of another well on the right.

- **Right side:** choose the well in the box above the picture, or **Other run...** for a second run (**Back to this run**
  returns). A well without that field number shows its first field.
- **Same contrast on both sides:** your locked min / max, otherwise the low / high % of the **left** picture. Channels,
  colours, tone, clean and smoothing are those of the main window. Channels are matched by number; if their names differ,
  a note says so on the right picture. With **clean + MIP** each side projects its own in-focus planes (named above the
  picture). The first such picture can take 20-30 s (all planes are read), later ones about 1.5 s.
- Z, MIP, T and the field list work as usual. **Wheel = zoom, drag = pan, both sides move together** (in µm when both pixel
  sizes are known, with a scale bar each); `r` = whole image.
- Not in this view: marking, crops, montage frames, Play, PNG / video export. Untick **Compare** to go back.

## Stitched tile scans

A tile scan is an area of several fields on a stage grid. Open one from the **Tile scans** tab over the list on the left
(line = well, area, number of tiles; `*` = a mark in it), or press `s` to stitch the area of the current field. The
**Fields** tab or a click on a tile goes back to single fields. **tile numbers (stitched)** (right column) hides F1, F2
...; marked tiles keep theirs.

- **Channels of the whole scan:** in the stitched view press **Channels (`g`)**. One stitched panel per channel, plus the
  merge of the ticked ones ("merge panel", "grey panels" apply); `g` again or `s` returns to the merged scan. A click on a
  tile in any panel opens that field. Panels have no tile numbers (marked tiles keep `*`) and are at most about 1000 px,
  so zooming shows less detail than the merged scan. Save PNG and video give the merged scan, not the panel layout (Save
  PNG can also write each ticked channel as its own grey image).
- **Play T** of a stitched time course keeps one set of tile positions, those of the time point where it starts (the
  status line says it), and the zoom. Stepping by hand uses each time point's own positions.
- Tiles are placed by their stage positions, then corrected by measuring the real step from the overlaps. The status line
  shows for example `dx=+11px/col, dy=+9px/row (12/12 overlaps matched)`. Every tile is then placed from **its own joins**
  (status `per join: 12/12 joins corrected`), so overlaps do not show doubled, soft structures. On an empty plane it falls
  back to the stage positions.
- With **clean**, every tile is cleaned before the tiles are blended (status "clean applied to each tile before blending"),
  so tiles with different backgrounds do not leave lines at their borders.
- The view is a reduced preview (about 2600 px on the long side). It takes a few seconds the first time, then less.
- A single Z plane reads one plane per tile and channel; a MIP without CQ1's projections (or from `Stacks\`) reads every
  plane and is slow.
- Full-resolution stitched files: use the stitching tool of the
  [CQ1 toolkit](https://github.com/mschrmschr/yokogawa-cq1-image-processing-toolkit).

## Well map

`p` opens the low-magnification overview of the current well with every field's outline (needs `MeasurementProtocol.xml`
and `Map\`; otherwise the box is greyed out). It does **not** open by itself; the [Plate](#plate) window is the default.
Window title "Well map - well N", for slide holder runs "Slide map - slide N of 4". Blue = current, gold = marked, red =
has data, grey = in the protocol but not in the opened data. Click an outline to open that field; wheel zooms, right-drag
moves. When a well has several Map records, the one with the most tiles at the lowest magnification is used.

## Plate

**Opens by itself** when a folder with plate / slide holder data is opened (once per opened folder; closed by hand = stays
closed for this folder; `w` / the checkbox toggles it). It shows the well plate as the CQ1 software sees it (6 / 12 / 24 /
48 / 96 / 384 well; read from the run's `MP_*.xml` plate file and `MeasurementProtocol.xml`; no `Map\` needed).

- **Left:** the plate (grey = not imaged, green = imaged and in the opened folder, dark = imaged but not in the opened
  folder, blue fill = the well on screen, blue ring = the well shown on the right) and a table (plate name, CQ1 number,
  fields in the protocol, fields with data, marked). Everything comes from the run's metadata files; the typed description
  is not interpreted here: read it with **Description (d)**.
- **Right:** the fields of the shown well at true size, **on the run's Map overview when it has one for that well**
  (stitched in the background from `Map\`; no Map = plain background). Blue = on screen, gold = marked, red = has data and
  not looked at yet, **filled grey** = already looked at, **faint grey outline** = in the protocol only, no data.
- Click a well (or a table row) to show its fields **and open its first field in the main window** (the well already on
  screen keeps its field; a well without images in the opened folder leaves the viewer unchanged). Click a field to open
  it; wheel zooms, right-drag moves, hover = field number and stage x/y.
- The shown well follows the main window whenever it changes to another well. Field y is drawn downwards (checked against
  the Map overview); which side matches the physical plate is not known.
- Runs where all wells share one field pattern (`UsesSameSettingParWell`, most 96-well runs) are read too.
- Neighbouring field squares can overlap (about 10 % on a 20x slide run): the saved images really are wider than the stage
  step. The Map behind the fields is a reduced copy (at most 1200 px) for speed; for detail use the well / slide map (`p`).
- **Well names:** both the plate name and the CQ1 number of the file names are shown (`C2  W0014`): well picker, field
  list, status line, all-images sheet, tile-scan list, plate window, Compare, Copy path. In the drawing of 384-well plates
  only the plate name fits (CQ1 number in the table and on hover). File names of exports keep the `W` number only.
- A Map that cannot be built is reported once and not retried until you open the well map (`p`) again or reopen the folder.

**In short:** open a run folder, the plate window appears; click a well / slide on the left, click a field on the right to
look at it.

## Slide holder runs

Runs imaged on the 4-slide holder (`MeasurementProtocol.xml` names `Add_Yokogawa_4Slides.xml`) are read like plate runs,
but the hierarchy is **slide position -> area -> field**:

- the well number in the file names (`W0002F0001`) is the **slide position** (1-4 of the holder; unused positions have no
  files); fields are numbered per slide over its areas in protocol order (5 areas x 9 fields = F1-45 on one slide);
- Fields tab: picker `Slide 2 of 4  W0002  (45 fields, 5 areas)`, list lines `F0010  W0002  A2` (A = area number); only the
  fields of the chosen slide are listed;
- Plate window (`w`): the 4 slide positions side by side in true proportions (read from `PS_*.xml` and the protocol), each
  area as a small box A1.. (green = has data, blue = on screen, accent frame = shown); right: the fields of the shown slide
  with area labels, starting zoomed to the fields (wheel out = whole slide);
- Map window: title "Slide map - slide N of 4".

Not tested: runs with several holders, other holder types (only "4Slides" seen).

## Speed

Reading from network drives sets the speed.

- **Open the run folder, not `Stacks\`**: MIPs and the all-images sheet then use CQ1's own projections (one plane per
  channel instead of all of them).
- A single Z plane (the default) is quickest. The next field and time point are read ahead.
- **Choosing another field, stitched scan, the all-images sheet or another folder** clears the picture at once and shows
  "Loading ..." until the new one is there. Z, time, channels and contrast of the same field keep the picture until the
  new one is ready. A zoom is kept when the next picture has the same size.
- **Ticking another channel** (single image view): while you look at an image, the unticked channels are read ahead.
  - Single Z plane: the tick shows after about 0.1-0.2 s.
  - **MIP on a run without `Projection\`**: a whole stack per channel has to be read (several seconds per channel on a
    network drive). Looking at the image a few seconds first lets the read-ahead finish; a single Z plane is the fast way
    to look through channels.
  - Not read ahead: stitched view, MIP with **clean**, compressed `Stacks\`, MIPs in the lite profile.
  - **MIP: each channel appears as soon as it is read** (single image view). Meanwhile the status line says
    "Loading ... shown so far: C1+C2, still to come: C3". Wait for the complete picture before keeping a montage frame
    (`k`) or pressing **Auto** (`a`).
- With **clean** + MIP all Z planes of a time point are read (the in-focus search). The first image of a field takes about
  a second; the next and previous time points are then read ahead while you look, and Play T reads ahead too.
- Opening a run takes about 5-20 s on a network drive (program start about 4 s, then listing the folder). A time course
  with tens of thousands of files takes a moment longer.
- **Compressed `Stacks\`**: the first image comes quickly. In the minutes after, the viewer reads where each plane sits in
  each file; until it reaches a file, the first look at a deep plane there can take up to about 45 s. These positions are
  **saved on your computer**, so a later visit does not need to find them again.
- Some stack files are laid out differently; a folder containing them can take minutes to open.

**Weak computers:** with less than 8 GB RAM or 2 cores or fewer, the viewer switches to a lighter "lite" profile
(status line: `(lite)`): smaller memory cache and previews, fewer parallel reads.

## If something looks wrong

| What you see | Reason / what to do |
|---|---|
| Keys do nothing | click the image once |
| The window closes at once, no message | start it with `start_viewer.bat`, or activate the conda env first |
| "Nothing found" | open the run folder, `Image\` or `Stacks\` |
| Images look different in brightness | lock the contrast (`a` or **Min/Max/γ...**) |
| A channel looks like noise | its own percentiles stretch weak signal; set min / max by hand |
| A channel is blank at high Z | it has fewer planes (see the `⚠` note in the status line) |
| Time stamp says **(nominal)** | the files carry no time; it comes from the protocol interval |
| Z and time look mixed up | a time course opened from `Stacks\`: open the run folder |
| Movie flickers on screen | lock the contrast before **Play T** |
| Faint processes invisible next to bright cells | **γ** 0.5-0.7, or asinh in **Min/Max/γ...**; **clean** removes haze |
| Video / playback goes dark at the end (bleaching) | **follow ±2** (on screen and in the video dialog), or **Auto T/Z** for one range that fits all time points |
| Play T stutters in the first loop | the pictures are still being read; press **Load all + ▶ T** instead (waits first, then plays evenly), or wait until "n of N T in memory" is full |
| Ortho view: XZ / YZ are thin strips | Z is drawn to scale and the stack is shallow compared with the field width |
| Ortho view: "NOT to scale" in the status line | no `PhysicalSizeZ` for this field in the xml: one plane is drawn as one pixel row |
| A ticked channel appears only after several seconds | **MIP over Z** on a run without `Projection\` reads the whole stack of that channel; look at the image a few seconds first, or tick the channels on a single Z plane (see [Speed](#speed)); for images you open again and again: **Keep for fast reopening** |
| Stepping T by hand with clean is slow | the first frame of a field reads all Z for the in-focus search; after that the next and previous T are read ahead |
| "This image has only one time point" | videos need a time course |
| MP4 is greyed out | the video encoder is missing: install `imageio-ffmpeg`, or use TIFF |
| `k` says frames are picked on a single image | leave the channels, all-images or tile-scan view |
| Stitched view shows doubled structures | stage-only placement (status line); try a plane with more signal |
| Status line starts with `⚠ ... could not be read` | that part of the run (description, well map data, tile scan layout or slide holder) is damaged or unreadable; the images still work. Reopen the folder to try again |
| Plate window has no picture behind the fields | the run has no `Map\` for that well, or the Map is still being stitched in the background (a few seconds, longer the first time) |
| Plate window did not open | it opens once per folder; closed by hand = stays closed (`w` or the checkbox reopens it). Runs without `MeasurementProtocol.xml` have no plate window |
| Fields list shows only some fields | by design: only the fields of the well / slide in the picker on top; choose another well or slide there |

## Files it writes

The viewer writes nothing beside the data on its own.

| File | When | Where |
|---|---|---|
| marks, crop and montage CSVs | when you press Save | where you choose (marks and crops dialogs start where you last saved one of the two, montage in the loaded folder) |
| `recent_folders.txt` (up to 10 lines) | each time a folder is opened | `%LOCALAPPDATA%\CQ1_StackBrowser\`; safe to delete |
| `last_save_folder.txt` (one line) | after saving marks or crops | `%LOCALAPPDATA%\CQ1_StackBrowser\`; safe to delete |
| MIP copies and in-focus window records | only with **Keep for fast reopening** | `%LOCALAPPDATA%\CQ1_StackBrowser\kept_mips\` (no limit; removed with the button or by you) |
| one temporary file `cq1_play_*` | **Load all + ▶ T** with a time course too big for memory | system temp folder; deleted when the viewer closes or another folder is opened |
| PNG / TIFF, videos and their `.txt` | when you export | where you choose |
| page positions of compressed stacks (a few KB per stack) | automatically | `%LOCALAPPDATA%\CQ1_StackBrowser\page_cache\`; safe to delete at any time |

## Settings

Environment variables, set before starting (for example `set CQ1_LITE=1` in the same command window, then run the `.bat`):

| Variable | Effect |
|---|---|
| `CQ1_PYTHON=<path to python.exe>` | the Python that `start_viewer.bat` uses |
| `CQ1_LITE=1` | force the lite profile |
| `CQ1_CACHE_MB=512` | size of the memory cache (default: a quarter of the free RAM, 256 MB to 2 GB; lite up to 1 GB) |
| `CQ1_PAGE_CACHE=off` or `=<folder>` | do not save page positions / save them elsewhere |
| `CQ1_FFMPEG=<path to ffmpeg.exe>` | use another video encoder |
