# For developers

[Back to the README](../README.md)

## Code map

| File | Role |
|---|---|
| `stack_browser.py` | the main window |
| `cq1_data.py`, `tile_scan.py` | reading CQ1 folders and stacks, tile-scan geometry |
| `plate_view.py`, `slide_holder.py`, `roi_map.py` | plate window, 4-slide holder runs, well map |
| `browse_extras.py`, `compare_view.py`, `ortho_clean.py` | extras (recent folders, histogram, ...), Compare view, 'clean' in Ortho |
| `video_export.py`, `play_temp.py`, `keep_mips.py`, `montage_frames.py` | videos, playback buffer, kept MIPs, montage CSV |
| `ui_layout.py`, `cq1_icon.py`, `assets\` | window style and icon |
| `cq1map\` | the two modules of the cq1map library used here (`acquisition`, `pretty`) |

## Test

```
python tests/test_synthetic.py
```

Writes a made-up run (1 well, 2 fields, 5 Z, 2 channels) into a temporary folder, checks reading, the icon, and (with a
display) opens the window off-screen and switches MIP, Ortho, all images, 'clean' and the next field. Ends with
`synthetic test ok`.
