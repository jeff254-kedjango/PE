"""The two supported rainfall providers, as their publishers describe them (evidence: README.md of this package).

Neither is a measurement of rain at the ground. Both are SATELLITE-DERIVED ESTIMATES, produced differently, on
different grids, in different units — they are never merged, averaged or substituted for each other here:

  TAMSAT 3.1   Meteosat thermal-infrared cold-cloud-duration, calibrated against an archive of rain-gauge records
               (calibration only — no gauge data are merged into a month). Africa only, 0.0375°, monthly TOTAL in mm.
  IMERG V07B   GPM multi-satellite passive-microwave + infrared estimates, Final Run, adjusted with the GPCC monthly
               rain-gauge analysis. Global, 0.1°, monthly MEAN RATE in mm/hr.

A value converted to a common unit (`monthly_total_mm`) is still that provider's estimate; the conversion changes
units, not meaning.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

MIB = 1024 * 1024


def size_limit(largest_verified_bytes: int) -> int:
    """Download limit: the largest verified legitimate artifact + 25 %, rounded up to a whole MiB."""
    with_margin = -(-largest_verified_bytes * 5 // 4)
    return -(-with_margin // MIB) * MIB


@dataclass(frozen=True)
class Provider:
    key: str
    dataset_id: str                 # directory and manifest dataset of the processed crops
    layer: str                      # twin raster layer
    source_id: str                  # twin data_source row (migration 0011)
    title: str
    producer: str
    product: str
    version: str
    estimation_method: str
    gauge_use: str
    quantity: str
    units: str                      # the unit the file must declare; anything else is refused
    resolution_deg: float
    lattice: Tuple[float, float]    # (lon, lat) of one cell centre: every cell centre is lattice + k * resolution
    temporal_resolution: str
    coverage: str
    first_month: Tuple[int, int]
    last_month: Optional[Tuple[int, int]]       # last month verified on the archive (None: open-ended)
    driver: str                     # GDAL driver the file is opened with (and only with)
    array: str                      # path of the rainfall array inside the file
    lat: str
    lon: str
    time: str
    plausible_max: float            # largest physically plausible value in `units` (validation ceiling)
    largest_verified_bytes: int
    largest_verified_ref: str
    hosts: Dict[str, Tuple[str, ...]]           # EXACT host -> allowed path prefixes
    auth: Optional[str]             # None, or "earthdata" (NASA Earthdata Login)
    licence: str
    licence_verified: bool
    licence_evidence: str
    citation: str
    doi: str
    notes: Tuple[str, ...] = field(default_factory=tuple)
    # (root attribute, text it must contain): what a file of THIS product version says about itself. A file whose
    # attribute says something else is another product or version and is refused; a file without the attribute is
    # read and recorded as "not declared" (the name and URL are then its only identity). None: no attribute of the
    # provider's files has been observed on a real file yet, so nothing is asserted about it.
    identity_attribute: Optional[Tuple[str, str]] = None

    @property
    def download_limit(self) -> int:
        return size_limit(self.largest_verified_bytes)

    def file_name(self, year: int, month: int) -> str:
        raise NotImplementedError

    def url(self, year: int, month: int) -> str:
        raise NotImplementedError

    def metadata_url(self, year: int, month: int) -> Optional[str]:
        return None

    def to_monthly_total_factor(self, year: int, month: int) -> float:
        """Multiply a value in `units` by this to get a monthly total in mm."""
        if self.units == "mm":
            return 1.0
        if self.units == "mm/hr":
            return 24.0 * calendar.monthrange(year, month)[1]
        raise ValueError(f"no monthly-total conversion for unit {self.units!r}")


class _Tamsat(Provider):
    BASE = "https://gws-access.jasmin.ac.uk/public/tamsat/rfe/data/v3.1/monthly/"

    def file_name(self, year, month):
        return f"rfe{year}_{month:02d}.v3.1.nc"

    def url(self, year, month):
        return f"{self.BASE}{year}/{month:02d}/{self.file_name(year, month)}"


class _Imerg(Provider):
    BASE = "https://gpm1.gesdisc.eosdis.nasa.gov/data/GPM_L3/GPM_3IMERGM.07/"

    def file_name(self, year, month):
        return f"3B-MO.MS.MRG.3IMERG.{year}{month:02d}01-S000000-E235959.{month:02d}.V07B.HDF5"

    def url(self, year, month):
        return f"{self.BASE}{year}/{self.file_name(year, month)}"

    collection = "GPM_3IMERGM.07"

    def metadata_url(self, year, month):
        """NASA CMR's public granule search for the month (no credentials): file name and exact size."""
        return ("https://cmr.earthdata.nasa.gov/search/granules.umm_json?short_name=GPM_3IMERGM&version=07"
                f"&temporal={year}-{month:02d}-01T00:00:00Z,{year}-{month:02d}-02T00:00:00Z&page_size=2")


TAMSAT = _Tamsat(
    key="tamsat", dataset_id="tamsat_v3_1_monthly", layer="rainfall_tamsat_v3_1_monthly", source_id="rain.tamsat_v3_1",
    title="TAMSAT Rainfall Estimate (RFE) version 3.1, monthly",
    producer="TAMSAT Research Group, Department of Meteorology, University of Reading, UK",
    product="TAMSAT RFE monthly (rfe)", version="3.1",
    estimation_method="satellite-derived estimate: Meteosat thermal-infrared cold-cloud duration, calibrated against "
                      "a rain-gauge archive",
    gauge_use="calibration only; no gauge data merged into the monthly field",
    quantity="monthly rainfall total (accumulation over the calendar month)", units="mm",
    resolution_deg=0.0375, lattice=(-19.0125, 38.025), temporal_resolution="monthly (calendar month)",
    coverage="Africa (land), 38.025N-35.9625S, 19.0125W-51.975E",
    first_month=(1983, 1), last_month=(2026, 10), driver="netCDF", array="/rfe", lat="/lat", lon="/lon", time="/time",
    plausible_max=3000.0,
    largest_verified_bytes=6_401_934, largest_verified_ref="rfe2010_04.v3.1.nc (all 526 files 1983-01..2026-10 measured 2026-11-30)",
    hosts={"gws-access.jasmin.ac.uk": ("/public/tamsat/rfe/data/v3.1/monthly/", "/public/tamsat/documents/")},
    auth=None,
    licence="CC BY 4.0 (TAMSAT Data Policy, February 2017)", licence_verified=True,
    licence_evidence="https://gws-access.jasmin.ac.uk/public/tamsat/documents/TAMSAT_Data_Policy_2017.pdf "
                     "(sha256 b0073b35cdd51c046fe6c26b87c7a7b6f6e57dda6f1ca90e6edbdafffad8b0f3)",
    citation="Maidment, R. I. et al. (2017), Sci. Data 4:170063, doi:10.1038/sdata.2017.63; Tarnavsky, E. et al. (2014), "
             "J. Appl. Meteor. Climatol. 53:2805-2822, doi:10.1175/JAMC-D-14-0016.1; Maidment, R. et al. (2014), "
             "J. Geophys. Res. 119:10619-10644, doi:10.1002/2014JD021927",
    doi="10.1038/sdata.2017.63",
    notes=("the unfilled estimate `rfe` is used; `rfe_filled` (gaps recovered) is not, so a missing month stays missing",
           "ocean and areas outside Africa are NoData (-9999) by design"),
    # observed on the real files of 2020 (2026-12-01): title = "TAMSAT Rainfall Estimate (RFE) - Version 3.1"
    identity_attribute=("title", "Version 3.1"),
)

IMERG = _Imerg(
    key="imerg", dataset_id="imerg_v07b_monthly", layer="rainfall_imerg_v07b_monthly", source_id="rain.gpm_imerg_v07b",
    title="GPM IMERG Final Precipitation L3 1 month 0.1 degree x 0.1 degree V07 (GPM_3IMERGM), file version V07B",
    producer="NASA Goddard Space Flight Center; distributed by the NASA GES DISC",
    product="GPM_3IMERGM (Grid/precipitation)", version="07 (V07B)",
    estimation_method="satellite-derived estimate: GPM constellation passive-microwave + geostationary infrared "
                      "(IMERG Final Run)",
    gauge_use="adjusted with the GPCC monthly rain-gauge analysis (Final Run)",
    quantity="monthly mean precipitation rate", units="mm/hr",
    resolution_deg=0.1, lattice=(-179.95, -89.95), temporal_resolution="monthly (calendar month)",
    coverage="global grid, 90N-90S, 180W-180E",
    first_month=(1998, 1), last_month=(2025, 9), driver="HDF5", array="/Grid/precipitation", lat="/Grid/lat",
    lon="/Grid/lon", time="/Grid/time",
    plausible_max=10.0,
    largest_verified_bytes=19_573_535,
    largest_verified_ref="3B-MO.MS.MRG.3IMERG.20160501-S000000-E235959.05.V07B.HDF5 (all 333 granules 1998-01..2025-09 "
                         "measured 2026-11-30 via NASA CMR; the largest confirmed by HEAD)",
    hosts={"gpm1.gesdisc.eosdis.nasa.gov": ("/data/GPM_L3/GPM_3IMERGM.07/", "/data-redirect"),
           "urs.earthdata.nasa.gov": ("/oauth/",), "cmr.earthdata.nasa.gov": ("/search/granules.umm_json",)},
    auth="earthdata",
    licence="NASA EOSDIS open data (CMR UseConstraints: EOSDIS data use and citation guidance) — licence text NOT VERIFIED",
    licence_verified=False,
    licence_evidence="https://cmr.earthdata.nasa.gov/search/collections.umm_json?short_name=GPM_3IMERGM&version=07",
    citation="Huffman, G.J., E.F. Stocker, D.T. Bolvin, E.J. Nelkin, J. Tan (2023), GPM IMERG Final Precipitation L3 "
             "1 month 0.1 degree x 0.1 degree V07, Greenbelt, MD, GES DISC, doi:10.5067/GPM/IMERG/3B-MONTH/07",
    doi="10.5067/GPM/IMERG/3B-MONTH/07",
    notes=("downloads need a NASA Earthdata Login account with the 'NASA GESDISC DATA ARCHIVE' application approved",
           "the stored value is the provider's mean rate in mm/hr; monthly_total_mm multiplies by the hours in the month"),
)

PROVIDERS: Dict[str, Provider] = {p.key: p for p in (TAMSAT, IMERG)}
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


def parse_month(text: str) -> Tuple[int, int]:
    m = _MONTH.match(text or "")
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise ValueError(f"month must be YYYY-MM, got {text!r}")
    return int(m.group(1)), int(m.group(2))


def months(start: Tuple[int, int], end: Tuple[int, int]):
    if end < start:
        raise ValueError(f"end month {end} is before start month {start}")
    y, m = start
    while (y, m) <= end:
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def check_range(p: Provider, start: Tuple[int, int], end: Tuple[int, int]) -> None:
    if start < p.first_month:
        raise ValueError(f"{p.key} starts {p.first_month[0]}-{p.first_month[1]:02d}; {start[0]}-{start[1]:02d} requested")
    if p.last_month and end > p.last_month:
        raise ValueError(f"{p.key}: the latest month verified on the archive is {p.last_month[0]}-{p.last_month[1]:02d}; "
                         f"{end[0]}-{end[1]:02d} requested")


def monthly_total_mm(p: Provider, value: float, year: int, month: int) -> float:
    """The provider's value as a monthly total in mm — a unit conversion only, never a cross-provider calibration."""
    return value * p.to_monthly_total_factor(year, month)
