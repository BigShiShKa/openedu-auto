"""Atomic JSON cache with validated schema, source identity and SHA-256."""

import hashlib
import json
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from src.providers.polyvsp.models import CacheError, CourseData
from src.providers.polyvsp.normalization import normalize
from src.providers.polyvsp.security import validate_source_url


def _canonical(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


class PolyVSPStorage:
    version = 1

    def __init__(self, directory: str | Path = 'userdata/polyvsp_cache', *, ttl_hours: float = 168):
        if not math.isfinite(ttl_hours) or ttl_hours < 0:
            raise ValueError('Cache TTL must be finite and nonnegative')
        self.directory = Path(directory)
        self.ttl_hours = ttl_hours

    def _path(self, url: str) -> Path:
        key = hashlib.sha256(validate_source_url(url).encode()).hexdigest()
        return self.directory / f'{key}.json'

    def load(self, url: str) -> CourseData | None:
        path = self._path(url)
        try:
            envelope = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise CacheError('POLYVSP cache cannot be read or decoded') from None
        try:
            payload = envelope['data']
            if (type(envelope['version']) is not int or envelope['version'] != self.version
                    or envelope['sha256'] != hashlib.sha256(_canonical(payload)).hexdigest()):
                raise ValueError('Cache version or checksum mismatch')
            data = CourseData.model_validate(payload, strict=True)
            if data.source_url != validate_source_url(url) or not data.records:
                raise ValueError('Wrong cache source or empty records')
            for record in data.records:
                if (record.source_url != data.source_url or record.normalized_question != normalize(record.question)
                        or record.normalized_answers != [normalize(value) for value in record.answers]
                        or not record.normalized_question or (not record.answers and not record.answer_images)):
                    raise ValueError('Invalid cached record')
            return data.model_copy(update={'from_cache': True, 'stale': not self.is_fresh(data)})
        except (KeyError, TypeError, ValueError, ValidationError):
            raise CacheError('POLYVSP cache integrity/schema check failed') from None

    def is_fresh(self, data: CourseData) -> bool:
        age = time.time() - data.fetched_at
        return 0 <= age < self.ttl_hours * 3600

    def save(self, data: CourseData) -> None:
        path = self._path(data.source_url)
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = data.model_dump(exclude={'from_cache', 'stale'})
        envelope = {'version': self.version, 'sha256': hashlib.sha256(_canonical(payload)).hexdigest(), 'data': payload}
        temp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(mode='wb', suffix='.tmp', dir=self.directory, delete=False) as handle:
                temp_path = handle.name
                handle.write(_canonical(envelope))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)

    def clear(self, url: str) -> None:
        self._path(url).unlink(missing_ok=True)

    def clear_all(self) -> int:
        count = 0
        for path in self.directory.glob('*.json'):
            if len(path.stem) == 64 and all(c in '0123456789abcdef' for c in path.stem):
                path.unlink()
                count += 1
        return count
