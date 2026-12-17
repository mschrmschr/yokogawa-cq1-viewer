# <img src="assets/logo_64.png" height="40" align="top" alt=""> Yokogawa CQ1 viewer

Fast, read-only viewer for **Yokogawa CQ1** runs: browse wells, fields, Z, channels and time courses straight from the run
folder, stitch tile scans on the fly, and export figures and videos. No stack assembly needed; raw data are never changed.

![The viewer with a DAPI channel](docs/images/screenshot_dapi.png)

## Install

### Windows program (no Python needed)

1. Open the [latest release](https://github.com/mschrmschr/yokogawa-cq1-viewer/releases/latest) and, under **Assets**,
   download `yokogawa-cq1-viewer-windows-<version>.zip` (about 75 MB; not "Source code").
2. Right-click the zip → **Extract All...**, e.g. into `%USERPROFILE%\Programs\`. Do not start it from inside the zip.
3. In the extracted folder `yokogawa-cq1-viewer`, double-click **`yokogawa-cq1-viewer.exe`** (first start 10-20 s).
4. If Windows shows "Windows protected your PC": **More info** → **Run anyway** (the program is not signed with a paid
   certificate).

Shortcut: right-click the `.exe` → **Send to** → **Desktop (create shortcut)**. Update: delete the folder, extract the
new zip. Nothing is installed; keep all files in the folder together.

### With Python (any system)

Download the ZIP (green **Code** button) or `git clone https://github.com/mschrmschr/yokogawa-cq1-viewer.git`,
then in the Anaconda Prompt, in that folder:

```
conda env create -f environment.yml
```

Step by step, updating and removing: [install guide](docs/INSTALL.md).

## Start

- **Windows program:** double-click `yokogawa-cq1-viewer.exe`, or drag a run folder onto it.
- **Windows with Python:** double-click `start_viewer.bat`, or drag a run folder onto it.
- **Any system:** `python stack_browser.py ["<run folder>"]`

Then open the run folder (the one that contains `Image\`).

## More

- [Install guide](docs/INSTALL.md): get it, install, update, remove
- [User guide](docs/USER_GUIDE.md): what you can open, keys, features, files it writes, settings, troubleshooting
- [For developers](docs/DEVELOPER.md): code map, test

Companion to the [CQ1 image processing toolkit](https://github.com/mschrmschr/yokogawa-cq1-image-processing-toolkit)
(stack assembly and stitching). Tested on Windows 10 with Python 3.10.

## License

MIT, see [LICENSE](LICENSE).
