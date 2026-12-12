import json
from unittest.mock import patch

import pytest
import requests
import responses

from src.providers.polyvsp.client import PolyVSPClient
from src.providers.polyvsp.models import CacheError, PolyVSPError
from src.providers.polyvsp.repository import PolyVSPRepository
from src.providers.polyvsp.storage import PolyVSPStorage
from src.ui.polyvsp import ReferenceSession, review_local_html
from src import config
from tests.test_polyvsp.test_provider import HTML, URL, robot
from tests.test_polyvsp.test_matching import data
from src.solvers.fallback_solver import FallbackSolver
from src.solvers.polyvsp_solver import PolyVSPSolver
from src.openedu.questions.fill import FillQuestion
from tests.test_regressions import FakeLLM


@responses.activate
def test_exhausted_network_retries_are_bounded():
    robot()
    responses.get(URL, body=requests.Timeout())
    with PolyVSPClient(retries=2, min_interval=0) as client, patch('src.providers.polyvsp.client.time.sleep'):
        with pytest.raises(PolyVSPError):
            client.get_html(URL)
        assert client.http_requests == 4


@responses.activate
def test_redirect_loop_is_bounded():
    robot()
    responses.get(URL, status=302, headers={'Location': '/istrus2/'})
    with PolyVSPClient(min_interval=0) as client:
        with pytest.raises(PolyVSPError):
            client.get_html(URL)
        assert client.http_requests == 7


@responses.activate
def test_rate_limit_retry_after_is_respected():
    robot()
    responses.get(URL, status=429, headers={'Retry-After': '5'})
    responses.get(URL, body=HTML)
    with PolyVSPClient(min_interval=0) as client, patch('src.providers.polyvsp.client.time.sleep') as sleep:
        client.get_html(URL)
        assert any(call.args == (5,) for call in sleep.call_args_list)
        assert client.http_requests == 3


@responses.activate
def test_forced_refresh_and_malformed_refresh_preserve_cache(tmp_path):
    robot()
    responses.get(URL, body=HTML)
    store = PolyVSPStorage(tmp_path)
    with PolyVSPClient(min_interval=0) as client:
        repo = PolyVSPRepository(client, store)
        old = repo.load_course(URL)
        assert repo.load_course(URL).from_cache
        assert client.http_requests == 2
        fresh = repo.load_course(URL, force=True)
        assert not fresh.from_cache
        assert client.http_requests == 3
        responses.replace(responses.GET, URL, body='<html>maintenance</html>')
        assert repo.load_course(URL, force=True).from_cache
        assert store.load(URL).records == old.records


@responses.activate
def test_corrupt_cache_is_not_used_when_site_is_offline(tmp_path):
    store = PolyVSPStorage(tmp_path)
    store.save(data([('Q', 'A')]))
    next(tmp_path.glob('*.json')).write_text('{bad json', encoding='utf-8')
    with pytest.raises(CacheError):
        store.load('https://polyvsp.ru/course/')
    responses.get('https://polyvsp.ru/robots.txt', status=503)
    with PolyVSPClient(retries=0, min_interval=0) as client:
        with pytest.raises(PolyVSPError):
            PolyVSPRepository(client, store).load_course('https://polyvsp.ru/course/')


@pytest.mark.parametrize('bad', ['[]', '{}', '{"version":999,"data":{},"sha256":"bad"}'])
def test_cache_schema_is_checked(tmp_path, bad):
    store = PolyVSPStorage(tmp_path)
    store.save(data([('Q', 'A')]))
    next(tmp_path.glob('*.json')).write_text(bad, encoding='utf-8')
    with pytest.raises(CacheError):
        store.load('https://polyvsp.ru/course/')


def test_actual_llm_calls_distinguish_cached_answers():
    solver = FallbackSolver([PolyVSPSolver(data([('Known', 'A')])), FakeLLM()])
    question = FillQuestion(id='q', text='Missing')
    assert solver.resolve(question).status == 'resolved'
    assert solver.resolve(question).status == 'resolved'
    assert solver.stats.llm_answers == 2
    assert solver.stats.llm_calls == 1


@responses.activate
def test_session_uses_one_database_for_all_questions(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'userdata_dir', str(tmp_path))
    robot()
    responses.get(URL, body=HTML)
    settings = config.PolyVSPSettings(fallback_llm=False, min_interval_seconds=1)
    session = ReferenceSession(settings)
    try:
        with patch('src.providers.polyvsp.client.time.sleep'):
            for _ in range(3):
                result = session.search(FillQuestion(id='q', text='Когда основан город Пример?'))
                assert result.status == 'unresolved'
        assert session.client.http_requests == 2
        assert session.stats.total == 3
        assert session.stats.ambiguous == 3
    finally:
        session.client.close()


def test_reference_local_openedu_fixture_has_no_api_calls(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'userdata_dir', str(tmp_path))
    session = ReferenceSession(config.PolyVSPSettings(fallback_llm=False))
    session.storage.save(data([('Known', 'A')]).model_copy(update={'source_url': URL}))
    # Use a valid source identity throughout the cached records.
    saved = data([('Known', 'A')])
    saved.source_url = URL
    for record in saved.records:
        record.source_url = URL
    session.storage.save(saved)
    try:
        with patch('requests.sessions.Session.request', side_effect=AssertionError('unexpected HTTP')):
            assert review_local_html(session, 'tests/data/full/with_video.html') > 0
    finally:
        session.client.close()
