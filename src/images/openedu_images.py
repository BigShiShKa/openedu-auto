"""Bounded image attachments from the authenticated OpenEdu session."""

import hashlib
import os
import tempfile
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from PIL import Image
from requests import RequestException, Session

from errors import NoSolutionFoundError


class OpenEduImageStore:
    def __init__(self, session: Session, directory: str | Path, *, max_bytes: int = 2 * 1024 * 1024):
        self.session, self.directory, self.max_bytes = session, Path(directory), max_bytes
        self._memory: dict[str, Path] = {}

    @staticmethod
    def _url(value: str) -> str:
        url = urljoin('https://courses.openedu.ru/', value)
        try:
            parts = urlsplit(url)
            if (parts.scheme != 'https' or parts.hostname not in {'courses.openedu.ru', 'apps.openedu.ru'}
                    or parts.port not in {None, 443} or parts.username is not None or parts.password is not None
                    or any(ord(c) < 33 or c == '\\' for c in url)):
                raise ValueError('Untrusted image URL')
            return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ''))
        except ValueError:
            raise NoSolutionFoundError('Image URL is outside the allowed OpenEdu hosts') from None

    @staticmethod
    def _suffix(content: bytes) -> str:
        if content.startswith(b'\x89PNG\r\n\x1a\n'):
            return '.png'
        if content.startswith(b'\xff\xd8\xff'):
            return '.jpg'
        if content.startswith(b'RIFF') and content[8:12] == b'WEBP':
            return '.webp'
        raise NoSolutionFoundError('Image content is not a supported PNG, JPEG or WebP')

    def _convert_gif(self, content: bytes) -> bytes:
        width = int.from_bytes(content[6:8], 'little')
        height = int.from_bytes(content[8:10], 'little')
        if not width or not height or width * height > 4_000_000:
            raise NoSolutionFoundError('GIF has unsupported dimensions')
        with BytesIO(content) as source, BytesIO() as output:
            try:
                with Image.open(source, formats=['GIF']) as image:
                    if image.is_animated:
                        raise NoSolutionFoundError('Animated GIF requires review in OpenEdu')
                    image.save(output, format='PNG')
            except (OSError, ValueError, Image.DecompressionBombError):
                raise NoSolutionFoundError('GIF could not be decoded') from None
            if output.tell() > self.max_bytes:
                raise NoSolutionFoundError('GIF exceeds the attachment size limit after conversion')
            return output.getvalue()

    def fetch(self, value: str) -> Path:
        original = self._url(value)
        if original in self._memory:
            return self._memory[original]
        url = original
        for _ in range(4):
            url = self._url(url)
            try:
                with self.session.get(url, timeout=20, allow_redirects=False, stream=True) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        target = response.headers.get('Location')
                        if not target:
                            raise NoSolutionFoundError('Image redirect has no target')
                        url = urljoin(url, target)
                        continue
                    response.raise_for_status()
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_content(chunk_size=65536):
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise NoSolutionFoundError('Image exceeds the attachment size limit')
                        chunks.append(chunk)
                    content = b''.join(chunks)
            except RequestException:
                raise NoSolutionFoundError('OpenEdu image could not be downloaded') from None
            if content.startswith((b'GIF87a', b'GIF89a')):
                content = self._convert_gif(content)
            suffix = self._suffix(content)
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / (hashlib.sha256(content).hexdigest() + suffix)
            if not path.exists() or path.read_bytes() != content:
                temporary: str | None = None
                try:
                    with tempfile.NamedTemporaryFile(dir=self.directory, suffix='.tmp', delete=False) as handle:
                        temporary = handle.name
                        handle.write(content)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, path)
                finally:
                    if temporary and os.path.exists(temporary):
                        os.unlink(temporary)
            self._memory[original] = path.resolve()
            return self._memory[original]
        raise NoSolutionFoundError('Image redirect limit exceeded')
