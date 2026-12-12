import argparse
import logging
import sys

from errors import GenericOpenEduError, ReloginReceived, Unauthorized
from src.automation.autosolver import OpenEduAutoSolver
from src.log import setup_logging
from src.ui.menu import menu_iteration, require_login
from src.ui.polyvsp import polyvsp_menu
from src.ui.polyvsp_auto import run_polyvsp_url
from tests.fakes import DummyDescriber, DummySolver

version_string = "openedu-auto v1.2 | POLYVSP 1.2.1"
setup_logging()
logger = logging.getLogger(__name__)
logger.debug(version_string)


def main():
    parser = argparse.ArgumentParser(description='OpenEdu automation and POLYVSP self-check')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--polyvsp', action='store_true', help='Standalone reference mode without OpenEdu login')
    modes.add_argument('--polyvsp-url', metavar='URL', help='Resolve one OpenEdu test page (preview by default)')
    parser.add_argument('--submit', action='store_true', help='Submit complete answers for --polyvsp-url')
    parser.add_argument('--llm-fallback', action='store_true', help='Enable LLM fallback for this --polyvsp-url run')
    args = parser.parse_args()
    if (args.submit or args.llm_fallback) and not args.polyvsp_url:
        parser.error('--submit and --llm-fallback require --polyvsp-url')
    print(version_string)
    if args.polyvsp:
        polyvsp_menu()
        return
    if args.polyvsp_url:
        try:
            report = run_polyvsp_url(args.polyvsp_url, submit=args.submit, llm_fallback=args.llm_fallback)
        except KeyboardInterrupt:
            print('\nЗапуск прерван. Отправка не повторяется автоматически.')
            sys.exit(130)
        if report is None or report.status != 'complete':
            sys.exit(1)
        return
    app = OpenEduAutoSolver(DummySolver(), DummyDescriber())
    try:
        require_login(app)
    except Unauthorized:
        print("Не удалось войти")
        sys.exit(1)
    while True:
        try:
            if menu_iteration(app):
                continue
        except GenericOpenEduError as e:
            print(e)
            return
        except Unauthorized as e:
            print(e)
            return
        except ReloginReceived:
            print("Сервер сбросил авторизацию")
            with app.cache_context:
                app.app.logout()
            print("Введите пароль заново")
            return
        break


if __name__ == "__main__":
    main()
