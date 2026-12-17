# <img src="assets/logo_64.png" height="40" align="top" alt=""> Yokogawa CQ1 viewer

Fast, read-only viewer for **Yokogawa CQ1** runs: browse wells, fields, Z, channels and time courses straight from the run
folder, stitch tile scans on the fly, and export figures and videos. No stack assembly needed; raw data are never changed.

![The viewer with a DAPI channel](docs/images/screenshot_dapi.png)

## Install

**Windows, no Python needed:** download `yokogawa-cq1-viewer-windows-....zip` from
[Releases](https://github.com/mschrmschr/yokogawa-cq1-viewer/releases/latest), unzip, double-click
`yokogawa-cq1-viewer.exe`.

**With Python:** download the ZIP (green **Code** button) or `git clone https://github.com/mschrmschr/yokogawa-cq1-viewer.git`,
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
