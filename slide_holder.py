# file: slide_holder.py
"""Slide holder runs of the CQ1 (written 2026-12-06, user: "so far we are reading well plates but not the slide holder, it has
4 slide positions"). Read only; the run folder is the one with MeasurementProtocol.xml.

What the files say (checked on a 4-slide holder run):
  MeasurementProtocol.xml  <AdditionalAttachmentPath Name="4Slides">Add_Yokogawa_4Slides.xml  -> holder with slide positions
  Add_Yokogawa_4Slides.xml  one <ContainerSite> per slide position (4)
  <Well Number=n>           n = slide position (= the W#### of the file names); <Areas> = the tissue areas (sections) of that
                            slide, each with its fields (here 3 x 3 = 9 per area)
  File names                W0002F0001 ... W0002F0045: fields are numbered per slide position over its areas in protocol order, so
                            area k holds fields (sum of the fields of areas 1..k-1)+1 ...
Hierarchy for the browser: slide position (W) -> area (A) -> field (F).
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

ICM = "{http://www.yokogawa.co.jp/LSC/ICMSchema/1.0}"
NS = {"icm": ICM[1:-1]}


@dataclass
class SlideHolder:
    name: str                                                  # e.g. "4Slides"
    positions: int                                             # slide positions of the holder (4)
    areas: Dict[int, List[int]] = field(default_factory=dict)  # slide position -> fields per area, in protocol order

    def area_of(self, well: int, f: int) -> Optional[Tuple[int, int]]:
        """(area number from 1, field number inside that area from 1) of field `f` on slide position `well`; None = unknown."""
        start = 0
        for a, n in enumerate(self.areas.get(well, []), 1):
            if f <= start + n:
                return a, f - start
            start += n
        return None

    def n_areas(self, well: int) -> int:
        return len(self.areas.get(well, []))


def find_run(path: str) -> Optional[str]:
    p = os.path.abspath(path)
    for _ in range(3):
        if os.path.isfile(os.path.join(p, "MeasurementProtocol.xml")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def load(path: str) -> Optional[SlideHolder]:
    """The slide holder of the run that contains `path`, or None when it is not a slide holder run. Raises when the files are
    there but cannot be read (until 2026-12-07 that also gave None, so a broken slide run silently looked like a well plate)."""
    run = find_run(path)
    if run is None:
        return None
    proto = ET.parse(os.path.join(run, "MeasurementProtocol.xml")).getroot()
    add = proto.find("icm:MeasurementTarget/icm:AdditionalAttachmentPath", NS)
    if add is None or "slide" not in (add.get(ICM + "Name", "") + (add.text or "")).lower():
        return None
    positions = 4
    add_file = os.path.join(run, (add.text or "").strip())
    if os.path.isfile(add_file):
        positions = len(list(ET.parse(add_file).getroot().iter(ICM + "ContainerSite"))) or positions
    areas: Dict[int, List[int]] = {}
    imaging = proto.find("icm:ImagingProtocol", NS)
    for w in imaging.iter(ICM + "Well"):
        counts = [len(a.findall("icm:Fields/icm:Field", NS)) for a in w.findall("icm:Areas/icm:Area", NS)]
        if counts:
            areas[int(w.get(ICM + "Number"))] = counts
    return SlideHolder(add.get(ICM + "Name", "slides"), positions, areas)
