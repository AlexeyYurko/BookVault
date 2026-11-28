from types import SimpleNamespace
from xml.dom.minidom import parseString

import pytest
from PyPDF2.xmp import XmpInformation

import app.services.importers.pdf as pdf_module
from app.services.importers.pdf import PdfImporter


def _pdf_with_xmp(description: str) -> SimpleNamespace:
    document = parseString(  # noqa: S318 - static XML fixture, not untrusted input
        f"""
        <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                 xmlns:xmp="http://ns.adobe.com/xap/1.0/"
                 xmlns:dcterms="http://purl.org/dc/terms/"
                 xmlns:prism="http://prismstandard.org/namespaces/basic/2.1/">
            {description}
        </rdf:RDF>
        """
    )
    xmp = object.__new__(XmpInformation)
    xmp.rdf_root = document.documentElement
    return SimpleNamespace(xmp_metadata=xmp, metadata=None)


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ('<rdf:Description rdf:about="" prism:publicationDate="2018-04"/>', "2018-04"),
        (
            '<rdf:Description rdf:about=""><dcterms:issued>2019-06-01</dcterms:issued></rdf:Description>',
            "2019-06-01",
        ),
        (
            """<rdf:Description rdf:about="" prism:publicationDate="2018">
                <dcterms:issued>2019</dcterms:issued>
            </rdf:Description>""",
            "2018",
        ),
        (
            """<rdf:Description rdf:about="" prism:publicationDate="">
                <dcterms:issued>2019</dcterms:issued>
            </rdf:Description>""",
            "2019",
        ),
        (
            """<rdf:Description rdf:about="" prism:publicationDate="unknown">
                <dcterms:issued>2019</dcterms:issued>
            </rdf:Description>""",
            "2019",
        ),
    ],
)
def test_pdf_publication_date_comes_from_prism_or_dcterms(description, expected):
    assert PdfImporter._get_publication_date(_pdf_with_xmp(description)) == expected


def test_pdf_ignores_creation_date():
    pdf = _pdf_with_xmp('<rdf:Description rdf:about="" xmp:CreateDate="1999-01-01"/>')

    assert PdfImporter._get_publication_date(pdf) is None


def test_pdf_metadata_contains_xmp_publication_date(monkeypatch):
    pdf = _pdf_with_xmp('<rdf:Description rdf:about="" prism:publicationDate="2018-04"/>')
    monkeypatch.setattr(pdf_module, "PdfReader", lambda _: pdf)
    importer = PdfImporter(SimpleNamespace(filename="book.pdf", path="book.pdf"), set(), SimpleNamespace())
    monkeypatch.setattr(importer, "_scan_isbns", list)

    metadata = importer.get_metadata()

    assert metadata.published_date == "2018-04"
