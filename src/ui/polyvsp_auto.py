"""CLI bridge from an explicit OpenEdu URL to preview or one-shot submission."""

import logging

from requests import RequestException

from errors import ConfigError, GenericOpenEduError, ReloginReceived, Unauthorized
from src import config
from src.automation.autosolver import OpenEduAutoSolver
from src.automation.polyvsp_test_runner import (
    PolyVSPTestRunner,
    TestRunReport,
    parse_test_url,
)
from src.openedu.openedu import OpenEdu
from src.providers.polyvsp.models import PolyVSPError
from src.ui.polyvsp import ReferenceImageDescriber, ReferenceSession, display_result

logger = logging.getLogger(__name__)


def display_run_report(report: TestRunReport) -> None:
    labels = {'preview': 'Готово к отправке', 'submitted': 'Отправлено, полный балл',
              'unresolved': 'Неоднозначно, не отправлено', 'skipped': 'Пропущено',
              'incorrect': 'Отправлено, неполный балл', 'error': 'Ошибка отправки'}
    print('\nРезультаты по заданиям:')
    for problem in report.problems:
        score = f' ({problem.score:g}/{problem.total:g})' if problem.score is not None and problem.total is not None else ''
        print(f'{problem.block_id}: {labels[problem.status]}{score}')
        if problem.reason:
            print('Причина:', problem.reason)
    print(f'Режим: {"автоотправка" if report.submit else "просмотр без отправки"}; '
          f'заданий обработано: {len(report.problems)}; '
          f'готово к отправке: {sum(p.status == "preview" for p in report.problems)}; '
          f'требуют проверки: {sum(p.status == "unresolved" for p in report.problems)}; '
          f'пропущено: {sum(p.status == "skipped" for p in report.problems)}; '
          f'попыток отправки: {report.attempts}; '
          f'успешно отправлено: {sum(p.status == "submitted" for p in report.problems)}; '
          f'время: {report.elapsed:.1f} с')
    if report.reason:
        print('Состояние:', report.status, '—', report.reason)


def run_polyvsp_url(url: str, *, submit: bool = False, llm_fallback: bool = False,
                    app: OpenEdu | None = None) -> TestRunReport | None:
    session: ReferenceSession | None = None
    try:
        parse_test_url(url)
        settings = config.get_polyvsp_settings().model_copy(update={'enabled': True, 'fallback_llm': llm_fallback})
        session = ReferenceSession(settings)
        resolver = session.load()
        if app is None:
            # Import lazily because the normal menu also imports this entrypoint.
            from src.ui.menu import require_login
            bootstrap = OpenEduAutoSolver(resolver, ReferenceImageDescriber())
            require_login(bootstrap)
            app = bootstrap.app
        print('POLYVSP: автоотправка включена для указанной страницы.' if submit
              else 'POLYVSP: просмотр результатов, ответы в OpenEdu не отправляются.')
        print(f'Резерв LLM для этого запуска: {llm_fallback}')
        if llm_fallback:
            print('LLM backend:', config.config.get('llm-backend', 'openai'))
            if config.config.get('llm-backend') == 'codex':
                print('Сначала POLYVSP, затем один запрос Codex для оставшихся вопросов без кэшированного ответа.')
        report = PolyVSPTestRunner(app, resolver, submit=submit, on_result=display_result).run(url)
        display_run_report(report)
        return report
    except (PolyVSPError, ConfigError, GenericOpenEduError, Unauthorized, ReloginReceived, RequestException, ValueError, OSError) as error:
        logger.warning('POLYVSP URL run failed: %s', type(error).__name__)
        print(f'Запуск не выполнен ({type(error).__name__}). Проверьте URL, авторизацию, доступ к курсу и подключение.')
        return None
    finally:
        if app is not None:
            try:
                app.save()
            except OSError:
                logger.warning('Could not persist OpenEdu session state')
        if session is not None:
            try:
                session.statistics()
            except PolyVSPError:
                print('Статистика базы недоступна: обновите кэш POLYVSP.')
            finally:
                session.client.close()


def prompt_polyvsp_url(app: OpenEdu | None = None) -> TestRunReport | None:
    url = input('Ссылка на страницу теста OpenEdu: ').strip()
    mode = input('1 — просмотр без отправки, 2 — автоотправка [1]: ').strip() or '1'
    if mode not in {'1', '2'}:
        print('Неизвестный режим.')
        return None
    llm = input('Использовать резерв LLM? [y/N]: ').strip().lower() == 'y'
    return run_polyvsp_url(url, submit=mode == '2', llm_fallback=llm, app=app)
