"""Page metadata (ringer, year, first ring number): upload defaults, the meta_missing flag, PUT .../meta and the
rule that a page can't be finished (resolve_page) before its ringer and year are set."""

from datetime import date

import pytest

from backend.api.enums import DocStatus, FlagSource
from backend.api.flags import META_MISSING, META_ROW
from backend.api.models import Batch, Doc, Flag, Page
from backend.api.processing import processor
from backend.pipeline.models.results import DocResult
from tests.api.test_processing import _page, _row


def _meta_flags(factory, doc) -> list[Flag]:
    return [f for f in factory.all(Flag, doc_id=doc.id) if f.code == META_MISSING]


def _doc_without_meta(factory, *, status=DocStatus.review):
    """A processed doc whose only page has no metadata and an open meta_missing flag (+ the usual row flags)."""
    p = factory.processed_doc()
    page = factory.get(Page, p.page.id)

    async def clear():
        async with factory.api.session_maker() as s:
            stored = await s.get(Page, page.id)
            assert stored is not None
            stored.ringer = stored.year = stored.first_ring_no = None
            await s.commit()

    factory.api.run(clear)
    flag = factory.flag(p.doc, 1, META_ROW, code=META_MISSING, severity="error", message="metadata missing")
    factory.refresh_flags(p.doc)
    if status is not DocStatus.review:

        async def set_status():
            async with factory.api.session_maker() as s:
                d = await s.get(Doc, p.doc.id)
                assert d is not None
                d.status = status
                await s.commit()

        factory.api.run(set_status)
    return p, flag


# ---------- upload defaults ----------


def test_upload_stores_the_page_metadata_defaults_on_the_batch(api, factory):
    res = api.client.post(
        "/api/batches",
        data={"name": "B", "ringer": "  L. Jenni ", "year": "1977", "first_ring_no": " A 535501 "},
        files=[("files", ("a.pdf", b"%PDF-1.4", "application/pdf"))],
    )
    assert res.status_code == 201
    (batch,) = factory.all(Batch)
    assert (batch.ringer, batch.year, batch.first_ring_no) == ("L. Jenni", 1977, "A 535501")


def test_upload_without_defaults_leaves_them_empty(api, factory):
    assert api.upload().status_code == 201
    (batch,) = factory.all(Batch)
    assert (batch.ringer, batch.year, batch.first_ring_no) == (None, None, None)


@pytest.mark.parametrize(
    "data",
    [
        {"year": "1899"},
        {"year": str(date.today().year + 1)},
        {"year": "nineteen"},
        {"ringer": "x" * 121},
        {"first_ring_no": "x" * 41},
    ],
)
def test_upload_rejects_bad_defaults(api, factory, data):
    res = api.client.post(
        "/api/batches",
        data={"name": "B"} | data,
        files=[("files", ("a.pdf", b"%PDF-1.4", "application/pdf"))],
    )
    assert res.status_code == 422
    assert factory.all(Batch) == []


def test_upload_blank_ringer_counts_as_missing(api, factory):
    res = api.client.post(
        "/api/batches",
        data={"name": "B", "ringer": "   "},
        files=[("files", ("a.pdf", b"%PDF-1.4", "application/pdf"))],
    )
    assert res.status_code == 201
    assert factory.all(Batch)[0].ringer is None


# ---------- persist ----------


def test_persist_copies_batch_defaults_and_adds_no_meta_flag(api, factory):
    batch = factory.batch(ringer="L. Jenni", year=1977, first_ring_no="A 1")
    doc = factory.doc(batch, status=DocStatus.processing)
    api.run(processor._persist, doc.id, DocResult(pages=[_page(1, [_row(1, weight_g="12")], cost=0.0)]))
    (page,) = factory.all(Page, doc_id=doc.id)
    assert (page.ringer, page.year, page.first_ring_no) == ("L. Jenni", 1977, "A 1")
    assert _meta_flags(factory, doc) == []
    assert factory.get(Doc, doc.id).status is DocStatus.done


@pytest.mark.parametrize(
    "defaults",
    [{"ringer": None, "year": None}, {"ringer": "L. Jenni", "year": None}, {"ringer": None, "year": 1977}],
)
def test_persist_flags_every_page_without_complete_metadata(api, factory, defaults):
    doc = factory.doc(factory.batch(**defaults), status=DocStatus.processing)
    pages = [_page(1, [_row(1, weight_g="12")], cost=0.0), _page(2, [_row(1, weight_g="12")], cost=0.0)]
    api.run(processor._persist, doc.id, DocResult(pages=pages))

    flags = _meta_flags(factory, doc)
    assert sorted((f.page_num, f.row_idx, f.column, f.source) for f in flags) == [
        (1, META_ROW, None, FlagSource.rule),
        (2, META_ROW, None, FlagSource.rule),
    ]
    stored = factory.get(Doc, doc.id)
    assert (stored.status, stored.open_flags) == (DocStatus.review, 2)
    page = sorted(factory.all(Page, doc_id=doc.id), key=lambda p: p.num)[0]
    assert (page.ringer, page.year) == (defaults["ringer"], defaults["year"])


# ---------- read ----------


def test_page_rows_include_the_metadata(api, factory):
    p = factory.processed_doc()
    meta = api.client.get(f"/api/docs/{p.doc.slug}/page/1/rows").json()["meta"]
    assert meta == {"ringer": "Test Ringer", "year": 1990, "first_ring_no": None}


# ---------- PUT .../meta ----------


def test_set_meta_stores_it_and_resolves_the_meta_flag(api, factory):
    p, flag = _doc_without_meta(factory)
    api.events.clear()

    res = api.client.put(
        f"/api/docs/{p.doc.slug}/page/1/meta",
        json={"ringer": " L. Jenni ", "year": 1977, "first_ring_no": " A 535501 "},
    )

    assert res.status_code == 200
    assert res.json()["resolved_flag_ids"] == [flag.id]
    assert res.json()["doc"]["open_flags"] == len(p.flags)
    page = factory.get(Page, p.page.id)
    assert (page.ringer, page.year, page.first_ring_no) == ("L. Jenni", 1977, "A 535501")
    assert factory.get(Flag, flag.id).resolved is True
    assert all(factory.get(Flag, f.id).resolved is False for f in p.flags)  # row flags untouched
    assert api.event_types() == ["doc.status", "batch.updated", "review.pending"]


def test_set_meta_as_last_open_item_marks_doc_done(api, factory):
    p, _ = _doc_without_meta(factory)
    api.client.post(f"/api/docs/{p.doc.slug}/page/1/rows/1/resolve", json={})
    api.client.post(f"/api/docs/{p.doc.slug}/page/1/rows/2/resolve", json={})
    assert factory.get(Doc, p.doc.id).status is DocStatus.review  # rows done, metadata still missing

    res = api.client.put(f"/api/docs/{p.doc.slug}/page/1/meta", json={"ringer": "L. Jenni", "year": 1977})
    assert res.json()["doc"]["status"] == "done"


def test_set_meta_on_done_doc_edits_it(api, factory):
    p, _ = _doc_without_meta(factory, status=DocStatus.done)
    res = api.client.put(f"/api/docs/{p.doc.slug}/page/1/meta", json={"ringer": "B", "year": 2001})
    assert res.status_code == 200
    assert factory.get(Page, p.page.id).ringer == "B"


def test_set_meta_empty_ring_no_is_stored_as_none(api, factory):
    p, _ = _doc_without_meta(factory)
    api.client.put(f"/api/docs/{p.doc.slug}/page/1/meta", json={"ringer": "B", "year": 2001, "first_ring_no": "  "})
    assert factory.get(Page, p.page.id).first_ring_no is None


@pytest.mark.parametrize(
    "body",
    [
        {"year": 1977},
        {"ringer": "", "year": 1977},
        {"ringer": "   ", "year": 1977},
        {"ringer": "x" * 121, "year": 1977},
        {"ringer": "A"},
        {"ringer": "A", "year": 1899},
        {"ringer": "A", "year": date.today().year + 1},
        {"ringer": "A", "year": "1977a"},
        {"ringer": "A", "year": 1977, "first_ring_no": "x" * 41},
        {"ringer": ["A"], "year": 1977},
    ],
)
def test_set_meta_rejects_invalid_input(api, factory, body):
    p, flag = _doc_without_meta(factory)
    res = api.client.put(f"/api/docs/{p.doc.slug}/page/1/meta", json=body)
    assert res.status_code == 422
    assert factory.get(Page, p.page.id).ringer is None
    assert factory.get(Flag, flag.id).resolved is False


def test_set_meta_errors(api, factory):
    p, _ = _doc_without_meta(factory)
    body = {"ringer": "A", "year": 1977}
    assert api.client.put(f"/api/docs/{p.doc.slug}/page/7/meta", json=body).status_code == 404
    assert api.client.put("/api/docs/nope/page/1/meta", json=body).status_code == 404

    queued = factory.doc(factory.batch(), status=DocStatus.processing)
    factory.page(queued)
    assert api.client.put(f"/api/docs/{queued.slug}/page/1/meta", json=body).status_code == 409


# ---------- finishing a page needs metadata ----------


def test_resolve_page_without_metadata_is_rejected(api, factory):
    p, flag = _doc_without_meta(factory)
    res = api.client.post(f"/api/docs/{p.doc.slug}/page/1/resolve", json={"rows": {"1": {"weight_g": "12"}}})
    assert res.status_code == 409
    assert all(factory.get(Flag, f.id).resolved is False for f in [*p.flags, flag])
    assert factory.get(Doc, p.doc.id).status is DocStatus.review


def test_resolve_page_after_setting_metadata_finishes_it(api, factory):
    p, flag = _doc_without_meta(factory)
    api.client.put(f"/api/docs/{p.doc.slug}/page/1/meta", json={"ringer": "A", "year": 1977})
    res = api.client.post(f"/api/docs/{p.doc.slug}/page/1/resolve", json={})
    assert res.status_code == 200
    assert flag.id not in res.json()["resolved_flag_ids"]  # undo must never reopen the meta flag
    assert res.json()["doc"]["status"] == "done"


def test_resolve_row_never_resolves_the_meta_flag(api, factory):
    p, flag = _doc_without_meta(factory)
    for idx in (1, 2, 3):
        assert api.client.post(f"/api/docs/{p.doc.slug}/page/1/rows/{idx}/resolve", json={}).status_code == 200
    assert factory.get(Flag, flag.id).resolved is False
    assert factory.get(Doc, p.doc.id).open_flags == 1


def test_meta_flag_is_listed_with_row_zero(api, factory):
    p, flag = _doc_without_meta(factory)
    flags = api.client.get(f"/api/docs/{p.doc.slug}/flags", params={"open": True}).json()
    (meta,) = [f for f in flags if f["id"] == flag.id]
    assert (meta["row"], meta["column"], meta["code"]) == (META_ROW, None, META_MISSING)
