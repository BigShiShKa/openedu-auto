"""Load whole disciplines once and preserve usable data across outages."""

import logging

from src.providers.polyvsp.client import PolyVSPClient
from src.providers.polyvsp.models import (
    CacheError,
    CourseData,
    Discipline,
    PolyVSPError,
)
from src.providers.polyvsp.parser import PolyVSPParser
from src.providers.polyvsp.security import validate_source_url
from src.providers.polyvsp.storage import PolyVSPStorage

logger = logging.getLogger(__name__)


class PolyVSPRepository:
    def __init__(self, client: PolyVSPClient, storage: PolyVSPStorage, parser: PolyVSPParser | None = None):
        self.client, self.storage = client, storage
        self.parser = parser or PolyVSPParser()

    def catalog(self) -> list[Discipline]:
        return self.parser.parse_catalog(self.client.get_catalog())

    def load_course(self, url: str, *, force: bool = False) -> CourseData:
        url = validate_source_url(url)
        try:
            cached = self.storage.load(url)
        except CacheError:
            logger.warning('POLYVSP cache rejected; refreshing source')
            cached = None
        if cached is not None and self.storage.is_fresh(cached) and not force:
            return cached
        try:
            data = self.parser.parse(self.client.get_course(url), url)
        except PolyVSPError:
            if cached is None:
                raise
            logger.warning('POLYVSP refresh failed; using cached data (stale=%s)', cached.stale)
            return cached
        self.storage.save(data)
        return data
