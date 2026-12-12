import base64
from io import BytesIO

import pytest
import responses
from PIL import Image

from errors import NoSolutionFoundError
from src import config
from src.automation.polyvsp_test_runner import PolyVSPTestRunner
from src.images.openedu_images import OpenEduImageStore
from src.openedu.questions.fill import FillQuestion
from src.providers.polyvsp.models import Resolution
from src.solvers.polyvsp_solver import PolyVSPSolver
from tests.test_polyvsp.test_auto import (
    URL,
    app_for_test,
    choice_html,
    posts,
    register_page,
    wrapper,
)
from tests.test_polyvsp.test_matching import data

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j0XQAAAAASUVORK5CYII=')
IMAGE = 'https://courses.openedu.ru/asset-v1:spbstu+RUSHIS2+fall_2026+type@asset+block@portrait.png'


@responses.activate
def test_images_use_authenticated_session_and_cache_by_content(tmp_path):
    app = app_for_test()
    responses.get(IMAGE, body=PNG, content_type='image/png')
    store = OpenEduImageStore(app._api.session, tmp_path)
    first = store.fetch(IMAGE)
    assert first.read_bytes() == PNG
    assert store.fetch(IMAGE) == first
    assert len(responses.calls) == 1
    assert 'fake-test-token' in responses.calls[0].request.headers.get('Cookie', '')


@responses.activate
def test_static_gif_is_converted_to_png(tmp_path):
    with BytesIO() as data:
        Image.new('RGB', (12, 8), 'white').save(data, format='GIF')
        responses.get(IMAGE, body=data.getvalue(), content_type='image/gif')
    saved = OpenEduImageStore(app_for_test()._api.session, tmp_path).fetch(IMAGE)
    assert saved.suffix == '.png'
    with Image.open(saved) as decoded:
        assert decoded.format == 'PNG' and decoded.size == (12, 8)


@responses.activate
def test_image_redirect_cannot_forward_cookies_to_external_host(tmp_path):
    responses.get(IMAGE, status=302, headers={'Location': 'https://evil.org/image.png'})
    with pytest.raises(NoSolutionFoundError):
        OpenEduImageStore(app_for_test()._api.session, tmp_path).fetch(IMAGE)
    assert len(responses.calls) == 1


@pytest.mark.parametrize('bad', ['http://courses.openedu.ru/x.png', 'file:///C:/private.png',
                                  'https://evil.org/x.png', 'https://courses.openedu.ru.evil.org/x.png',
                                  'https://user:pass@courses.openedu.ru/x.png'])
def test_untrusted_image_urls_are_rejected_before_fetch(tmp_path, bad):
    with pytest.raises(NoSolutionFoundError):
        OpenEduImageStore(app_for_test()._api.session, tmp_path).fetch(bad)


@responses.activate
@pytest.mark.parametrize('body,max_bytes', [(b'<html>login required</html>', 1000), (PNG * 10, 100)])
def test_non_images_and_oversized_downloads_are_not_sent_to_model(tmp_path, body, max_bytes):
    responses.get(IMAGE, body=body)
    with pytest.raises(NoSolutionFoundError):
        OpenEduImageStore(app_for_test()._api.session, tmp_path, max_bytes=max_bytes).fetch(IMAGE)
    assert not list(tmp_path.glob('*'))


def test_text_database_cannot_answer_an_unseen_image(tmp_path):
    question = FillQuestion(id='q', text='Q', image_paths=[str(tmp_path / 'image.png')])
    result = PolyVSPSolver(data([('Q', 'A')])).resolve(question)
    assert result.status == 'unresolved'


@responses.activate
def test_vision_fallback_receives_images_and_still_previews_without_submission(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'userdata_dir', str(tmp_path))
    register_page(wrapper(choice_html(f'<img src="{IMAGE}">Q')))
    responses.get(IMAGE, body=PNG, content_type='image/png')
    class VisionResolver:
        supports_images = True
        def resolve(self, question):
            assert len(question.image_paths) == 1
            from pathlib import Path
            assert Path(question.image_paths[0]).read_bytes() == PNG
            return Resolution(status='resolved', question=question.text, answer=['A'], composed=question.compose('A'))
    report = PolyVSPTestRunner(app_for_test(), VisionResolver()).run(URL)
    assert report.problems[0].status == 'preview'
    assert posts() == []


@responses.activate
def test_loading_spinner_is_not_exam_content_and_format_example_is_not_question():
    content = ('<h3 class="problem-header">What year?</h3><p>Ответ запишите в формате: 1223</p>'
               '<div class="wrapper-problem-response"><div class="equation">'
               '<img class="loading" src="https://cdn2.openedu.ru/static/images/spinner.bc34f953403f.gif">'
               '</div><input type="text" id="input_abc_2_1" value=""></div>')
    register_page(wrapper(content))
    report = PolyVSPTestRunner(app_for_test(), PolyVSPSolver(data([('What year?', '1922')]))).run(URL)
    assert report.problems[0].answers == {'input_abc_2_1': '1922'}
    assert len(responses.calls) == 2
