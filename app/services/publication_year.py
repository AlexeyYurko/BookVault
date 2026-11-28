import re
from datetime import date

MIN_PUBLICATION_YEAR = 1000
MAX_PUBLICATION_YEAR = 2100


def parse_publication_year(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, date):
        year = value.year
    elif isinstance(value, int):
        year = value
    else:
        match = re.search(r"(?<!\d)(\d{4})(?!\d)", str(value))
        if match is None:
            return None
        year = int(match.group(1))
    return year if MIN_PUBLICATION_YEAR <= year <= MAX_PUBLICATION_YEAR else None
