"""Ordered, lazy reference solvers. Unresolved data never becomes a random option."""

import json
import logging
from collections.abc import Callable

from openai import OpenAIError

from errors import ConfigError, NoSolutionFoundError, UnsupportedProblemType
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.match.abstract_match import AbstractMatchQuestion
from src.openedu.questions.question import Question
from src.openedu.questions.select import SelectQuestion
from src.providers.polyvsp.models import Resolution, SessionStats
from src.providers.polyvsp.normalization import normalize
from src.solvers.abstract_solver import AbstractSolver
from src.solvers.codex_solver import CodexResponse, CodexSolver
from src.solvers.polyvsp_solver import PolyVSPSolver
from src.solvers.utils import extract_choice_from_id

logger = logging.getLogger(__name__)


def request_count(solver: AbstractSolver) -> int:
    return int(getattr(solver, 'request_count', 0)) + sum(request_count(s) for s in getattr(solver, 'solvers', []) if isinstance(s, AbstractSolver))


def _answer_text(question: Question, composed: tuple[str, str | list[str]]) -> list[str]:
    value = composed[1]
    values = value if isinstance(value, list) else [value]
    if isinstance(question, ChoiceQuestion):
        options = {extract_choice_from_id(oid)[1]: text for text, oid in zip(question.options, question.ids)}
        return [options.get(v, v) for v in values]
    if isinstance(question, SelectQuestion):
        options = {oid: text for text, oid in question.options}
        return [options.get(v, v) for v in values]
    if isinstance(question, AbstractMatchQuestion) and isinstance(value, str):
        try:
            table = json.loads(value)['answer']
            options = {oid: text for text, oid in question.options}
            return [f'{cell}: {", ".join(options.get(v, v) for v in answers)}' for cell, answers in table.items()]
        except (ValueError, KeyError, TypeError, AttributeError):
            return values
    return values


class FallbackSolver(AbstractSolver):
    review_only = True

    def __init__(self, solvers: list[AbstractSolver | Callable[[], AbstractSolver]], *, supports_images: bool = False):
        if not solvers:
            raise ValueError('At least one reference solver is required')
        self.solvers = solvers
        self.supports_images = supports_images
        self.stats = SessionStats()
        self.last_resolution: Resolution | None = None

    def _provider(self, index: int) -> AbstractSolver:
        provider = self.solvers[index]
        if not isinstance(provider, AbstractSolver):
            provider = provider()
            self.solvers[index] = provider
        return provider

    def resolve_primary(self, question: Question) -> Resolution:
        self.stats.total += 1
        primary = self.solvers[0]
        result = primary.resolve(question) if isinstance(primary, PolyVSPSolver) else Resolution(question=question.text)
        if result.status == 'resolved':
            self._count_match(result)
        elif result.match.record:
            self.stats.ambiguous += 1
        else:
            self.stats.not_found += 1
        self.last_resolution = result
        return result

    def _count_match(self, result: Resolution) -> None:
        if result.match.method == 'fuzzy':
            self.stats.fuzzy += 1
        else:
            self.stats.exact += 1

    def _references(self, result: Resolution) -> list[dict]:
        primary = self.solvers[0]
        record = result.match.record
        if not isinstance(primary, PolyVSPSolver) or record is None:
            return []
        rows = [r for r in primary.data.records if r.normalized_question == record.normalized_question]
        return [{'question': r.question, 'answer': r.raw_answer, 'conflicting': r.conflicting,
                     'similarity': result.match.similarity, 'method': result.match.method} for r in rows[:5]]

    def _ocr_lookup(self, question: Question, item: CodexResponse) -> Resolution | None:
        primary = self.solvers[0]
        if not question.image_paths or not item.ocr_question.strip() or not isinstance(primary, PolyVSPSolver):
            return None
        derived = question.model_copy(update={'text': item.ocr_question, 'image_paths': []})
        if isinstance(derived, (ChoiceQuestion, SelectQuestion)) and item.ocr_options:
            multiple = isinstance(derived, ChoiceQuestion) and derived.multiple is True
            options = derived.options if isinstance(derived, ChoiceQuestion) else [t for t, _ in derived.options]
            if item.ocr_multiple != multiple or len(options) != len(item.ocr_options):
                return None
            mapped = []
            for option in options:
                key = normalize(option)
                matches = [o.text for o in item.ocr_options if key and key in (normalize(o.label), normalize(o.text))]
                if len(matches) != 1 or not matches[0].strip():
                    return None
                mapped.append(matches[0])
            if len(set(map(normalize, mapped))) != len(options):
                return None
            if isinstance(derived, ChoiceQuestion):
                derived.options = mapped
            else:
                derived.options = [(text, oid) for text, (_, oid) in zip(mapped, derived.options)]
        result = primary.resolve(derived)
        if result.status == 'resolved':
            result.reason = 'POLYVSP по тексту, распознанному Codex на изображении'
            self._count_match(result)
            return result
        return None

    def resolve_remaining(self, entries: list[tuple[Question, Resolution]]) -> list[Resolution]:
        results = [result for _, result in entries]
        start = 1 if isinstance(self.solvers[0], PolyVSPSolver) else 0
        for index in range(start, len(self.solvers)):
            pending = [i for i, result in enumerate(results) if result.status != 'resolved' and result.match.method != 'manual_candidate']
            if not pending:
                break
            try:
                candidate = self._provider(index)
                before = request_count(candidate)
                if isinstance(candidate, CodexSolver):
                    try:
                        items = candidate.batch([(entries[i][0], self._references(results[i])) for i in pending])
                    finally:
                        self.stats.llm_calls += request_count(candidate) - before
            except (ConfigError, OpenAIError, NoSolutionFoundError, ValueError, OSError) as error:
                for i in pending:
                    detail = str(error) if isinstance(error, NoSolutionFoundError) else type(error).__name__
                    results[i].reason += f' / LLM unavailable ({detail})'
                continue
            for pos, i in enumerate(pending):
                question, result = entries[i]
                rationale = ''
                try:
                    if isinstance(candidate, CodexSolver):
                        item = items[pos]
                        if item is None:
                            raise NoSolutionFoundError('Missing batch item')
                        lookup = self._ocr_lookup(question, item)
                        if lookup:
                            results[i] = lookup
                            continue
                        rationale = item.reason
                        answer = candidate.compose_response(question, item)
                    else:
                        before = request_count(candidate)
                        try:
                            answer = candidate.solve(question)
                        finally:
                            self.stats.llm_calls += request_count(candidate) - before
                    if not answer or not answer[1]:
                        raise NoSolutionFoundError('Empty answer')
                    results[i] = result.model_copy(update={
                        'status': 'resolved', 'source': type(candidate).__name__, 'composed': answer,
                        'answer': _answer_text(question, answer), 'reason': '; '.join(filter(None, [result.reason, rationale]))})
                    self.stats.llm_answers += 1
                except (NoSolutionFoundError, UnsupportedProblemType, ConfigError, OpenAIError,
                        KeyError, ValueError, TypeError, IndexError) as error:
                    result.reason += f' / {type(candidate).__name__} unavailable ({type(error).__name__}) {rationale}'
        return results

    def resolve(self, question: Question) -> Resolution:
        result = self.resolve_primary(question)
        if result.status != 'resolved':
            result = self.resolve_remaining([(question, result)])[0]
        self.last_resolution = result
        logger.info('Reference result: %s', result.model_dump_json())
        return result

    def solve(self, question: Question) -> tuple[str, str | list[str]]:
        result = self.resolve(question)
        if result.composed is None:
            raise NoSolutionFoundError(result.reason)
        return result.composed

    solve_choice = solve
    solve_select = solve
    solve_fill = solve
    solve_unified_match = solve
