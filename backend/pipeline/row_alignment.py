"""Move LLM rows to the printed rows that actually hold handwriting.

A form can start with empty printed rows (a list continued from another sheet). The LLM sometimes skips them:
it returns the first written row as row 1 and pads the end with made-up ring numbers. Every value then sits
too high and the review UI highlights the wrong rows.

``row_ink`` finds the handwritten rows on the cropped image; ``align_rows`` shifts the LLM rows as a block so
that its non-empty rows line up with them. It only shifts when that clearly matches better and no row with bird
data would fall off the page.
"""

from __future__ import annotations

import itertools
import logging
from pathlib import Path

import cv2
import numpy as np
from pydantic import ValidationError

from backend.pipeline.models.llm_responses import CellFix, ExtractionResult, TableRow
from backend.pipeline.models.pipeline_parts import page_stem
from backend.pipeline.models.results import PageGeometry

log = logging.getLogger(__name__)

# A pixel is ink if it is this much darker than the paper around it (grey levels, 0-255).
INK_CONTRAST = 50
# Median window for the paper level; much wider than a pen stroke.
PAPER_WINDOW = 31
# The ring column prints the row's last digit on the right; only its left part holds handwriting.
RING_HANDWRITING_SHARE = 0.7
# A shift has to match this many more rows than the LLM's own numbering ...
MIN_GAIN = 3
# ... and this share of all rows; below that the ink and the LLM disagree too much to trust either.
MIN_MATCH = 0.9
# The form this is tuned for: 11 printed columns (12 grid lines). Other layouts are skipped.
FORM_COL_LINES = 12


def _cell_has_ink(dark: np.ndarray, x0: int, x1: int, y0: int, y1: int) -> bool:
    """Ink inside the cell, away from its grid lines (scans are slightly skewed, so the margins are generous)."""
    h, w = y1 - y0, x1 - x0
    my, mx = max(3, h // 5), max(6, w // 8)
    cell = dark[max(0, y0 + my) : max(0, y1 - my), max(0, x0 + mx) : max(0, x1 - mx)]
    # Real pages: empty cells <= 10 dark pixels, a ditto mark ~50, a word several hundred (row height ~40 px).
    return int(cell.sum()) >= max(15, round(0.02 * h * h))


def row_ink(image: np.ndarray, geometry: PageGeometry) -> list[bool]:
    """Per printed data row (top to bottom): is anything handwritten in it? ``image`` is the cropped table."""
    grey = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    paper = cv2.medianBlur(grey, PAPER_WINDOW)
    dark = (paper.astype(np.int16) - grey.astype(np.int16)) > INK_CONTRAST

    cols = list(itertools.pairwise(geometry.col_bounds))
    if cols:
        x0, x1 = cols[0]
        cols[0] = (x0, x0 + round((x1 - x0) * RING_HANDWRITING_SHARE))
    return [any(_cell_has_ink(dark, x0, x1, y0, y1) for x0, x1 in cols) for y0, y1 in geometry.row_bounds]


def load_row_ink(cropped_dir: Path, num: int) -> list[bool] | None:
    """``row_ink`` of ``cropped/pNNN.jpg`` + ``.geom.json``; None if either is missing or unreadable, or the
    page is another form layout."""
    stem = page_stem(num)
    image_path, geom_path = cropped_dir / f"{stem}.jpg", cropped_dir / f"{stem}.geom.json"
    if not image_path.is_file() or not geom_path.is_file():
        return None
    try:
        geometry = PageGeometry.model_validate_json(geom_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as e:
        log.warning("Row alignment skipped, unreadable geometry %s: %s", geom_path.name, e, extra={"page": num})
        return None
    if len(geometry.col_bounds) != FORM_COL_LINES:
        log.debug("Row alignment skipped, %d column lines", len(geometry.col_bounds), extra={"page": num})
        return None
    image = cv2.imread(str(image_path), cv2.IMREAD_GRAYSCALE)
    if image is None:
        log.warning("Row alignment skipped, unreadable image %s", image_path.name, extra={"page": num})
        return None
    return row_ink(image, geometry)


def _has_data(row: TableRow) -> bool:
    """Anything besides the ring number (the LLM continues ring numbers into empty rows)."""
    return any(str(v).strip() for k, v in row.model_dump().items() if k not in ("row_number", "ring_no"))


def _best_shift(has: list[bool], ink: list[bool]) -> int:
    """Shift s (LLM row j -> printed row j + s) that matches the most rows; ties go to the smallest |s|."""

    def score(s: int) -> int:
        return sum(ink[i] == (0 <= i - s < len(has) and has[i - s]) for i in range(len(ink)))

    shifts = sorted(range(-len(has) + 1, len(ink)), key=abs)
    best = max(shifts, key=score)  # max keeps the first maximum, i.e. the smallest |s|
    if score(best) - score(0) < MIN_GAIN or score(best) < MIN_MATCH * len(ink):
        return 0
    return best


def align_rows(result: ExtractionResult, ink: list[bool]) -> list[CellFix]:
    """Shift ``result``'s rows in place to match ``ink`` (one bool per printed row). Returns the changes:
    one ``row_number`` fix per moved row and one ``ring_no`` fix per dropped made-up ring number."""
    rows = result.table.rows
    if not ink or len(rows) > len(ink):
        return []  # geometry and LLM disagree on the row count: nothing to align against
    if len({r.row_number for r in rows}) != len(rows):
        return []  # duplicate row numbers: uncertainties could not be mapped
    has = [_has_data(r) for r in rows]
    shift = _best_shift(has, ink)
    if shift == 0:
        return []
    dropped = [r for j, r in enumerate(rows) if not 0 <= j + shift < len(ink)]
    if any(_has_data(r) for r in dropped):
        return []  # never throw away measurements

    blank = dict.fromkeys(TableRow.model_fields, "")
    by_position = {j + shift: r for j, r in enumerate(rows)}
    new_number = {r.row_number: j + shift + 1 for j, r in enumerate(rows) if 0 <= j + shift < len(ink)}
    fixes = [
        CellFix(
            row_number=new_number[r.row_number],
            column="row_number",
            original=str(r.row_number),
            value=str(new_number[r.row_number]),
            rule="rows",
        )
        for r in rows
        if r.row_number in new_number and (r.ring_no.strip() or _has_data(r))
    ] + [
        CellFix(row_number=r.row_number, column="ring_no", original=r.ring_no, value="", rule="rows")
        for r in dropped
        if r.ring_no.strip()
    ]

    result.table.rows = [
        by_position[i].model_copy(update={"row_number": i + 1})
        if i in by_position
        else TableRow.model_validate(blank | {"row_number": i + 1})
        for i in range(len(ink))
    ]
    kept = []
    for u in result.table.uncertainties:
        if u.row_number is None or u.row_number not in {r.row_number for r in rows}:
            kept.append(u)
        elif u.row_number in new_number:
            kept.append(u.model_copy(update={"row_number": new_number[u.row_number]}))
    result.table.uncertainties = kept
    return fixes
