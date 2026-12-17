<img src="assets/logo_128.png" width="80" alt="Yokogawa CQ1 viewer icon">

# Yokogawa CQ1 viewer

Fast, read-only viewer for **Yokogawa CQ1** runs: browse wells, fields, Z, channels and time courses straight from the run
folder, stitch tile scans on the fly, and export figures and videos. No stack assembly needed; raw data are never changed.

![The viewer with a DAPI channel](docs/images/screenshot_dapi.png)

## Install

```
conda env create -f environment.yml
conda activate cq1-viewer
```

or `pip install -r requirements.txt` (Python 3.10 or newer).

## Start

- **Windows:** double-click `start_viewer.bat`, or drag a run folder onto it.
- **Any system:** `python stack_browser.py ["<run folder>"]`

Then open the run folder (the one that contains `Image\`).

## More

- [User guide](docs/USER_GUIDE.md): what you can open, keys, features, files it writes, settings, troubleshooting
- [For developers](docs/DEVELOPER.md): code map, test

Companion to the [CQ1 image processing toolkit](https://github.com/mschrmschr/yokogawa-cq1-image-processing-toolkit)
(stack assembly and stitching). Tested on Windows 10 with Python 3.10.

## License

MIT, see [LICENSE](LICENSE).
