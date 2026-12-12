from errors import ConfigError
from src import config
from src.providers.polyvsp.models import CourseData
from src.solvers.abstract_solver import AbstractSolver
from src.solvers.codex_solver import CodexSolver
from src.solvers.consensus import ConsensusSolver
from src.solvers.fallback_solver import FallbackSolver
from src.solvers.openai_solver import GenericOpenAISolver
from src.solvers.polyvsp_solver import PolyVSPSolver


def pick_solver_from_config() -> AbstractSolver:
    backend = config.config.get('llm-backend', 'openai')
    if backend == 'codex':
        return CodexSolver()
    if backend != 'openai':
        raise ConfigError('llm-backend must be openai or codex')
    solver: AbstractSolver
    consensus_models = config.config.get('consensus-models')
    if consensus_models:
        solver = ConsensusSolver([
            GenericOpenAISolver(model=consensus_model)
            for consensus_model in consensus_models
        ], negotiation="most-common")
    elif config.config.get('openai-model'):
        solver = GenericOpenAISolver()
    else:
        solver = GenericOpenAISolver(model='gpt-5-nano')
    return solver


def build_polyvsp_solver(data: CourseData, settings: config.PolyVSPSettings | None = None) -> FallbackSolver:
    settings = settings or config.get_polyvsp_settings()
    primary = PolyVSPSolver(data, threshold=settings.match_threshold,
                           review_threshold=settings.review_threshold, margin=settings.match_margin)
    # Keep the existing LLM/Consensus selection unchanged and construct it only
    # when POLYVSP cannot resolve a question and fallback is explicitly enabled.
    sources: list = [primary]
    if settings.fallback_llm:
        sources.append(pick_solver_from_config)
    return FallbackSolver(sources, supports_images=settings.fallback_llm and config.config.get('llm-backend') == 'codex')
