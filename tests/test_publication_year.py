from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import Book, Language
from app.services.importers.base import BookImporter, BookMetadata
from app.services.importers.context import ImportContext
from app.services.importers.steps.creation import BookCreationStep
from app.services.importers.steps.extract_metadata import ExtractMetadataStep
from app.services.metadata_resync import FIELD_LABELS
from app.services.publication_year import parse_publication_year


class _StubImporter:
    FORMAT = "epub"
    file_path = None

    def __init__(self, catalog):
        self.catalog = catalog


class _ResyncImporter(BookImporter):
    FORMAT = "epub"

    def __init__(self, catalog, published_date):
        super().__init__(file=None, tags=set(), catalog=catalog, file_path="book.epub")
        self.published_date = published_date
        self._checksum = "checksum"

    def get_resync_pipeline(self):
        return [ExtractMetadataStep()]

    def get_metadata(self):
        return BookMetadata(
            title="Book",
            authors=[],
            description=None,
            publisher=None,
            languages=["en"],
            tags=None,
            published_date=self.published_date,
        )

    def extract_cover(self):
        return None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (datetime(2020, 5, 17, tzinfo=UTC), 2020),
        (2020, 2020),
        ("2020", 2020),
        ("2020-05-17", 2020),
        ("17 May 2020", 2020),
        ("unknown", None),
        ("999", None),
        (2200, None),
    ],
)
def test_parse_publication_year(value, expected):
    assert parse_publication_year(value) == expected


def test_book_creation_stores_publication_year(store, make_catalog):
    catalog = make_catalog()
    language = Language(code="en", name="English")
    store.session.add(language)
    store.session.flush()
    ctx = ImportContext(
        store=store,
        importer=_StubImporter(catalog),
        metadata=BookMetadata(
            title="Book",
            authors=[],
            description=None,
            publisher=None,
            languages=["en"],
            tags=None,
            published_date="2019-03-15",
        ),
        checksum="checksum",
        language=language,
    )

    BookCreationStep().process(ctx)

    assert ctx.book.publication_year == 2019


def test_resync_updates_publication_year_unless_manually_protected(make_catalog, make_book, store):
    catalog = make_catalog()
    book = make_book(catalog, checksum="checksum", file_path="book.epub")
    book.manually_updated_fields = [field for field in FIELD_LABELS if field != "publication_year"]
    importer = _ResyncImporter(catalog, "2020-05")

    assert importer.resync(store, book)
    assert book.publication_year == 2020

    book.manually_updated_fields.append("publication_year")
    importer.published_date = "2021"
    assert importer.resync(store, book)
    assert book.publication_year == 2020


def test_publication_year_can_be_edited_and_is_protected(make_catalog, make_book, store):
    catalog = make_catalog()
    book = make_book(catalog)
    book_id = book.id

    with TestClient(app) as client:
        response = client.post(
            f"/books/{book_id}/edit",
            data={"title": "Book", "language_code": "en", "publication_year": "1997"},
            follow_redirects=False,
        )

    assert response.status_code == 303
    store.session.expire_all()
    updated = store.session.get(Book, book_id)
    assert updated.publication_year == 1997
    assert "publication_year" in updated.manually_updated_fields


def test_invalid_publication_year_is_rejected_and_preserved_in_form(make_catalog, make_book):
    catalog = make_catalog()
    book = make_book(catalog)

    with TestClient(app) as client:
        response = client.post(
            f"/books/{book.id}/edit",
            data={"title": "Book", "language_code": "en", "publication_year": "unknown"},
        )

    assert response.status_code == 200
    assert "Invalid publication year." in response.text
    assert 'value="unknown"' in response.text


def test_publication_year_is_shown_in_book_metadata_and_catalog(make_catalog, make_book, store):
    catalog = make_catalog()
    book = make_book(catalog, "Dune")
    book.publication_year = 1965
    store.session.commit()

    with TestClient(app) as client:
        book_response = client.get(f"/books/{book.id}")
        catalog_response = client.get("/")
        edit_response = client.get(f"/books/{book.id}/edit")

    for response in (book_response, catalog_response, edit_response):
        assert response.status_code == 200
        assert "1965" in response.text
    assert "Publication year" in book_response.text
    assert 'name="publication_year"' in edit_response.text
    assert 'value="1965"' in edit_response.text
