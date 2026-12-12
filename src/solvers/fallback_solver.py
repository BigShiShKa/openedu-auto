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
from src.solvers.abstract_solver import AbstractSolver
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

    def __init__(self, solvers: list[AbstractSolver | Callable[[], AbstractSolver]]):
        if not solvers:
            raise ValueError('At least one reference solver is required')
        self.solvers = solvers
        self.stats = SessionStats()
        self.last_resolution: Resolution | None = None

    def resolve(self, question: Question) -> Resolution:
        self.stats.total += 1
        result = Resolution(question=question.text)
        reasons: list[str] = []
        ambiguous = False
        for index, candidate in enumerate(self.solvers):
            try:
                if not isinstance(candidate, AbstractSolver):
                    candidate = candidate()
                    self.solvers[index] = candidate
                if isinstance(candidate, PolyVSPSolver):
                    result = candidate.resolve(question)
                    if result.status == 'resolved':
                        if result.match.method == 'fuzzy':
                            self.stats.fuzzy += 1
                        else:
                            self.stats.exact += 1
                        break
                    reasons.append(result.reason)
                    if result.match.record is not None and not ambiguous:
                        self.stats.ambiguous += 1
                        ambiguous = True
                    continue
                before = request_count(candidate)
                try:
                    answer = candidate.solve(question)
                finally:
                    self.stats.llm_calls += request_count(candidate) - before
                if not answer or not answer[1]:
                    raise NoSolutionFoundError('Fallback returned an empty answer')
                result = result.model_copy(update={'status': 'resolved', 'source': type(candidate).__name__,
                                                  'composed': answer, 'answer': _answer_text(question, answer),
                                                  'reason': '; '.join(reasons)})
                self.stats.llm_answers += 1
                break
            except (NoSolutionFoundError, UnsupportedProblemType, ConfigError, OpenAIError, KeyError, ValueError, TypeError) as error:
                # Provider/SDK messages may contain keys or request headers.
                reasons.append(f'{type(candidate).__name__} unavailable ({type(error).__name__})')
        if result.status != 'resolved':
            result.reason = '; '.join(reasons) or 'No reference solver found an answer'
            if result.match.record is None:
                self.stats.not_found += 1
            elif not ambiguous:
                self.stats.ambiguous += 1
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
