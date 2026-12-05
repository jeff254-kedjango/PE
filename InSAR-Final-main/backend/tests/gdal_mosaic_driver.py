"""Runs in a Python WITH GDAL's bindings (the system /usr/bin/python3, or INSAR_GDAL_PYTHON) on behalf of
tests/test_mosaic_gdal.py — the insar virtualenv has no `osgeo`. Not a test module itself.

    python3 tests/gdal_mosaic_driver.py BACKEND_DIR COMMAND SPEC.json

COMMAND
  make      write GeoTIFFs with GDAL from .npy arrays: {"path", "npy", "geotransform", "epsg", "dtype", "nodata"}
            or {"items": [such objects]}
  inspect   reopen a GeoTIFF with GDAL: prints its size, geotransform, EPSG, PROJ string, data type, no-data and
            band count, and saves band 1 to {"npy_out"}
  mosaic    scripts.mosaic_slices.mosaic_group with its PRODUCTION GDAL reader and writer, optionally with one
            injected failure: {"slices", "out", "fail": null | "raise_after_first_write" | "corrupt_after_write"}
  current   scripts.mosaic_slices.is_current: {"slices", "out"}

Prints one JSON document on stdout. Everything it reads and writes is SYNTHETIC test material.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    backend, cmd, spec_path = argv[1], argv[2], argv[3]
    sys.path.insert(0, backend)
    import numpy as np
    from osgeo import gdal, osr
    spec = json.loads(Path(spec_path).read_text())

    if cmd == "make":
        for item in spec.get("items", [spec]):
            arr = np.load(item["npy"])
            dtype = getattr(gdal, f"GDT_{item['dtype']}")
            ds = gdal.GetDriverByName("GTiff").Create(item["path"], arr.shape[1], arr.shape[0], 1, dtype)
            ds.SetGeoTransform(item["geotransform"])
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(int(item["epsg"]))
            ds.SetProjection(srs.ExportToWkt())
            band = ds.GetRasterBand(1)
            if item.get("nodata") is not None:
                band.SetNoDataValue(item["nodata"])
            band.WriteArray(arr)
            ds = None
        print(json.dumps({"ok": True}))
        return 0

    if cmd == "inspect":
        ds = gdal.Open(spec["path"])
        if ds is None:
            print(json.dumps({"ok": False, "error": "cannot open"}))
            return 0
        band = ds.GetRasterBand(1)
        srs = osr.SpatialReference()
        srs.ImportFromWkt(ds.GetProjection())
        srs.AutoIdentifyEPSG()
        np.save(spec["npy_out"], band.ReadAsArray())
        print(json.dumps({"ok": True, "size": [ds.RasterXSize, ds.RasterYSize], "bands": ds.RasterCount,
                          "geotransform": list(ds.GetGeoTransform()), "epsg": srs.GetAuthorityCode(None),
                          "proj4": srs.ExportToProj4().strip(), "dtype": gdal.GetDataTypeName(band.DataType),
                          "nodata": band.GetNoDataValue()}))
        return 0

    from scripts import mosaic_slices as M
    slices = [Path(p) for p in spec["slices"]]
    if cmd == "current":
        print(json.dumps({"ok": True, "current": M.is_current(Path(spec["out"]), slices)}))
        return 0
    if cmd == "mosaic":
        write = M.write_like
        fail = spec.get("fail")
        writes = []
        if fail == "raise_after_first_write":
            def write(template, out, array):                     # noqa: F811 — the injected failure
                if writes:
                    raise OSError(28, "No space left on device (injected)")
                writes.append(out)
                M.write_like(template, out, array)
        elif fail == "corrupt_after_write":
            def write(template, out, array):                     # noqa: F811 — a write GDAL did not finish
                M.write_like(template, out, array)
                writes.append(out)
                if len(writes) == 2:
                    data = Path(out).read_bytes()
                    Path(out).write_bytes(data[: len(data) // 2])
        try:
            doc = M.mosaic_group(slices, Path(spec["out"]), write=write)
        except Exception as e:  # noqa: BLE001 — reported to the test
            print(json.dumps({"ok": False, "error": type(e).__name__, "message": str(e)}))
            return 0
        print(json.dumps({"ok": True, "doc": doc, "gdal_version": gdal.__version__}))
        return 0
    print(json.dumps({"ok": False, "error": f"unknown command {cmd}"}))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
