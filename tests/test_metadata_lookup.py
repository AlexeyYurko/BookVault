from app.services.book_service import BookService
from app.services.metadata_lookup import (
    BookMetadata,
    GoogleBooksProvider,
    MetadataLookup,
    OpenLibraryEditionProvider,
    OpenLibrarySearchProvider,
)


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class _Client:
    def __init__(self, payload):
        self.payload = payload
        self.params = None

    def get(self, url, params):
        self.params = params
        return _Response(self.payload)


class _StubProvider:
    def __init__(self, source: str, publication_year: int | None):
        self.source = source
        self.publication_year = publication_year

    def lookup(self, query, isbn):
        return BookMetadata(
            title=f"Title from {self.source}",
            publication_year=self.publication_year,
            source=self.source,
        )


def test_google_books_lookup_reads_publication_year():
    client = _Client(
        {"items": [{"volumeInfo": {"title": "Book", "publishedDate": "2008-05"}}]}
    )

    metadata = GoogleBooksProvider(client).lookup("Book", None)

    assert metadata.publication_year == 2008


def test_open_library_edition_lookup_reads_publication_year():
    isbn = "9780306406157"
    client = _Client({f"ISBN:{isbn}": {"title": "Book", "publish_date": "May 2008"}})

    metadata = OpenLibraryEditionProvider(client).lookup(isbn, isbn)

    assert metadata.publication_year == 2008


def test_open_library_search_does_not_use_work_first_publication_year():
    client = _Client({"docs": [{"title": "Book", "first_publish_year": 1865}]})

    metadata = OpenLibrarySearchProvider(client).lookup("Book", None)

    assert metadata.publication_year is None
    assert "first_publish_year" not in client.params["fields"].split(",")


def test_metadata_lookup_enriches_first_result_from_fallback_providers():
    lookup = MetadataLookup(
        lambda *_: [
            _StubProvider("Google Books", None),
            _StubProvider("Open Library", 2008),
        ]
    )

    metadata = lookup.lookup("Book")

    assert metadata.title == "Title from Google Books"
    assert metadata.source == "Google Books"
    assert metadata.publication_year == 2008


def test_lookup_values_include_publication_year(store):
    values = BookService(store).apply_lookup_values(
        {"publication_year": ""},
        GoogleBooksProvider(
            _Client({"items": [{"volumeInfo": {"title": "Book", "publishedDate": "2008"}}]})
        ).lookup("Book", None),
        set(),
    )

    assert values["publication_year"] == 2008
