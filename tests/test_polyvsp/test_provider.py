from pathlib import Path
from unittest.mock import patch

import pytest
import requests
import responses

from src.providers.polyvsp.client import PolyVSPClient
from src.providers.polyvsp.models import CacheError, PolyVSPError
from src.providers.polyvsp.parser import PolyVSPParser
from src.providers.polyvsp.repository import PolyVSPRepository
from src.providers.polyvsp.security import validate_source_url
from src.providers.polyvsp.storage import PolyVSPStorage

URL = 'https://polyvsp.ru/istrus2/'
HTML = Path(__file__).with_name('fixtures').joinpath('course.html').read_text(encoding='utf-8')


def test_actual_tablepress_shape_duplicates_conflicts_and_images():
    data = PolyVSPParser().parse(HTML, URL)
    assert len(data.records) == 6
    assert data.duplicate_count == 1
    assert data.invalid_count == 2
    assert all(r.conflicting for r in data.records[:1])
    assert sum(r.conflicting for r in data.records) == 2
    assert data.records[1].answers == ['Красный', 'Синий & белый']
    image = next(r for r in data.records if r.question_images)
    assert image.question_images == ['https://polyvsp.ru/images/map.png']
    assert image.answer_images == ['https://polyvsp.ru/images/answer.png']
    assert '<img' in image.question_html
    assert data.records[-2].answers == ['Первый', 'Второй']
    assert data.records[-1].answers == ['Альфа', 'Бета']
    assert data.records[-1].raw_answer.startswith('(13)')


def test_catalog_is_scoped_and_excludes_external_services():
    html = '<nav><h2><a href="/noise/">Noise</a></h2></nav><div class="post-text"><h2><a href="/course/">Курс</a></h2><h2><a href="https://vk.com/x">VK</a></h2></div>'
    assert [(c.title, c.url) for c in PolyVSPParser().parse_catalog(html)] == [('Курс', 'https://polyvsp.ru/course/')]


@pytest.mark.parametrize('url', ['http://polyvsp.ru/a', 'https://polyvsp.ru.evil.org/a', 'https://evil.org/a', 'https://polyvsp.ru@evil.org/a', 'https://user:pass@polyvsp.ru/a', 'https://polyvsp.ru:444/a', 'https://polyvsp.ru/\\evil', 'https://polyvsp.ru/wp-admin/', 'https://polyvsp.ru/a?token=secret'])
def test_rejects_unsafe_urls(url):
    with pytest.raises(ValueError):
        validate_source_url(url)


def test_storage_checksum_ttl_and_corruption(tmp_path):
    store = PolyVSPStorage(tmp_path, ttl_hours=1)
    data = PolyVSPParser().parse(HTML, URL)
    with patch('src.providers.polyvsp.storage.time.time', return_value=data.fetched_at + 3599):
        assert store.is_fresh(data)
    with patch('src.providers.polyvsp.storage.time.time', return_value=data.fetched_at + 3600):
        assert not store.is_fresh(data)
    store.save(data)
    assert store.load(URL).records == data.records
    assert len(list(tmp_path.glob('*.json'))) == 1
    cache = next(tmp_path.glob('*.json'))
    cache.write_text(cache.read_text(encoding='utf-8').replace('1900', '1999'), encoding='utf-8')
    with pytest.raises(CacheError):
        store.load(URL)


def test_atomic_write_preserves_old_data(tmp_path):
    store = PolyVSPStorage(tmp_path)
    data = PolyVSPParser().parse(HTML, URL)
    store.save(data)
    with patch('src.providers.polyvsp.storage.os.replace', side_effect=OSError('disk error')):
        with pytest.raises(OSError):
            store.save(data)
    assert store.load(URL).records == data.records
    assert not list(tmp_path.glob('*.tmp'))


def robot():
    responses.get('https://polyvsp.ru/robots.txt', body='User-agent: *\nDisallow: /wp-admin/\n')


@responses.activate
def test_retry_redirect_guard_and_request_count():
    robot()
    responses.get(URL, body=requests.Timeout())
    responses.get(URL, body=HTML)
    with PolyVSPClient(retries=1, min_interval=0) as client, patch('src.providers.polyvsp.client.time.sleep'):
        assert 'tablepress' in client.get_html(URL)
        assert client.http_requests == 3
    responses.get('https://polyvsp.ru/bad/', status=302, headers={'Location': 'https://evil.org/private'})
    with PolyVSPClient(min_interval=0) as client:
        with pytest.raises(PolyVSPError):
            client.get_html('https://polyvsp.ru/bad/')
    assert not any('evil.org' in c.request.url for c in responses.calls)


@responses.activate
def test_http_error_is_bounded():
    robot()
    responses.get(URL, status=404)
    with PolyVSPClient(retries=2, min_interval=0) as client:
        with pytest.raises(PolyVSPError):
            client.get_html(URL)
        assert client.http_requests == 2


@responses.activate
def test_robots_denial_blocks_course():
    responses.get('https://polyvsp.ru/robots.txt', body='User-agent: *\nDisallow: /istrus2/\n')
    with PolyVSPClient(min_interval=0) as client:
        with pytest.raises(PolyVSPError):
            client.get_html(URL)
        assert client.http_requests == 1


@responses.activate
def test_repository_queries_cache_and_offline_fallback(tmp_path):
    robot()
    responses.get(URL, body=HTML)
    with PolyVSPClient(min_interval=0) as client:
        repo = PolyVSPRepository(client, PolyVSPStorage(tmp_path, ttl_hours=0))
        first = repo.load_course(URL)
        assert not first.stale
        responses.replace(responses.GET, URL, body=requests.ConnectionError())
        with patch('src.providers.polyvsp.client.time.sleep'):
            cached = repo.load_course(URL)
        assert cached.stale and cached.from_cache
        assert cached.records == first.records
        assert client.http_requests <= 5


@responses.activate
def test_fresh_cache_does_not_contact_site(tmp_path):
    storage = PolyVSPStorage(tmp_path)
    storage.save(PolyVSPParser().parse(HTML, URL))
    with PolyVSPClient(min_interval=0) as client:
        assert PolyVSPRepository(client, storage).load_course(URL).from_cache
        assert client.http_requests == 0
