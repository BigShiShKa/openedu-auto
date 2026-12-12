"""Bounded HTTP with per-hop URL checks, robots policy and gentle pacing."""

import math
import time
from typing import Self
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

from src.providers.polyvsp.models import PolyVSPError
from src.providers.polyvsp.security import validate_source_url


class PolyVSPClient:
    user_agent = 'openedu-auto-polyvsp/1.0'

    def __init__(self, *, timeout: float = 20, retries: int = 2, min_interval: float = 1,
                 session: requests.Session | None = None):
        if (not math.isfinite(timeout) or timeout <= 0 or not 0 <= retries <= 5
                or not math.isfinite(min_interval) or min_interval < 0):
            raise ValueError('Invalid HTTP timeout, retries or interval')
        self.timeout, self.retries, self.min_interval = timeout, retries, min_interval
        self.session = session or requests.Session()
        self._owns_session = session is None
        self.session.headers.update({'User-Agent': self.user_agent})
        self.http_requests = 0
        self._last_request: float | None = None
        self._robots: dict[str, RobotFileParser] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def _request(self, url: str) -> requests.Response:
        for attempt in range(self.retries + 1):
            if self._last_request is not None:
                time.sleep(max(0, self.min_interval - (time.monotonic() - self._last_request)))
            self._last_request = time.monotonic()
            self.http_requests += 1
            try:
                response = self.session.get(url, timeout=self.timeout, allow_redirects=False)
            except (requests.Timeout, requests.ConnectionError):
                if attempt == self.retries:
                    raise PolyVSPError('POLYVSP network unavailable after bounded retries') from None
                time.sleep(2 ** attempt)
                continue
            except requests.RequestException:
                raise PolyVSPError('POLYVSP HTTP request failed') from None
            if response.status_code in {429, 500, 502, 503, 504} and attempt < self.retries:
                retry_after = response.headers.get('Retry-After', '')
                if retry_after and (not retry_after.isdigit() or int(retry_after) > 60):
                    raise PolyVSPError('POLYVSP requested a longer pause; retry later')
                time.sleep(max(2 ** attempt, int(retry_after or '0')))
                continue
            return response
        raise PolyVSPError('POLYVSP retry limit exceeded')

    def _fetch(self, url: str, *, robots_request: bool = False) -> str:
        for _ in range(6):
            try:
                url = validate_source_url(url)
            except ValueError:
                raise PolyVSPError('POLYVSP redirect/source URL rejected') from None
            if not robots_request:
                self._check_robots(url)
            response = self._request(url)
            if response.status_code in {301, 302, 303, 307, 308}:
                target = response.headers.get('Location')
                if not target:
                    raise PolyVSPError('POLYVSP redirect missing Location')
                url = urljoin(url, target)
                continue
            if robots_request and response.status_code == 404:
                return 'User-agent: *\nAllow: /'
            if not 200 <= response.status_code < 300:
                raise PolyVSPError(f'POLYVSP returned HTTP {response.status_code}')
            if len(response.content) > 10 * 1024 * 1024:
                raise PolyVSPError('POLYVSP page exceeds 10 MiB')
            response.encoding = 'utf-8'
            return response.text
        raise PolyVSPError('POLYVSP redirect limit exceeded')

    def _check_robots(self, url: str) -> None:
        host = urlsplit(url).netloc
        if host not in self._robots:
            text = self._fetch(f'https://{host}/robots.txt', robots_request=True)
            policy = RobotFileParser()
            policy.parse(text.splitlines())
            self._robots[host] = policy
            delay = policy.crawl_delay(self.user_agent)
            if delay is not None:
                self.min_interval = max(self.min_interval, float(delay))
        if not self._robots[host].can_fetch(self.user_agent, url):
            raise PolyVSPError('POLYVSP robots.txt disallows this page')

    def get_html(self, url: str) -> str:
        return self._fetch(validate_source_url(url))

    def get_catalog(self) -> str:
        return self.get_html('https://polyvsp.ru/vibpredmet/')

    def get_course(self, url: str) -> str:
        return self.get_html(url)
