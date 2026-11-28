import contextlib
import logging
import os
import shutil
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from ebooklib import epub
from PIL import Image

from app.config import settings
from app.services.importers.base import (
    BookImporter,
    BookMetadata,
)
from app.services.importers.exceptions import ImportBookException
from app.services.importers.isbn import canonical13, extract_isbn_from_identifier
from app.services.importers.text_utils import parse_authors

logger = logging.getLogger(__name__)


class EpubImporter(BookImporter):
    FORMAT = 'epub'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.book = None

    def get_metadata(self):
        try:
            self.book = self._read_ebook()
        except Exception as e:
            logger.info('Failed to import book')
            raise ImportBookException from e

        title = None
        with contextlib.suppress(IndexError):
            title = self.book.get_metadata("DC", 'title')[0][0]
        if not title:
            title = Path(self.file.filename).stem

        extended_title = ''
        with contextlib.suppress(IndexError):
            extended_title = self.book.get_metadata("DC", 'extended-title')[0][0]

        title = title if len(title) >= len(extended_title) else extended_title

        authors = self._get_authors()

        publisher = None
        with contextlib.suppress(IndexError):
            publisher = self.book.get_metadata("DC", "publisher")[0][0]

        languages = [language[0] for language in self.book.get_metadata("DC", "language")]

        published_date = None
        plain_date = None
        for value, attributes in self.book.get_metadata("DC", "date"):
            event = next(
                (
                    attribute_value
                    for attribute_name, attribute_value in attributes.items()
                    if attribute_name.rsplit("}", 1)[-1] in ("event", "opf:event")
                ),
                "",
            ).strip().lower()
            if event == "publication":
                published_date = value
                break
            if not event and plain_date is None:
                plain_date = value
        published_date = published_date or plain_date

        description = ''
        with contextlib.suppress(IndexError):
            description = self.book.get_metadata("DC", "description")[0][0]

        tags = []

        isbns = self._get_isbns()

        return BookMetadata(
            authors=authors,
            title=title,
            description=description,
            publisher=publisher,
            languages=languages,
            published_date=published_date,
            tags=tags,
            isbn=isbns[0] if isbns else None,
            original_isbn=isbns[1] if len(isbns) > 1 else None,
        )

    def extract_cover(self):
        filename = None

        try:
            cover_item_filename = self.book.get_metadata('OPF', 'cover')[0][1]['content']
        except (IndexError, KeyError):
            cover_item_filename = ''

        for item in self.book.get_items():
            if (
                    'cover' in item.file_name.lower() or 'cover' in item.id or cover_item_filename == item.file_name) and item.media_type in [
                'image/jpeg',
                'image/png',
            ]:
                filename = self._cover_filename
                path = Path(settings.static_path, settings.cover_images_path, filename)
                cover_image = item.get_content()
                image = Image.open(BytesIO(cover_image))
                if image.mode != 'RGB':
                    image = image.convert('RGB')
                image.save(str(path))
                break

        return filename

    def _get_authors(self):
        authors = []
        for contributor in self.book.get_metadata("DC", "creator"):
            authors.extend(parse_authors(contributor[0]))
        return authors

    def _get_isbns(self):
        seen: set[str] = set()
        isbns: list[str] = []
        for identifier in self.book.get_metadata("DC", "identifier"):
            value = identifier[0]
            scheme = None
            for attr_key, attr_value in identifier[1].items():
                if attr_key.endswith('}scheme') or attr_key == 'scheme':
                    scheme = attr_value
                    break
            isbn = extract_isbn_from_identifier(value, scheme)
            if isbn and canonical13(isbn) not in seen:
                seen.add(canonical13(isbn))
                isbns.append(isbn)
        return isbns

    def _read_ebook(self):
        """Read EPUB — use path directly for local files, temp file for uploads."""
        path = getattr(self.file, 'path', None)
        if path is not None:
            logger.info('Reading EPUB from path: %s', self.file.filename)
            return epub.read_epub(str(path))
        with NamedTemporaryFile(delete=False) as temp_file:
            self.file.file.seek(0)
            shutil.copyfileobj(self.file.file, temp_file)
            temp_path = temp_file.name
        try:
            book = epub.read_epub(temp_path)
        finally:
            os.unlink(temp_path)
        return book
