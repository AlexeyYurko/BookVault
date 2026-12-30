from html import unescape

from fastapi.testclient import TestClient

from app.main import app


def test_magazine_search_covers_issue_fields(store, make_catalog, make_book):
    catalog = make_catalog("Magazines", kind="magazine")
    issue = make_book(catalog, "January issue")
    issue.publication_name = "Retro Gamer"
    issue.issue_number = "123"
    issue.issue_year = 2024
    make_book(catalog, "Unrelated")
    store.session.commit()

    for query in ("retro gamer", "123", "2024"):
        result = store.book_repo.find_books(query=query)
        assert [book.id for book in result.books] == [issue.id]


def test_publication_sort_orders_years_and_issues(store, make_catalog, make_book):
    catalog = make_catalog("Magazines", kind="magazine")
    for title, publication, year, number in (
        ("Retro 2023", "Retro Gamer", 2023, "1"),
        ("Retro 2024 #2", "Retro Gamer", 2024, "2"),
        ("Edge 2025", "Edge", 2025, "1"),
        ("Retro 2024 #1", "Retro Gamer", 2024, "1"),
    ):
        book = make_book(catalog, title)
        book.publication_name = publication
        book.issue_year = year
        book.issue_number = number
    store.session.commit()

    result = store.book_repo.find_books(sort_by="publication_name")

    assert [book.title for book in result.books] == [
        "Edge 2025",
        "Retro 2024 #1",
        "Retro 2024 #2",
        "Retro 2023",
    ]


def test_issue_sort_uses_all_ordering_columns(store, make_catalog, make_book):
    catalog = make_catalog("Magazines", kind="magazine")
    for title, year, month in (("Older", 2023, 12), ("Newer", 2024, 1)):
        book = make_book(catalog, title)
        book.issue_year = year
        book.issue_month = month
    store.session.commit()

    result = store.book_repo.find_books(sort_by="issue_year", order="desc")

    assert [book.title for book in result.books] == ["Newer", "Older"]


def test_magazine_year_groups_are_counted_and_ordered(store, make_catalog, make_book):
    catalog = make_catalog("Magazines", kind="magazine")
    other_catalog = make_catalog("Other magazines", kind="magazine")
    for target_catalog, title, publication, year in (
        (catalog, "Retro 2023", "Retro Gamer", 2023),
        (catalog, "Retro 2024 #1", "Retro Gamer", 2024),
        (catalog, "Edge 2025", "Edge", 2025),
        (catalog, "Retro 2024 #2", "Retro Gamer", 2024),
        (catalog, "Retro unknown", "Retro Gamer", None),
        (other_catalog, "Other Retro 2024", "Retro Gamer", 2024),
    ):
        book = make_book(target_catalog, title)
        book.publication_name = publication
        book.issue_year = year
    store.session.commit()

    groups = store.book_repo.magazine_year_groups(filters={"catalog_id": catalog.id})

    assert [(group.publication_name, group.issue_year, group.issue_count) for group in groups] == [
        ("Edge", 2025, 1),
        ("Retro Gamer", 2024, 2),
        ("Retro Gamer", 2023, 1),
        ("Retro Gamer", None, 1),
    ]


def test_magazine_catalog_defaults_to_year_summary(make_catalog, make_book, store):
    catalog = make_catalog("Magazines", kind="magazine")
    for title, year in (("Retro Gamer #123", 2024), ("Retro Gamer #100", 2023)):
        book = make_book(catalog, title)
        book.publication_name = "Retro Gamer"
        book.issue_year = year
    store.session.commit()

    with TestClient(app) as client:
        response = client.get("/", params={"catalog_id": catalog.id})

    assert response.status_code == 200
    assert 'id="magazine-years"' in response.text
    assert "2024" in response.text
    assert "2023" in response.text
    assert "1 issue" in response.text
    assert "publication_name=Retro" in response.text
    assert "issue_year=2024" in response.text
    assert 'id="books-grid"' not in response.text


def test_year_filter_opens_matching_issues(make_catalog, make_book, store):
    catalog = make_catalog("Magazines", kind="magazine")
    for title, year in (("Retro Gamer #123", 2024), ("Retro Gamer #100", 2023)):
        book = make_book(catalog, title)
        book.publication_name = "Retro Gamer"
        book.issue_year = year
    store.session.commit()

    with TestClient(app) as client:
        response = client.get(
            "/",
            params={"catalog_id": catalog.id, "publication_name": "Retro Gamer", "issue_year": 2024},
        )

    assert response.status_code == 200
    assert 'id="magazine-years"' not in response.text
    assert 'id="books-grid"' in response.text
    assert "Retro Gamer #123" in response.text
    assert "Retro Gamer #100" not in response.text


def test_search_bypasses_year_summary(make_catalog, make_book, store):
    catalog = make_catalog("Magazines", kind="magazine")
    book = make_book(catalog, "Retro Gamer #123")
    book.publication_name = "Retro Gamer"
    book.issue_number = "123"
    book.issue_year = 2024
    store.session.commit()

    with TestClient(app) as client:
        response = client.get("/", params={"catalog_id": catalog.id, "query": "123"})

    assert response.status_code == 200
    assert 'id="magazine-years"' not in response.text
    assert 'id="books-grid"' in response.text
    assert "Retro Gamer #123" in response.text


def test_other_sorts_keep_magazine_catalog_flat(make_catalog, make_book, store):
    catalog = make_catalog("Magazines", kind="magazine")
    book = make_book(catalog, "Retro Gamer #123")
    book.publication_name = "Retro Gamer"
    book.issue_number = "123"
    book.issue_year = 2024
    store.session.commit()

    with TestClient(app) as client:
        response = client.get("/", params={"catalog_id": catalog.id, "sort_by": "title"})

    assert response.status_code == 200
    assert 'id="magazine-years"' not in response.text
    assert 'id="books-grid"' in response.text


def test_unknown_year_can_be_opened(make_catalog, make_book, store):
    catalog = make_catalog("Magazines", kind="magazine")
    for title, year in (("Retro unknown", None), ("Retro 2024", 2024)):
        book = make_book(catalog, title)
        book.publication_name = "Retro Gamer"
        book.issue_year = year
    store.session.commit()

    with TestClient(app) as client:
        summary = client.get("/", params={"catalog_id": catalog.id})
        response = client.get(
            "/",
            params={"catalog_id": catalog.id, "publication_name": "Retro Gamer", "issue_year": ""},
        )

    assert "issue_year=&" in unescape(summary.text)
    assert response.status_code == 200
    assert "Retro unknown" in response.text
    assert "Retro 2024" not in response.text


def test_unknown_publication_can_be_opened(make_catalog, make_book, store):
    catalog = make_catalog("Magazines", kind="magazine")
    unknown = make_book(catalog, "Unknown publication 2024")
    unknown.issue_year = 2024
    known = make_book(catalog, "Known publication 2024")
    known.publication_name = "Retro Gamer"
    known.issue_year = 2024
    store.session.commit()

    with TestClient(app) as client:
        summary = client.get("/", params={"catalog_id": catalog.id})
        response = client.get("/", params={"catalog_id": catalog.id, "publication_name": "", "issue_year": 2024})

    assert "publication_name=&" in unescape(summary.text)
    assert response.status_code == 200
    assert "Unknown publication 2024" in response.text
    assert "Known publication 2024" not in response.text
