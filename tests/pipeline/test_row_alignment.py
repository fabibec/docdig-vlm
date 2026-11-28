"""Row alignment: LLM rows are moved to the printed rows that actually hold handwriting."""

import json

import cv2
import numpy as np
import pytest

from backend.pipeline.models.llm_responses import ExtractionResult, PageTable, TableRow, Uncertainty
from backend.pipeline.models.results import PageGeometry
from backend.pipeline.row_alignment import align_rows, load_row_ink, row_ink
from backend.pipeline.steps import LlmPostprocessor
from backend.pipeline.steps.llm_postprocessor import finalize_page
from tests.pipeline.test_llm_postprocessor import read_page, write_page

ROW_H, HEADER_H = 40, 50
COL_BOUNDS = [8, 150, 500, 600, 700, 850, 950, 1050, 1150, 1250, 1350, 1500]


def geometry(n_rows: int = 50) -> PageGeometry:
    rows = [(HEADER_H + i * ROW_H, HEADER_H + (i + 1) * ROW_H) for i in range(n_rows)]
    return PageGeometry(
        width=1510, height=HEADER_H + n_rows * ROW_H + 5, header=(0, HEADER_H), row_bounds=rows, col_bounds=COL_BOUNDS
    )


def form(geom: PageGeometry, written: set[int], skew_px: int = 0) -> np.ndarray:
    """A yellowish form with a grid, a printed digit in every row and "handwriting" in the 1-based ``written``
    rows. ``skew_px`` shifts the vertical grid lines a bit, as on a slightly skewed scan."""
    img = np.full((geom.height, geom.width, 3), (170, 225, 240), np.uint8)
    for y0, _ in [geom.header, *geom.row_bounds]:
        cv2.line(img, (0, y0), (geom.width, y0), (40, 40, 40), 2)
    for x in geom.col_bounds:
        cv2.line(img, (x, 0), (x + skew_px, geom.height), (40, 40, 40), 2)
    ring_x0, ring_x1 = geom.col_bounds[0], geom.col_bounds[1]
    for n, (_y0, y1) in enumerate(geom.row_bounds, start=1):
        # printed row digit, right-aligned in the ring column: never counts as handwriting
        cv2.putText(img, str(n % 10), (ring_x1 - 25, y1 - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (20, 20, 20), 2)
        if n in written:
            cv2.putText(img, "9035", (ring_x0 + 15, y1 - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (120, 60, 30), 2)
            x0 = geom.col_bounds[1]
            cv2.putText(img, "Birkenzeisig", (x0 + 30, y1 - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (120, 60, 30), 2)
    return img


def row(n: int, ring: str = "", **values) -> TableRow:
    base = dict.fromkeys(TableRow.model_fields, "") | {"row_number": n, "ring_no": ring}
    return TableRow.model_validate(base | values)


def bird(n: int, ring: str) -> TableRow:
    return row(n, ring, species="Birkenzeisig", age="Fnd", wing_length_mm="70", weight_g="12")


def result(rows: list[TableRow], uncertainties: list[Uncertainty] | None = None) -> ExtractionResult:
    table = PageTable(rows=rows, uncertainties=uncertainties or [], page_confidence=0.9)
    return ExtractionResult(source="fake/model", table=table, input_tokens=1, output_tokens=1, estimated_cost=0.0)


def skipped_empty_rows(n_rows: int = 50, empty_top: int = 8) -> list[TableRow]:
    """What the LLM returned on the bad page: the empty top rows skipped, made-up rings at the end."""
    filled = n_rows - empty_top
    return [bird(i, str(90358 + i)) for i in range(1, filled + 1)] + [
        row(i, str(90358 + i)) for i in range(filled + 1, n_rows + 1)
    ]


# ---------- row_ink ----------


@pytest.mark.parametrize("skew_px", [0, 3])
def test_row_ink_finds_handwritten_rows_and_ignores_grid_and_printed_digits(skew_px):
    geom = geometry()
    written = set(range(9, 51)) - {20, 33}
    ink = row_ink(form(geom, written, skew_px), geom)
    assert [n for n, has in enumerate(ink, start=1) if has] == sorted(written)


def test_row_ink_of_blank_and_fully_written_forms():
    geom = geometry(10)
    assert row_ink(form(geom, set()), geom) == [False] * 10
    assert row_ink(form(geom, set(range(1, 11))), geom) == [True] * 10


def test_row_ink_ignores_rows_outside_the_image():
    geom = geometry(5)
    img = form(geom, {1, 2})[: HEADER_H + 2 * ROW_H]  # cut off after row 2
    assert row_ink(img, geom) == [True, True, False, False, False]


def test_load_row_ink_reads_the_cropped_files(tmp_path):
    geom = geometry(5)
    cv2.imwrite(str(tmp_path / "p001.jpg"), form(geom, {2, 3}))
    (tmp_path / "p001.geom.json").write_text(geom.model_dump_json(), encoding="utf-8")
    assert load_row_ink(tmp_path, 1) == [False, True, True, False, False]


def test_load_row_ink_skips_other_form_layouts(tmp_path):
    # another form version (more columns): the column layout is unknown, so no alignment
    geom = geometry(5).model_copy(update={"col_bounds": [*COL_BOUNDS, 1505]})
    cv2.imwrite(str(tmp_path / "p001.jpg"), form(geometry(5), {2}))
    (tmp_path / "p001.geom.json").write_text(geom.model_dump_json(), encoding="utf-8")
    assert load_row_ink(tmp_path, 1) is None


@pytest.mark.parametrize("broken", ["missing", "bad_json", "bad_image"])
def test_load_row_ink_returns_none_for_missing_or_broken_files(tmp_path, broken):
    geom = geometry(5)
    cv2.imwrite(str(tmp_path / "p001.jpg"), form(geom, {2}))
    (tmp_path / "p001.geom.json").write_text(geom.model_dump_json(), encoding="utf-8")
    if broken == "missing":
        (tmp_path / "p001.geom.json").unlink()
    elif broken == "bad_json":
        (tmp_path / "p001.geom.json").write_text(json.dumps({"width": "x"}), encoding="utf-8")
    else:
        (tmp_path / "p001.jpg").write_bytes(b"not a jpeg")
    assert load_row_ink(tmp_path, 1) is None


# ---------- align_rows ----------


def test_rows_shifted_up_over_empty_top_rows_are_moved_down():
    res = result(
        skipped_empty_rows(), [Uncertainty(row_number=10, column="Espèce", value_read="x", reason="r", confidence=0.5)]
    )
    ink = [False] * 8 + [True] * 42

    fixes = align_rows(res, ink)

    rows = res.table.rows
    assert [r.row_number for r in rows] == list(range(1, 51))
    assert all(not r.ring_no and not r.species for r in rows[:8])
    assert (rows[8].ring_no, rows[8].species) == ("90359", "Birkenzeisig")
    assert rows[49].ring_no == "90400"
    assert res.table.uncertainties[0].row_number == 18  # follows its row
    moved = [f for f in fixes if f.column == "row_number"]
    dropped = [f for f in fixes if f.column == "ring_no"]
    assert len(moved) == 42 and (moved[0].original, moved[0].value, moved[0].row_number) == ("1", "9", 9)
    assert [(f.row_number, f.original, f.value) for f in dropped][:2] == [(43, "90401", ""), (44, "90402", "")]
    assert len(dropped) == 8 and all(f.rule == "rows" for f in fixes)


def test_rows_shifted_down_are_moved_up():
    rows = [row(1), row(2)] + [bird(i, str(i)) for i in range(3, 11)]
    res = result(rows)

    align_rows(res, [True] * 8 + [False] * 2)

    assert [r.ring_no for r in res.table.rows] == [str(i) for i in range(3, 11)] + ["", ""]
    assert [r.row_number for r in res.table.rows] == list(range(1, 11))


def test_missing_rows_are_padded_to_the_printed_row_count():
    res = result([bird(i, str(i)) for i in range(1, 43)])  # LLM returned only the 42 written rows

    align_rows(res, [False] * 8 + [True] * 42)

    assert len(res.table.rows) == 50
    assert res.table.rows[8].ring_no == "1" and res.table.rows[49].ring_no == "42"


def test_aligned_rows_are_left_alone():
    rows = [row(i) for i in range(1, 9)] + [bird(i, str(i)) for i in range(9, 51)]
    res = result(rows)
    before = res.model_dump()

    assert align_rows(res, [False] * 8 + [True] * 42) == []
    assert res.model_dump() == before


def test_small_gain_is_not_worth_a_shift():
    # one stray stain in an otherwise empty top row: shifting would win only one row
    rows = [bird(i, str(i)) for i in range(1, 11)]
    res = result(rows)
    before = res.model_dump()

    assert align_rows(res, [False] + [True] * 9) == []
    assert res.model_dump() == before


def test_no_shift_when_even_the_best_one_matches_poorly():
    # ink and LLM rows have little in common (wrong geometry, bad scan): a shift would only be a guess
    rows = [bird(i, str(i)) for i in range(1, 11)] + [row(i) for i in range(11, 51)]
    # shifting by 20 matches 40 of 50 rows (20 more than now), still too unsure
    ink = [False] * 20 + [True] * 10 + [i % 2 == 0 for i in range(20)]
    res = result(rows)
    assert align_rows(res, ink) == []


def test_never_drops_rows_with_bird_data():
    # the shift would push a row with measurements off the page: keep everything as the LLM returned it
    rows = skipped_empty_rows()
    rows[-1] = bird(50, "90408")
    res = result(rows)
    before = res.model_dump()

    assert align_rows(res, [False] * 8 + [True] * 42) == []
    assert res.model_dump() == before


@pytest.mark.parametrize("ink", [[], [True] * 3])
def test_unusable_ink_changes_nothing(ink):
    res = result(skipped_empty_rows(10, 2))
    before = res.model_dump()
    assert align_rows(res, ink) == []
    assert res.model_dump() == before


def test_uncertainties_of_dropped_or_unknown_rows():
    res = result(
        skipped_empty_rows(10, 2),
        [
            Uncertainty(row_number=10, column="Bague", value_read="10", reason="r", confidence=0.1),
            Uncertainty(row_number=None, column="page", value_read="", reason="r", confidence=0.1),
            Uncertainty(row_number=99, column="Bague", value_read="", reason="r", confidence=0.1),
        ],
    )
    align_rows(res, [False] * 2 + [True] * 8)
    assert [u.row_number for u in res.table.uncertainties] == [None, 99]


# ---------- step ----------


def test_step_aligns_rows_with_the_cropped_image(make_task):
    task = make_task()
    geom = geometry()
    cropped = task.step_dir("cropped")
    cropped.mkdir(parents=True)
    cv2.imwrite(str(cropped / "p001.jpg"), form(geom, set(range(9, 51))))
    (cropped / "p001.geom.json").write_text(geom.model_dump_json(), encoding="utf-8")
    write_page(task, 1, skipped_empty_rows())

    LlmPostprocessor().execute(task)

    res = read_page(task, 1)
    assert res.table.rows[8].ring_no == "90359" and res.table.rows[0].ring_no == ""
    assert sum(f.rule == "rows" for f in res.postprocessed) == 50

    LlmPostprocessor().execute(task)  # idempotent
    assert read_page(task, 1).model_dump() == res.model_dump()


def test_finalize_page_aligns_batch_results(tmp_path):
    geom = geometry()
    cv2.imwrite(str(tmp_path / "p001.jpg"), form(geom, set(range(9, 51))))
    (tmp_path / "p001.geom.json").write_text(geom.model_dump_json(), encoding="utf-8")
    res = result(skipped_empty_rows())

    finalize_page(tmp_path / "processed", 1, res, cropped_dir=tmp_path)

    assert res.table.rows[8].ring_no == "90359"
    assert (tmp_path / "processed" / "p001.json").exists()


def test_step_without_crops_skips_alignment(make_task):
    task = make_task()
    write_page(task, 1, skipped_empty_rows())
    LlmPostprocessor().execute(task)
    assert read_page(task, 1).table.rows[0].ring_no == "90359"
