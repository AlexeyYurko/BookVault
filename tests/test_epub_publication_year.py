from types import SimpleNamespace

import pytest

from app.services.importers.epub import EpubImporter


class _EpubBook:
    def __init__(self, dates):
        self.dates = dates

    def get_metadata(self, namespace, name):
        values = {
            ("DC", "title"): [("Book", {})],
            ("DC", "date"): self.dates,
        }
        return values.get((namespace, name), [])


def _epub_with_dates(monkeypatch, dates):
    importer = EpubImporter(SimpleNamespace(filename="book.epub"), set(), SimpleNamespace())
    monkeypatch.setattr(importer, "_read_ebook", lambda: _EpubBook(dates))
    return importer


@pytest.mark.parametrize(
    ("dates", "expected"),
    [
        (
            [
                ("2024", {"opf:event": "modification"}),
                ("1999", {"{http://www.idpf.org/2007/opf}event": "publication"}),
            ],
            "1999",
        ),
        ([("2001", {})], "2001"),
        ([("2024", {"opf:event": "modification"})], None),
    ],
)
def test_epub_publication_date_selection(monkeypatch, dates, expected):
    importer = _epub_with_dates(monkeypatch, dates)

    metadata = importer.get_metadata()

    assert metadata.published_date == expected
