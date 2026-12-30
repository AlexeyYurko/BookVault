from __future__ import annotations

import enum
from pathlib import Path
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.templating import Jinja2Templates

from app.config import settings
from app.repositories.book_repository import (
    DEFAULT_SORT_BY,
    DEFAULT_SORT_ORDER,
    SORTABLE_COLUMNS,
)

if TYPE_CHECKING:
    from app.services.book_service import BookService

templates = Jinja2Templates(directory="templates")

_css_path = Path(settings.static_path) / "css" / "styles.css"
templates.env.globals["css_version"] = int(_css_path.stat().st_mtime)

ALLOWED_PER_PAGE = (20, 50, 100)
DEFAULT_PER_PAGE = 20

ALLOWED_SORT_ORDERS = ("asc", "desc")


class TagSource(enum.StrEnum):
    ALL = "all"
    PAGE = "page"
    RELATED = "related"


class Pagination:
    def __init__(  # noqa: PLR0913
        self,
        *,
        request: Request,
        route_name: str,
        page: int,
        per_page: int,
        total: int,
        sort_by: str,
        sort_order: str,
        route_kwargs: dict | None = None,
        extra_query: dict | None = None,
    ):
        self.request = request
        self.route_name = route_name
        self.route_kwargs = route_kwargs or {}
        self.page = page
        self.per_page = per_page
        self.total = total
        self.sort_by = sort_by
        self.sort_order = sort_order
        self._extra_query = extra_query or {}

    @property
    def total_pages(self) -> int:
        if self.total == 0:
            return 1
        return (self.total + self.per_page - 1) // self.per_page

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.total_pages

    def _build_url(self, **overrides) -> str:
        params = {
            **self._extra_query,
            "page": self.page,
            "per_page": self.per_page,
            "sort_by": self.sort_by,
            "order": self.sort_order,
            **overrides,
        }
        url = self.request.url_for(self.route_name, **self.route_kwargs)
        return str(url.include_query_params(**params))

    def url_for(self, page: int, per_page: int | None = None) -> str:
        return self._build_url(page=page, per_page=per_page if per_page is not None else self.per_page)

    def sort_url(self, column: str) -> str:
        # clicking the active column toggles direction; a new column starts asc.
        # Resetting to page 1 keeps results stable across sort changes.
        new_order = ("asc" if self.sort_order == "desc" else "desc") if column == self.sort_by else "asc"
        return self._build_url(sort_by=column, order=new_order, page=1)

    def is_sorted(self, column: str) -> bool:
        return column == self.sort_by


def normalize_pagination(
    page: int | None,
    per_page: int | None,
) -> tuple[int, int]:
    p = max(1, page or 1)
    size = per_page if per_page in ALLOWED_PER_PAGE else DEFAULT_PER_PAGE
    return p, size


def _parse_int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def normalize_sort(
    sort_by: str | None,
    order: str | None,
) -> tuple[str, str]:
    by = sort_by if sort_by in SORTABLE_COLUMNS else DEFAULT_SORT_BY
    direction = order if order in ALLOWED_SORT_ORDERS else DEFAULT_SORT_ORDER
    return by, direction


FILTER_PARAMS = ("catalog_id", "author", "language", "publisher", "series", "format", "publication_name", "issue_year")


def extract_filters(params: dict) -> dict:
    filters = {}
    for key in FILTER_PARAMS:
        value = params.get(key)
        if value is None:
            continue
        if not value:
            if key in {"publication_name", "issue_year"}:
                filters[key] = ""
            continue
        if key in {"catalog_id", "issue_year"}:
            parsed_value = _parse_int(value)
            if parsed_value is not None:
                filters[key] = parsed_value
        else:
            filters[key] = value
    return filters


def collect_book_tags(books) -> list:
    tags = []
    for book in books:
        tags.extend(iter(book.tags))
    return sorted(set(tags), key=lambda tag: tag.name)


def render_book_list(  # noqa: PLR0913
    request: Request,
    *,
    context: dict,
    route_name: str,
    page: int,
    per_page: int,
    total: int,
    sort_by: str,
    sort_order: str,
    route_kwargs: dict | None = None,
    extra_query: dict | None = None,
):
    pagination = Pagination(
        request=request,
        route_name=route_name,
        page=page,
        per_page=per_page,
        total=total,
        sort_by=sort_by,
        sort_order=sort_order,
        route_kwargs=route_kwargs,
        extra_query=extra_query,
    )
    template = "books_list.html" if request.headers.get("hx-request") == "true" else "index.html"
    return templates.TemplateResponse(
        request,
        template,
        {
            "request": request,
            "pagination": pagination,
            "per_page": per_page,
            "default_per_page": DEFAULT_PER_PAGE,
            **context,
        },
    )


def render_catalog(  # noqa: PLR0913
    request: Request,
    book_service: BookService,
    *,
    route_name: str,
    query: str | None = None,
    tags: list[str] | None = None,
    tag_source: TagSource = TagSource.PAGE,
    route_kwargs: dict | None = None,
    extra_query: dict | None = None,
    reading_shelf: bool = False,
):
    """Render a paginated book list from the request's paging, sort and filter params.

    Callers supply only the selection criteria (query/tags) and the route
    identity; parsing, querying, context assembly and rendering live here.
    """
    page, per_page = normalize_pagination(
        _parse_int(request.query_params.get("page")),
        _parse_int(request.query_params.get("per_page")),
    )
    sort_by, sort_order = normalize_sort(
        request.query_params.get("sort_by"),
        request.query_params.get("order"),
    )
    filters = extract_filters(request.query_params)
    catalogs = book_service.catalogs()
    if filters.get("catalog_id") is not None and filters["catalog_id"] not in {catalog.id for catalog in catalogs}:
        filters.pop("catalog_id")
    catalog_id = filters.get("catalog_id")
    active_catalog = next((catalog for catalog in catalogs if catalog.id == catalog_id), None)
    is_magazine_catalog = active_catalog is not None and active_catalog.kind == "magazine"
    if is_magazine_catalog and request.query_params.get("sort_by") is None:
        sort_by = "publication_name"

    show_magazine_years = (
        is_magazine_catalog and sort_by == "publication_name" and not query and filters.get("issue_year") is None
    )
    if show_magazine_years:
        magazine_year_groups = book_service.magazine_year_groups(query=query, tags=tags, filters=filters)
        books = []
        total = sum(group.issue_count for group in magazine_year_groups)
        result_page = 1
    else:
        magazine_year_groups = []
        result = book_service.find_books(
            query=query,
            tags=tags,
            filters=filters,
            page=page,
            per_page=per_page,
            sort_by=sort_by,
            order=sort_order,
        )
        books = result.books
        total = result.total
        result_page = result.page

    if tag_source is TagSource.ALL:
        sidebar_tags = book_service.get_tags_linked_to_books(catalog_id)
    elif tag_source is TagSource.RELATED:
        sidebar_tags = book_service.get_related_tags(tags or [], catalog_id)
    else:
        sidebar_tags = book_service.get_tags_linked_to_books(catalog_id) if show_magazine_years else collect_book_tags(books)

    context = {
        "books": books,
        "tags": sidebar_tags,
        "edition_siblings": book_service.edition_siblings_map(books),
        "active_filters": filters,
        "show_magazine_years": show_magazine_years,
        "magazine_year_groups": magazine_year_groups,
        **book_service.filter_context(catalog_id, catalogs=catalogs),
    }
    if reading_shelf:
        reading_books, reading_total = book_service.reading_shelf()
        context.update(reading_books=reading_books, reading_total=reading_total)

    return render_book_list(
        request,
        context=context,
        route_name=route_name,
        page=result_page,
        per_page=per_page,
        total=total,
        sort_by=sort_by,
        sort_order=sort_order,
        route_kwargs=route_kwargs,
        extra_query={**(extra_query or {}), **filters},
    )
