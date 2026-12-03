"""Height of a LoD1 prism (02 §7.2, 04 §heights): an assertion when the sources carry exactly one, else a NOMINAL
drawing height labelled "height unknown". Nothing is estimated, and floors are never derived from a height.

M4 candidates carry no height (`height_m` NULL, `height_status` 'unknown'). The only height statements in the accepted
inventory are source attributes of member footprints: the OSM `height` tag and Microsoft's `height` property
(`source_height_m`). They are UNVERIFIED source statements — `height_kind = source_reported`, never "measured".
"""
from __future__ import annotations

import re

from . import HEIGHT_NOMINAL, HEIGHT_SOURCE_REPORTED

_PLAIN_NUMBER = re.compile(r"\d+(?:\.\d+)?\Z")
_PLAIN_INTEGER = re.compile(r"\d+\Z")
NO_LEVELS = -1


def parse_height(value) -> float | None:
    """A source height statement -> metres, or None when it is not ONE plain non-negative decimal number.
    '12', '7.5' are accepted; '12 m', '3;5', '40 ft', '~10', '-3', '' are not interpreted (they are counted)."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value == value else None
    s = str(value).strip()
    return float(s) if _PLAIN_NUMBER.match(s) else None


def decide(values, levels_values, nominal_height_m: float, max_source_height_m: float):
    """-> (height_m, height_kind, levels, note).

    `values`: the height statements of the candidate's member footprints (raw tag strings or numbers).
    `levels_values`: their OSM `building:levels` statements. `note` names why a statement was not used, else None.
    """
    note = None
    stated = [v for v in values if v is not None and str(v).strip() != ""]
    parsed = {parse_height(v) for v in stated}
    if stated and None in parsed:
        note = "unparsed_source_height"
    usable = sorted(p for p in parsed if p is not None)
    height, kind = float(nominal_height_m), HEIGHT_NOMINAL
    if usable and note is None:
        if len(usable) > 1:
            note = "conflicting_source_heights"
        elif not (0.0 < usable[0] <= max_source_height_m):
            note = "source_height_out_of_range"
        else:
            height, kind = usable[0], HEIGHT_SOURCE_REPORTED
    levels = NO_LEVELS
    lv = {str(v).strip() for v in levels_values if v is not None and str(v).strip() != ""}
    if len(lv) == 1:
        (only,) = lv
        if _PLAIN_INTEGER.match(only) and int(only) <= 32767:
            levels = int(only)
    return height, kind, levels, note
