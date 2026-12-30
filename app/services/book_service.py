from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.models import Book, BookSeries
from app.models.language import Language
from app.repositories.book_repository import DEFAULT_SORT_BY, DEFAULT_SORT_ORDER, MagazineYearGroup, Page
from app.services.importers.isbn import canonical_isbn
from app.services.metadata_lookup import BookMetadata, MetadataLookup
from app.services.metadata_resync import (
    mark_fields_updated,
    reset_field_protection,
    resync_book_metadata,
)
from app.services.publication_year import MAX_PUBLICATION_YEAR, MIN_PUBLICATION_YEAR

if TYPE_CHECKING:
    from app.models import Author, Catalog, Publisher, Tag
    from app.repositories.data_store import DataStore

MIN_ISSUE_YEAR = 1600
MAX_ISSUE_YEAR = 2100
MAX_ISSUE_MONTH = 12

@dataclass
class EditBookDTO:
    title: str
    author_names: str
    publisher_name: str
    series_name: str
    language_code: str
    edition: str
    isbn: str
    original_isbn: str
    format: str
    amazon_url: str
    goodreads_url: str
    tags_str: str
    description: str
    publication_year: str = ""
    publication_name: str = ""
    issue_number: str = ""
    issue_year: str = ""
    issue_month: str = ""
    issue_label: str = ""


@dataclass
class EditValidation:
    errors: list[str] = field(default_factory=list)
    isbn: str | None = None
    original_isbn: str | None = None
    language: Language | None = None
    publication_year: int | None = None
    issue_year: int | None = None
    issue_month: int | None = None


@dataclass
class LookupResult:
    values: dict
    error: str | None = None
    notice: dict | None = None


class BookService:
    def __init__(self, store: DataStore, metadata_lookup: MetadataLookup | None = None):
        self.store = store
        self.metadata_lookup = metadata_lookup or MetadataLookup()

    def transaction(self):
        return self.store.transaction()

    def get_book_by_id(self, book_id: int) -> Book | None:
        return self.store.book_repo.get_book_by_id(book_id)

    def reading_shelf(self, limit: int | None = 10) -> tuple[list[Book], int]:
        return self.store.book_repo.reading_shelf(limit=limit)

    def save_reading_progress(self, book_id: int, position: str | None, percent: float | None) -> Book | None:
        book = self.store.book_repo.get_book_by_id(book_id)
        if book is None:
            return None

        book.reading_position = position or None
        book.reading_percent = percent
        book.reading_updated_at = datetime.now(UTC)
        self.store.session.commit()
        return book

    def delete_books(self, book_ids: list[int]) -> None:
        self.store.book_repo.delete_books(book_ids)

    def find_books(  # noqa: PLR0913
        self,
        *,
        query: str | None = None,
        tags: list[str] | None = None,
        filters: dict | None = None,
        page: int = 1,
        per_page: int = 20,
        sort_by: str = DEFAULT_SORT_BY,
        order: str = DEFAULT_SORT_ORDER,
    ) -> Page:
        return self.store.book_repo.find_books(
            query=query,
            tags=tags,
            filters=filters,
            page=page,
            per_page=per_page,
            sort_by=sort_by,
            order=order,
        )

    def magazine_year_groups(
        self,
        *,
        query: str | None = None,
        tags: list[str] | None = None,
        filters: dict | None = None,
    ) -> list[MagazineYearGroup]:
        return self.store.book_repo.magazine_year_groups(query=query, tags=tags, filters=filters)

    def get_related_tags(self, tag_names: list[str], catalog_id: int | None = None) -> list[Tag]:
        return self.store.book_repo.get_related_tags(tag_names, catalog_id)

    def get_tags_linked_to_books(self, catalog_id: int | None = None) -> list[Tag]:
        return self.store.book_repo.get_tags_linked_to_books(catalog_id)

    def catalogs(self) -> list[Catalog]:
        return list(self.store.catalog_repo.list_all("name"))

    def edition_siblings(self, book: Book) -> list[Book]:
        if book.edition_group_id is None:
            return []
        return self.store.edition_group_repo.books(book.edition_group_id, exclude_book_id=book.id)

    def edition_siblings_map(self, books: list[Book]) -> dict[int, list[Book]]:
        """Map book id -> its edition group siblings, for a page of books."""
        group_ids = {book.edition_group_id for book in books if book.edition_group_id}
        if not group_ids:
            return {}
        grouped = self.store.session.scalars(
            select(Book).where(Book.edition_group_id.in_(group_ids)).order_by(Book.id)
        ).all()
        by_group: dict[int, list[Book]] = {}
        for candidate in grouped:
            by_group.setdefault(candidate.edition_group_id, []).append(candidate)

        result: dict[int, list[Book]] = {}
        for book in books:
            peers = [peer for peer in by_group.get(book.edition_group_id, []) if peer.id != book.id]
            if peers:
                result[book.id] = peers
        return result

    def find_link_candidates(self, book: Book, query: str, limit: int = 10) -> list[Book]:
        result = self.store.book_repo.find_books(
            query=query,
            filters={"catalog_id": book.catalog_id},
            page=1,
            per_page=limit,
            sort_by="title",
            order="asc",
        )
        excluded = {book.id, *(sibling.id for sibling in self.edition_siblings(book))}
        return [candidate for candidate in result.books if candidate.id not in excluded]

    def link_edition(self, book: Book, target: Book) -> None:
        if book.id == target.id:
            raise ValueError("Cannot link a book to itself")
        if book.catalog_id != target.catalog_id:
            raise ValueError("Books from different catalogs cannot be linked")
        with self.store.transaction():
            group_id = target.edition_group_id or book.edition_group_id
            stale_groups = {book.edition_group_id, target.edition_group_id}
            if group_id is None:
                group = self.store.edition_group_repo.create(name=min(book.title, target.title, key=len))
                self.store.session.flush()
                group_id = group.id
            book.edition_group_id = group_id
            target.edition_group_id = group_id
            self.store.session.flush()
            for stale_group in stale_groups - {group_id, None}:
                self.store.edition_group_repo.prune(stale_group)

    def unlink_edition(self, book: Book) -> None:
        with self.store.transaction():
            group_id = book.edition_group_id
            book.edition_group_id = None
            self.store.session.flush()
            self.store.edition_group_repo.prune(group_id)

    def filter_context(self, catalog_id: int | None = None, catalogs: list[Catalog] | None = None) -> dict:
        if catalogs is None:
            catalogs = self.catalogs()
        active_catalog = next((catalog for catalog in catalogs if catalog.id == catalog_id), None)
        publications = []
        if catalog_id is not None or any(catalog.kind == "magazine" for catalog in catalogs):
            publications = self.store.book_repo.get_publications_linked_to_books(catalog_id)
        if active_catalog is not None:
            show_issue_columns = active_catalog.kind == "magazine"
        else:
            show_issue_columns = any(catalog.kind == "magazine" for catalog in catalogs)
        return {
            "authors": self.store.book_repo.get_authors_linked_to_books(catalog_id),
            "languages": self.store.book_repo.get_languages_linked_to_books(catalog_id),
            "publishers": self.store.book_repo.get_publishers_linked_to_books(catalog_id),
            "series_list": self.store.book_repo.get_series_linked_to_books(catalog_id),
            "formats": self.store.book_repo.get_formats_linked_to_books(catalog_id),
            "publications": publications,
            "catalogs": catalogs,
            "active_catalog": active_catalog,
            "show_issue_columns": show_issue_columns,
        }

    def edit_form_context(self) -> dict:
        return {
            "languages": self.store.book_repo.get_all_languages(),
            "authors": self.store.author_repo.list_all("name"),
            "publishers": self.store.publisher_repo.list_all("name"),
            "series_list": self.store.book_repo.get_all_series(),
            "formats": self.store.book_repo.get_formats_linked_to_books(),
        }

    def resync_metadata(self, book: Book) -> str | None:
        return resync_book_metadata(self.store, book)

    def unprotect_fields(self, book: Book) -> None:
        with self.transaction():
            reset_field_protection(book)

    def normalized_isbn(self, raw: str) -> str | None:
        return canonical_isbn(raw)

    def edit_values(self, book: Book, dto: EditBookDTO | None = None) -> dict:
        if dto is not None:
            return {
                "title": dto.title,
                "authors": dto.author_names,
                "publisher": dto.publisher_name,
                "series": dto.series_name,
                "language_code": dto.language_code,
                "edition": dto.edition,
                "isbn": dto.isbn,
                "original_isbn": dto.original_isbn,
                "format": dto.format,
                "amazon_url": dto.amazon_url,
                "goodreads_url": dto.goodreads_url,
                "tags": dto.tags_str,
                "description": dto.description,
                "publication_year": dto.publication_year,
                "publication_name": getattr(dto, "publication_name", ""),
                "issue_number": getattr(dto, "issue_number", ""),
                "issue_year": getattr(dto, "issue_year", ""),
                "issue_month": getattr(dto, "issue_month", ""),
                "issue_label": getattr(dto, "issue_label", ""),
            }
        return {
            "title": book.title,
            "authors": ", ".join(author.name for author in book.authors),
            "publisher": book.publisher.name if book.publisher else "",
            "series": book.series.name if book.series else "",
            "language_code": book.language_code,
            "edition": book.edition or "",
            "isbn": book.isbn or "",
            "original_isbn": book.original_isbn or "",
            "format": book.format or "",
            "amazon_url": book.amazon_url or "",
            "goodreads_url": book.goodreads_url or "",
            "tags": ", ".join(tag.name for tag in book.tags),
            "description": book.description or "",
            "publication_year": book.publication_year or "",
            "publication_name": book.publication_name or "",
            "issue_number": book.issue_number or "",
            "issue_year": book.issue_year or "",
            "issue_month": book.issue_month or "",
            "issue_label": book.issue_label or "",
        }

    def lookup_values(self, book: Book, query: str, base_values: dict | None = None) -> LookupResult:
        query = query.strip() or book.isbn or book.title or ""
        metadata = self.metadata_lookup.lookup(query)

        values = dict(base_values) if base_values is not None else self.edit_values(book)
        if metadata is None:
            return LookupResult(values=values, error="No metadata found for the given query.")

        valid_language_codes = {lang.code for lang in self.store.book_repo.get_all_languages()}
        self.apply_lookup_values(values, metadata, valid_language_codes)
        if metadata.fuzzy:
            notice = {
                "message": f"Best match from {metadata.source} text search — not a direct ISBN record. Please verify it is the right book before saving.",
                "is_ok": True,
            }
        else:
            notice = {"message": f"Fetched from {metadata.source}. Review the fields and save.", "is_ok": True}
        return LookupResult(values=values, notice=notice)

    def apply_lookup_values(self, values: dict, metadata: BookMetadata, valid_language_codes: set[str]) -> dict:
        values["title"] = metadata.title
        values["authors"] = ", ".join(metadata.authors)
        if metadata.publisher:
            values["publisher"] = metadata.publisher
        if metadata.isbn:
            values["isbn"] = canonical_isbn(metadata.isbn) or metadata.isbn
        if metadata.description:
            values["description"] = metadata.description
        if metadata.publication_year:
            values["publication_year"] = metadata.publication_year
        if metadata.language_code in valid_language_codes:
            values["language_code"] = metadata.language_code
        return values

    def validate_edit(self, dto: EditBookDTO) -> EditValidation:
        language = self.store.session.get(Language, dto.language_code)
        errors = []
        if not dto.title or language is None:
            errors.append("Title and language are required.")
        normalized_book_isbn = self.normalized_isbn(dto.isbn)
        normalized_original_isbn = self.normalized_isbn(dto.original_isbn)
        if dto.isbn.strip() and normalized_book_isbn is None:
            errors.append("Invalid ISBN.")
        if dto.original_isbn.strip() and normalized_original_isbn is None:
            errors.append("Invalid original ISBN.")

        publication_year = None
        issue_year = None
        issue_month = None
        if dto.publication_year.strip():
            try:
                year = int(dto.publication_year.strip())
                if year < MIN_PUBLICATION_YEAR or year > MAX_PUBLICATION_YEAR:
                    raise ValueError
                publication_year = year
            except ValueError:
                errors.append("Invalid publication year.")

        if getattr(dto, "issue_year", "").strip():
            try:
                year = int(dto.issue_year.strip())
                if year < MIN_ISSUE_YEAR or year > MAX_ISSUE_YEAR:
                    raise ValueError
                issue_year = year
            except ValueError:
                errors.append("Invalid issue year.")
        if getattr(dto, "issue_month", "").strip():
            try:
                month = int(dto.issue_month.strip())
                if month < 1 or month > MAX_ISSUE_MONTH:
                    raise ValueError
                issue_month = month
            except ValueError:
                errors.append("Invalid issue month.")

        return EditValidation(
            errors=errors,
            isbn=normalized_book_isbn,
            original_isbn=normalized_original_isbn,
            language=language,
            publication_year=publication_year,
            issue_year=issue_year,
            issue_month=issue_month,
        )

    def edited_fields(self, book: Book, dto: EditBookDTO, validation: EditValidation) -> list[str]:
        changed = []
        comparisons = [
            ("title", dto.title, book.title),
            ("description", dto.description.strip() or None, book.description),
            ("isbn", validation.isbn or None, book.isbn),
            ("original_isbn", validation.original_isbn or None, book.original_isbn),
            ("edition", dto.edition.strip() or None, book.edition),
            ("language", dto.language_code, book.language_code),
            (
                "authors",
                {name.strip() for name in dto.author_names.split(",") if name.strip()},
                {author.name for author in book.authors},
            ),
            ("publisher", dto.publisher_name.strip() or None, book.publisher.name if book.publisher else None),
            (
                "tags",
                {name.strip().lower() for name in dto.tags_str.split(",") if name.strip()},
                {tag.name for tag in book.tags},
            ),
            ("format", dto.format.strip() or None, book.format),
            ("publication_year", validation.publication_year, book.publication_year),
            ("publication_name", getattr(dto, "publication_name", "").strip() or None, book.publication_name),
            ("issue_number", getattr(dto, "issue_number", "").strip() or None, book.issue_number),
            ("issue_year", validation.issue_year, book.issue_year),
            ("issue_month", validation.issue_month, book.issue_month),
            ("issue_label", getattr(dto, "issue_label", "").strip() or None, book.issue_label),
        ]
        for column, new_value, old_value in comparisons:
            if new_value != old_value:
                changed.append(column)
        return changed

    def apply_edit(self, book: Book, dto: EditBookDTO, validation: EditValidation) -> None:
        edited = self.edited_fields(book, dto, validation)
        with self.store.transaction():
            book.title = dto.title
            book.isbn = validation.isbn
            book.original_isbn = validation.original_isbn
            book.edition = dto.edition.strip() or None
            book.format = dto.format.strip() or None
            book.amazon_url = dto.amazon_url.strip() or None
            book.goodreads_url = dto.goodreads_url.strip() or None
            book.description = dto.description.strip() or None
            book.language = validation.language

            book.authors = self.resolve_authors(dto.author_names)
            book.publisher = self.resolve_publisher(dto.publisher_name)
            book.series = self.resolve_series(dto.series_name)
            book.tags = self.resolve_tags(dto.tags_str)
            book.publication_year = validation.publication_year
            book.publication_name = getattr(dto, "publication_name", "").strip() or None
            book.issue_number = getattr(dto, "issue_number", "").strip() or None
            book.issue_year = validation.issue_year
            book.issue_month = validation.issue_month
            book.issue_label = getattr(dto, "issue_label", "").strip() or None

            mark_fields_updated(book, edited)

    def add_tag(self, book: Book, tag_name: str) -> None:
        tag = self.store.tag_repo.get_or_create(name=tag_name)
        self.store.book_repo.add_tag(book, tag)
        mark_fields_updated(book, ["tags"])

    def remove_tag(self, book: Book, tag_id: int) -> bool:
        tag = self.store.tag_repo.get_by_params(id=tag_id)
        if not tag:
            return False
        self.store.book_repo.remove_tag(book, tag)
        mark_fields_updated(book, ["tags"])
        return True

    def merge_tags(self, book_ids: list[int], tag_names: list[str]) -> None:
        with self.store.transaction():
            for book_id in book_ids:
                book = self.store.book_repo.get_book_by_id(book_id)
                if book:
                    new_tag_objects = {self.store.tag_repo.get_or_create(name=tag_name) for tag_name in tag_names}
                    existing_tags = set(book.tags)
                    merged_tags = existing_tags.union(new_tag_objects)
                    book.tags = list(merged_tags)
                    mark_fields_updated(book, ["tags"])

    def resolve_authors(self, author_names: str) -> list[Author]:
        authors = []
        seen_authors = set()
        for author_name in author_names.split(","):
            cleaned = author_name.strip()
            if not cleaned or cleaned.lower() in seen_authors:
                continue
            seen_authors.add(cleaned.lower())
            authors.append(self.store.author_repo.get_or_create(name=cleaned))
        return authors

    def resolve_publisher(self, publisher_name: str) -> Publisher | None:
        if publisher_name.strip():
            return self.store.publisher_repo.get_or_create(name=publisher_name.strip())
        return None

    def resolve_series(self, series_name: str) -> BookSeries | None:
        if not series_name.strip():
            return None
        series = self.store.session.scalar(select(BookSeries).where(BookSeries.name == series_name.strip()))
        if series is None:
            series = BookSeries(name=series_name.strip())
            self.store.session.add(series)
        return series

    def resolve_tags(self, tags_str: str) -> list[Tag]:
        tags = []
        for tag_name in tags_str.split(","):
            cleaned = tag_name.strip().lower()
            if not cleaned:
                continue
            tag = self.store.tag_repo.get_or_create(name=cleaned)
            if tag not in tags:
                tags.append(tag)
        return tags
