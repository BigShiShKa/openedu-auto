"""Standalone reference CLI: reads public data and local HTML, never submits."""

import logging
import time
from datetime import UTC, datetime
from pathlib import Path

from errors import ConfigError, UnsupportedProblemType
from src import config
from src.images.image_describer import ImageDescriber
from src.openedu.oed_parser import OpenEduParser
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.fill import FillQuestion
from src.openedu.questions.question import Question
from src.openedu.questions.select import SelectQuestion
from src.providers.polyvsp.client import PolyVSPClient
from src.providers.polyvsp.models import (
    CourseData,
    PolyVSPError,
    Resolution,
    SessionStats,
)
from src.providers.polyvsp.normalization import normalize
from src.providers.polyvsp.repository import PolyVSPRepository
from src.providers.polyvsp.storage import PolyVSPStorage
from src.solvers.fallback_solver import FallbackSolver
from src.ui.solver_utils import build_polyvsp_solver

logger = logging.getLogger(__name__)


class ReferenceImageDescriber(ImageDescriber):
    def describe(self, url: str) -> str:
        return f'[Image requires visual review: {url}]'

    def get_description(self, url: str) -> str:
        return self.describe(url)


def display_result(result: Resolution) -> None:
    record = result.match.record
    lines = [f'Вопрос: {result.question}',
             f'Исходный вопрос: {record.question if record else "—"}',
             f'Предлагаемый ответ ({result.status}): {"; ".join(result.answer) or "—"}',
             f'Источник: {result.source}',
             (f'Метод: {result.match.method}; текстовое сходство: {result.match.similarity:.1f}%; '
              f'второй результат: {result.match.runner_up:.1f}%'),
             f'Противоречия: {"да" if record and record.conflicting else "нет"}',
             f'Причина unresolved / резервного решателя: {result.reason or "—"}']
    if record and (record.question_images or record.answer_images):
        lines.append('Изображения для ручной проверки: ' + ', '.join(record.question_images + record.answer_images))
    print('\n'.join(lines))
    print('Сходство текста не является вероятностью правильности ответа. Проверьте источник.')


class ReferenceSession:
    def __init__(self, settings: config.PolyVSPSettings):
        self.settings = settings
        self.client = PolyVSPClient(timeout=settings.timeout_seconds, retries=settings.retries,
                                    min_interval=settings.min_interval_seconds)
        self.storage = PolyVSPStorage(Path(config.userdata_dir) / 'polyvsp_cache', ttl_hours=settings.cache_ttl_hours)
        self.repository = PolyVSPRepository(self.client, self.storage)
        self.data: CourseData | None = None
        self.solver: FallbackSolver | None = None
        self.stats = SessionStats()

    def load(self, *, force: bool = False) -> FallbackSolver:
        if self.solver is None or force:
            self.data = self.repository.load_course(self.settings.course_url, force=force)
            self.solver = build_polyvsp_solver(self.data, self.settings)
            self.solver.stats = self.stats
            stamp = datetime.fromtimestamp(self.data.fetched_at, tz=UTC).isoformat()
            print(f'База: {self.data.title}; записей: {len(self.data.records)}; обновлена: {stamp}')
            if self.data.stale:
                print('Используется устаревший кэш: обновить источник не удалось.')
        return self.solver

    def choose_url(self, url: str) -> None:
        config.set_config('polyvsp-course-url', url)
        self.settings = config.get_polyvsp_settings()
        self.data, self.solver = None, None

    def statistics(self) -> None:
        data = self.data
        if data is None:
            data = self.storage.load(self.settings.course_url)
        if data:
            print(f'Записей: {len(data.records)}; дубликатов: {data.duplicate_count}; '
                  f'противоречивых записей: {sum(r.conflicting for r in data.records)}; '
                  f'пустых/повреждённых: {data.invalid_count}; устарел: {not self.storage.is_fresh(data)}')
            print('Последнее обновление UTC:', datetime.fromtimestamp(data.fetched_at, tz=UTC).isoformat())
        else:
            print('Локальной базы пока нет.')
        counters = self.stats.model_dump(exclude={'started_at'})
        labels = {'total': 'Всего вопросов', 'exact': 'Точные совпадения', 'fuzzy': 'Нечёткие совпадения',
                  'llm_answers': 'Ответы LLM', 'ambiguous': 'Неоднозначные', 'not_found': 'Не найдены',
                  'llm_calls': 'HTTP-обращения к LLM'}
        print('; '.join(f'{labels[key]}: {value}' for key, value in counters.items()))
        print(f'HTTP POLYVSP: {self.client.http_requests}; время: {time.monotonic() - self.stats.started_at:.1f} с')

    def search(self, question: Question) -> Resolution:
        result = self.load().resolve(question)
        display_result(result)
        return result


def _input_question() -> Question:
    text = input('Текст вопроса: ').strip()
    if not text:
        raise ValueError('Введите непустой вопрос')
    mode = input('Тип: 1 — текст, 2 — одиночный выбор, 3 — множественный, 4 — список [1]: ').strip() or '1'
    if mode == '1':
        return FillQuestion(id='reference', text=text)
    options = [opt.strip() for opt in input('Варианты ответа через |: ').split('|') if opt.strip()]
    if len(options) < 2:
        raise ValueError('Нужно хотя бы два варианта')
    if mode == '4':
        return SelectQuestion(id='reference', text=text, options=[(opt, f'option_{i}') for i, opt in enumerate(options)])
    if mode not in {'2', '3'}:
        raise ValueError('Неизвестный тип вопроса')
    return ChoiceQuestion(id='input_reference_1_1', text=text, options=options, multiple=mode == '3',
                          ids=[f'input_reference_1_1_choice_{i}' for i in range(len(options))])


def review_local_html(session: ReferenceSession, filename: str) -> int:
    """Parse an exported OpenEdu vertical without an account or HTTP access."""
    html = Path(filename).read_text(encoding='utf-8')
    parser = OpenEduParser(ReferenceImageDescriber())
    problems = parser.parse_vertical_block_html(html)
    count = 0
    for problem in problems:
        for question in problem:
            session.search(question)
            count += 1
    return count


def polyvsp_menu() -> None:
    try:
        settings = config.get_polyvsp_settings()
    except ConfigError as error:
        print(error)
        return
    # Entering this workflow is an explicit opt-in; legacy solver selection
    # never consults this flag and never receives a reference solver.
    config.set_config('polyvsp-enabled', True)
    session = ReferenceSession(settings.model_copy(update={'enabled': True}))
    print('POLYVSP: поиск и самопроверка без отправки. Отдельный запуск теста по ссылке — пункт 11.')
    try:
        while True:
            print(f'\nДисциплина: {session.settings.course_url}; резерв LLM: {session.settings.fallback_llm}')
            print('1. Каталог / выбор дисциплины\n2. Ввести URL дисциплины\n3. Найти ответ\n'
                  '4. Самопроверка\n5. Обновить базу\n6. Статистика\n7. Очистить кэш дисциплины\n'
                  '8. Включить / выключить резерв LLM\n9. Самопроверка локального HTML OpenEdu\n'
                  '10. Очистить весь кэш POLYVSP\n11. Тест OpenEdu по ссылке\n0. Назад')
            command = input('Выбор: ').strip()
            try:
                if command == '0':
                    break
                if command == '1':
                    catalog = session.repository.catalog()
                    for i, course in enumerate(catalog, start=1):
                        print(f'{i}. {course.title} — {course.url}')
                    number = input('Номер дисциплины (Enter — оставить прежнюю): ').strip()
                    if number:
                        index = int(number) - 1
                        if not 0 <= index < len(catalog):
                            raise ValueError('Неверный номер дисциплины')
                        session.choose_url(catalog[index].url)
                elif command == '2':
                    session.choose_url(input('HTTPS URL POLYVSP: ').strip())
                elif command in {'3', '4'}:
                    question = _input_question()
                    own = input('Ваш ответ (несколько через |): ').strip() if command == '4' else None
                    result = session.search(question)
                    if own is not None and result.status == 'resolved':
                        same = sorted(normalize(a) for a in own.split('|')) == sorted(normalize(a) for a in result.answer)
                        print('Совпадает с предложением источника.' if same else 'Отличается от предложения источника; проверьте вручную.')
                elif command == '5':
                    session.load(force=True)
                elif command == '6':
                    session.statistics()
                elif command == '7':
                    session.storage.clear(session.settings.course_url)
                    session.data, session.solver = None, None
                    print('Кэш дисциплины очищен.')
                elif command == '8':
                    config.set_config('polyvsp-fallback-llm', not session.settings.fallback_llm)
                    session.settings = config.get_polyvsp_settings()
                    session.solver = None
                elif command == '9':
                    count = review_local_html(session, input('Путь к HTML страницы OpenEdu: ').strip())
                    print(f'Проверено вопросов: {count}')
                elif command == '10':
                    print(f'Удалено файлов кэша: {session.storage.clear_all()}')
                    session.data, session.solver = None, None
                elif command == '11':
                    from src.ui.polyvsp_auto import prompt_polyvsp_url
                    prompt_polyvsp_url()
                else:
                    print('Неизвестный пункт меню.')
            except (PolyVSPError, ConfigError, ValueError, OSError, UnsupportedProblemType) as error:
                # Do not log request exceptions/headers or arbitrary user URLs.
                logger.warning('Reference action failed: %s', type(error).__name__)
                print('Операция не выполнена:', type(error).__name__)
    except (EOFError, KeyboardInterrupt):
        print('\nСеанс завершён.')
    finally:
        try:
            session.statistics()
        except PolyVSPError:
            print('Кэш повреждён; используйте обновление базы.')
        session.client.close()
