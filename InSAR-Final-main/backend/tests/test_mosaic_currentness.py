"""Currentness and replacement of a slice mosaic (scripts/mosaic_slices.py), with the injected NumPy reader
and writer (no GDAL needed; the GDAL path is tests/test_mosaic_gdal.py). SYNTHETIC arrays only.

Until 2026-12-05 `is_current` trusted directory names and modification times, and `mosaic_group` removed the
previous product before moving the new one in: a slice re-delivered with its old mtime, another directory of
the same name, or an output removed after the mosaic all read as current, and a failed rename lost the
previous valid mosaic.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from scripts import mosaic_slices as M


def read(p):
    with open(p, "rb") as f:
        return np.load(f)


def write(template, out, arr):
    with open(out, "wb") as f:
        np.save(f, arr)


def _slices(root: Path):
    yy, xx = np.mgrid[0:40, 0:30]
    truth = (0.3 * yy + 0.1 * xx + 2.0).astype(np.float32)
    out = []
    for name, rows, off in (("n-A130-25010112-1173", yy < 24, 0.0), ("n-A130-25010112-1178", yy >= 16, 7.5)):
        d = root / name
        d.mkdir(parents=True)
        write(None, d / f"{name}_unw_phase.tif", np.where(rows, truth - off, 0).astype(np.float32))
        write(None, d / f"{name}_corr.tif", np.where(rows, 0.7, 0).astype(np.float32))
        (d / f"{name}.txt").write_text(name)
        out.append(d)
    return out


def _mosaic(s, out):
    return M.mosaic_group(s, out, read=read, write=write)


def test_content_not_timestamps_or_names_decides_currentness(tmp_path):
    s = _slices(tmp_path / "st")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    doc = _mosaic(s, out)
    assert M.is_current(out, s) and doc["format"] == "pe-insar-slice-mosaic/2" and doc["verified"] is True
    p = next(s[1].glob("*_unw_phase.tif"))
    st = p.stat()
    write(None, p, read(p) + np.where(read(p) != 0, 1.0, 0).astype(np.float32))
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))                     # the old timestamp, new content
    assert not M.is_current(out, s)
    _mosaic(s, out)
    assert M.is_current(out, s)
    (out / "mosaic.json").write_text(json.dumps({**json.loads((out / "mosaic.json").read_text()),
                                                 "format": "pe-insar-slice-mosaic/1"}))
    assert not M.is_current(out, s)                                       # a mosaic of the old format is rebuilt
    _mosaic(s, out)
    next(out.glob("*_corr.tif")).unlink()
    assert not M.is_current(out, s)                                       # an output went missing
    _mosaic(s, out)
    assert not M.is_current(out, list(reversed(s)))                       # the order is part of the identity
    with pytest.raises(M.MosaicRefused, match="listed twice"):
        _mosaic([s[0], s[0]], out)


def test_a_failed_swap_puts_the_previous_mosaic_back(tmp_path, monkeypatch):
    s = _slices(tmp_path / "st")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    _mosaic(s, out)
    previous = {p.name: p.read_bytes() for p in out.iterdir()}
    p = next(s[1].glob("*_unw_phase.tif"))
    write(None, p, read(p) + np.where(read(p) != 0, 0.5, 0).astype(np.float32))
    real_rename = os.rename

    def rename(src, dst):
        if ".tmp-" in str(src):
            raise OSError(5, "Input/output error (injected)")
        return real_rename(src, dst)
    monkeypatch.setattr(M.os, "rename", rename)
    with pytest.raises(OSError, match="injected"):
        _mosaic(s, out)
    monkeypatch.undo()
    assert {p.name: p.read_bytes() for p in out.iterdir()} == previous
    assert [p.name for p in out.parent.iterdir()] == [out.name]           # nothing half-built is left
    assert not M.is_current(out, s)                                       # stale: never presented as current


def test_a_write_that_does_not_read_back_is_refused_and_the_previous_product_kept(tmp_path):
    s = _slices(tmp_path / "st")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    _mosaic(s, out)
    previous = {p.name: p.read_bytes() for p in out.iterdir()}
    p = next(s[0].glob("*_corr.tif"))
    write(None, p, np.where(read(p) != 0, 0.9, 0).astype(np.float32))

    def bad_write(template, dst, arr):
        write(template, dst, np.zeros_like(arr) if dst.name.endswith("_corr.tif") else arr)
    with pytest.raises(M.MosaicRefused, match="does not read back"):
        M.mosaic_group(s, out, read=read, write=bad_write)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == previous
    assert [p.name for p in out.parent.iterdir()] == [out.name]


def test_recover_restores_a_product_moved_aside_by_an_interrupted_swap(tmp_path):
    s = _slices(tmp_path / "st")
    out = tmp_path / "clipped" / "n-A130-250101250113-m2"
    _mosaic(s, out)
    previous = {p.name: p.read_bytes() for p in out.iterdir()}
    os.rename(out, out.with_name(f".{out.name}.prev-1-aa"))
    (out.with_name(f".{out.name}.tmp-1-bb")).mkdir()
    M.recover(out)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == previous and M.is_current(out, s)
    assert [p.name for p in out.parent.iterdir()] == [out.name]
