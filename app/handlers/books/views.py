from pathlib import Path
from urllib.parse import parse_qs

from fastapi import (
    APIRouter,
    Form,
    HTTPException,
    Query,
    Request,
)
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette import status

from app.handlers.dependencies import (
    BookDependency,
    BookServiceDependency,
    ReadableBookDependency,
    TargetBookDependency,
)
from app.models import Book
from app.services.book_service import EditBookDTO
from app.services.catalog_paths import PathOutsideCatalogError, resolve_book_file
from app.services.metadata_resync import FIELD_LABELS
from app.template_utils import TagSource, render_catalog, templates

BOOK_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".epub": "application/epub+zip",
    ".djvu": "image/vnd.djvu",
}

READER_FORMATS = {
    ".pdf": "pdf",
    ".epub": "epub",
}


class ReadingProgressPayload(BaseModel):
    position: str | None = Field(default=None, max_length=4000)
    percent: float | None = Field(default=None, ge=0, le=100)


RESYNC_NOTICES = {
    "ok": ("Metadata re-synced from file.", True),
    "no_file": ("No file path stored for this book.", False),
    "missing_file": ("File not found on disk.", False),
    "unsafe_path": ("Stored file path is outside the book's catalog.", False),
    "unsupported": ("Unsupported file format for resync.", False),
    "failed": ("Failed to re-read metadata from the file.", False),
    "unprotected": ("Field protection cleared.", True),
}

EDITION_NOTICES = {
    "linked": ("Book linked to another edition.", True),
    "unlinked": ("Book unlinked from its edition group.", True),
    "error": ("Could not link the selected book.", False),
}

router = APIRouter()


def _snapshot_edit_values(book_service: BookServiceDependency, book: Book, snapshot: str) -> dict:
    """Recover the visible edit form before applying online metadata."""
    values = book_service.edit_values(book)
    if not snapshot:
        return values

    try:
        parsed = parse_qs(snapshot, keep_blank_values=True, max_num_fields=32)
    except ValueError:
        return values

    field_map = {
        "title": "title",
        "author_names": "authors",
        "publisher_name": "publisher",
        "series_name": "series",
        "language_code": "language_code",
        "edition": "edition",
        "isbn": "isbn",
        "original_isbn": "original_isbn",
        "format": "format",
        "amazon_url": "amazon_url",
        "goodreads_url": "goodreads_url",
        "tags_str": "tags",
        "description": "description",
        "publication_year": "publication_year",
        "publication_name": "publication_name",
        "issue_number": "issue_number",
        "issue_year": "issue_year",
        "issue_month": "issue_month",
        "issue_label": "issue_label",
    }
    for form_name, value_name in field_map.items():
        if form_name in parsed:
            values[value_name] = parsed[form_name][0]
    return values


@router.get("/search", summary="Search books", status_code=status.HTTP_200_OK)
def search_books(
    request: Request,
    book_service: BookServiceDependency,
    query: str = Query(default=""),
    tags: str = Query(default=""),
):
    tag_names = [tag.strip().lower() for tag in tags.split(",") if tag.strip()]
    extra_query = {key: value for key, value in {"query": query, "tags": tags}.items() if value}
    return render_catalog(
        request,
        book_service,
        route_name="search_books",
        query=query,
        tags=tag_names,
        tag_source=TagSource.RELATED if tag_names else TagSource.PAGE,
        extra_query=extra_query,
    )


@router.get("/filter")
def filter_books(
    request: Request,
    book_service: BookServiceDependency,
    query: str = Query(default=""),
    tags: str = Query(default=""),
):
    tag_names = [tag.strip().lower() for tag in tags.split(",") if tag.strip()]
    extra_query = {key: value for key, value in {"query": query, "tags": tags}.items() if value}
    return render_catalog(
        request,
        book_service,
        route_name="filter_books",
        query=query,
        tags=tag_names,
        tag_source=TagSource.RELATED if tag_names else TagSource.PAGE,
        extra_query=extra_query,
    )


@router.get("/{book_id}")
def show_book(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
):
    return templates.TemplateResponse(request, 
        "book_view.html",
        {
            "request": request,
            "book": book,
            "editing": False,
            "edition_siblings": book_service.edition_siblings(book),
        },
    )


@router.get("/{book_id}/read")
def read_book(
    request: Request,
    book: ReadableBookDependency,
):
    reader_format = READER_FORMATS.get(Path(book.file_path).suffix.lower())
    if reader_format is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This format cannot be read in the browser",
        )

    return templates.TemplateResponse(request, 
        "reader.html",
        {
            "request": request,
            "book": book,
            "reader_format": reader_format,
        },
    )


@router.put("/{book_id}/progress")
def save_reading_progress(
    book_id: int,
    payload: ReadingProgressPayload,
    book_service: BookServiceDependency,
):
    book = book_service.save_reading_progress(book_id, payload.position, payload.percent)
    if book is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Book with id={book_id} not found",
        )
    return {"status": "ok"}


@router.get("/{book_id}/edit")
def edit_book(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
):
    resync_code = request.query_params.get("resync")
    edition_code = request.query_params.get("edition")
    notice = None
    if resync_code in RESYNC_NOTICES:
        message, is_ok = RESYNC_NOTICES[resync_code]
        notice = {"message": message, "is_ok": is_ok}
    elif edition_code in EDITION_NOTICES:
        message, is_ok = EDITION_NOTICES[edition_code]
        notice = {"message": message, "is_ok": is_ok}

    return templates.TemplateResponse(request, 
        "book_view.html",
        {
            "request": request,
            "book": book,
            "editing": True,
            "values": book_service.edit_values(book),
            "notice": notice,
            "edition_siblings": book_service.edition_siblings(book),
            "protected_fields": [FIELD_LABELS[f] for f in (book.manually_updated_fields or []) if f in FIELD_LABELS],
            **book_service.edit_form_context(),
        },
    )


@router.post("/{book_id}/resync")
def resync_metadata(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
):
    outcome = book_service.resync_metadata(book)
    url = request.url_for("edit_book", book_id=book.id).include_query_params(resync=outcome or "ok")
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{book_id}/unprotect")
def unprotect_fields(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
):
    book_service.unprotect_fields(book)

    url = request.url_for("edit_book", book_id=book.id).include_query_params(resync="unprotected")
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{book_id}/lookup")
def lookup_metadata(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
    query: str = Form(default=""),
    lookup_snapshot: str = Form(default=""),
):
    base_values = _snapshot_edit_values(book_service, book, lookup_snapshot)
    result = book_service.lookup_values(book, query, base_values=base_values)

    return templates.TemplateResponse(request, 
        "book_view.html",
        {
            "request": request,
            "book": book,
            "editing": True,
            "values": result.values,
            "notice": result.notice,
            "error": result.error,
            "form_dirty": True,
            "edition_siblings": book_service.edition_siblings(book),
            "protected_fields": [FIELD_LABELS[f] for f in (book.manually_updated_fields or []) if f in FIELD_LABELS],
            **book_service.edit_form_context(),
        },
    )


@router.post("/{book_id}/edit")
def update_book(  # noqa: PLR0913
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
    title: str = Form(...),
    author_names: str = Form(default=""),
    publisher_name: str = Form(default=""),
    series_name: str = Form(default=""),
    language_code: str = Form(default=""),
    edition: str = Form(default=""),
    isbn: str = Form(default=""),
    original_isbn: str = Form(default=""),
    format: str = Form(default=""),
    amazon_url: str = Form(default=""),
    goodreads_url: str = Form(default=""),
    tags_str: str = Form(default=""),
    description: str = Form(default=""),
    publication_year: str = Form(default=""),
    publication_name: str = Form(default=""),
    issue_number: str = Form(default=""),
    issue_year: str = Form(default=""),
    issue_month: str = Form(default=""),
    issue_label: str = Form(default=""),
):
    dto = EditBookDTO(
        title=title.strip(),
        author_names=author_names,
        publisher_name=publisher_name,
        series_name=series_name,
        language_code=language_code.strip(),
        edition=edition,
        isbn=isbn,
        original_isbn=original_isbn,
        format=format,
        amazon_url=amazon_url,
        goodreads_url=goodreads_url,
        tags_str=tags_str,
        description=description,
        publication_year=publication_year,
        publication_name=publication_name,
        issue_number=issue_number,
        issue_year=issue_year,
        issue_month=issue_month,
        issue_label=issue_label,
    )
    validation = book_service.validate_edit(dto)

    if validation.errors:
        return templates.TemplateResponse(request, 
            "book_view.html",
            {
                "request": request,
                "book": book,
                "editing": True,
                "values": book_service.edit_values(book, dto),
                "error": " ".join(validation.errors),
                "form_dirty": True,
                "edition_siblings": book_service.edition_siblings(book),
                "protected_fields": [FIELD_LABELS[f] for f in (book.manually_updated_fields or []) if f in FIELD_LABELS],
                **book_service.edit_form_context(),
            },
        )

    book_service.apply_edit(book, dto, validation)

    target = request.url_for("show_book", book_id=book.id)
    return RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{book_id}/editions/search")
def search_link_candidates(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
    query: str = Query(default=""),
):
    candidates = book_service.find_link_candidates(book, query)
    return templates.TemplateResponse(request, 
        "edition_link_results.html",
        {"request": request, "book": book, "candidates": candidates},
    )


@router.post("/{book_id}/editions/link")
def link_edition(
    request: Request,
    book: BookDependency,
    target: TargetBookDependency,
    book_service: BookServiceDependency,
):
    try:
        book_service.link_edition(book, target)
        outcome = "linked"
    except ValueError:
        outcome = "error"

    url = request.url_for("edit_book", book_id=book.id).include_query_params(edition=outcome)
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{book_id}/editions/unlink")
def unlink_edition(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
):
    book_service.unlink_edition(book)

    url = request.url_for("edit_book", book_id=book.id).include_query_params(edition="unlinked")
    return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)


def _file_response(book: Book, download: bool) -> FileResponse:
    try:
        file_path = resolve_book_file(book)
    except PathOutsideCatalogError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied") from None
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found") from None
    if not file_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found on disk")

    media_type = BOOK_MEDIA_TYPES.get(file_path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        str(file_path),
        media_type=media_type,
        filename=file_path.name,
        content_disposition_type="attachment" if download else "inline",
    )


@router.get("/{book_id}/download")
def download_book(book: ReadableBookDependency):
    return _file_response(book, download=True)


@router.get("/{book_id}/file")
def serve_book_file(book: ReadableBookDependency, download: bool = False):
    return _file_response(book, download=download)


@router.get("/by_tag/{tag_name}")
def show_books_by_tag(
    request: Request,
    tag_name: str,
    book_service: BookServiceDependency,
):
    return render_catalog(
        request,
        book_service,
        route_name="show_books_by_tag",
        tags=[tag_name],
        route_kwargs={"tag_name": tag_name},
    )


@router.post("/{book_id}/tags")
def add_tag(
    request: Request,
    book: BookDependency,
    book_service: BookServiceDependency,
    tag_name: str = Form(...),
):
    with book_service.transaction():
        book_service.add_tag(book, tag_name)

    return templates.TemplateResponse(request, "tags.html", {"request": request, "book": book})


@router.delete("/{book_id}/tags/{tag_id}")
def remove_tag(
    request: Request,
    book: BookDependency,
    tag_id: int,
    book_service: BookServiceDependency,
):
    with book_service.transaction():
        if not book_service.remove_tag(book, tag_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tag not found")

    return templates.TemplateResponse(request, "tags.html", {"request": request, "book": book})


@router.post("/batch_action")
def batch_action(
    request: Request,
    book_service: BookServiceDependency,
    action: str = Form(...),
    book_ids: list[int] = Form(...),
    tags: str = Form(default=""),
):
    if action == "delete":
        with book_service.transaction():
            book_service.delete_books(book_ids)
    elif action == "update_tags":
        tag_names = [tag.strip().lower() for tag in tags.split(",") if tag.strip()]
        book_service.merge_tags(book_ids, tag_names)

    return RedirectResponse(request.url_for("homepage"), status_code=status.HTTP_303_SEE_OTHER)
