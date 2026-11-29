"""Offline stand-ins for the ESA ISM nowcast feed and a loader for capture/ism_capture.py.

The feed is one XML document per product (s4, sigma_phi, tec). Each grid cell is one record: a valid time, the
cell's lon and lat, a value and its error, in the shape capture/ism_capture.py's REC pattern reads.
"""
import importlib.util
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAPTURE_PATH = os.path.join(REPO, "capture", "ism_capture.py")
PRODUCTS = ("s4", "sigma_phi", "tec")


def grid_cells():
    """The 2.5 degree grid in feed order: lon fastest, -180..180 by 2.5, then lat -87.5..87.5 (145 x 71 cells)."""
    lons = [-180.0 + 2.5 * i for i in range(145)]
    lats = [-87.5 + 2.5 * j for j in range(71)]
    return [(f"{lon:.1f}", f"{lat:.1f}") for lat in lats for lon in lons]


def default_value(name, i):
    """A quiet ionosphere: small values that vary by cell so row order is visible in the output."""
    if name == "tec":
        return (5.0 + (i % 40), 1.0 + (i % 7))
    return (0.010 + (i % 50) / 1000.0, 0.02 + (i % 5) / 100.0)


def nowcast_xml(name, valid="2026-11-29T10:00:00.000Z", cells=None, value=None):
    cells = grid_cells() if cells is None else cells
    value = value or default_value
    parts = ["<?xml version='1.0' encoding='UTF-8'?><ns2:grid xmlns:ns2='urn:example:ism'>"]
    for i, (lon, lat) in enumerate(cells):
        v, e = value(name, i)
        parts.append(f"<ns2:record><ns2:date>{valid}</ns2:date><ns2:stringValue>{lon}</ns2:stringValue>"
                     f"<ns2:stringValue>{lat}</ns2:stringValue><ns2:stringValue>{v}</ns2:stringValue>"
                     f"<ns2:stringValue>{e}</ns2:stringValue></ns2:record>")
    parts.append("</ns2:grid>")
    return "".join(parts)


def feed(valid="2026-11-29T10:00:00.000Z", cells=None, value=None):
    """A full set of product documents, as fetch(name) would return them."""
    return {n: nowcast_xml(n, valid, cells, value) for n in PRODUCTS}


def load_capture(root, responses):
    """Import capture/ism_capture.py with its repo root set to `root` and fetch() answering from `responses`.

    The module reads sys.argv[1] at import time, so argv is set for the import and restored afterwards. No bytecode
    is written next to the capture script.
    """
    spec = importlib.util.spec_from_file_location("ism_capture_under_test", CAPTURE_PATH)
    mod = importlib.util.module_from_spec(spec)
    saved, no_pyc = sys.argv, sys.dont_write_bytecode
    sys.argv, sys.dont_write_bytecode = [CAPTURE_PATH, root], True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.argv, sys.dont_write_bytecode = saved, no_pyc
    mod.ROOT = root
    mod.real_fetch = mod.fetch
    calls = []

    def fake_fetch(name):
        calls.append(name)
        r = responses[name]
        if isinstance(r, BaseException):
            raise r
        return r

    mod.fetch = fake_fetch
    mod.fetch_calls = calls
    return mod
