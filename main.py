import logging
import argparse

from src.automation.autosolver import OpenEduAutoSolver
from errors import Unauthorized, GenericOpenEduError, ReloginReceived
from src.log import setup_logging
from src.ui.menu import menu_iteration, require_login
from src.ui.polyvsp import polyvsp_menu
from tests.fakes import DummySolver, DummyDescriber

version_string = "openedu-auto v1.2"
setup_logging()
logging.debug(version_string)


def main():
    parser = argparse.ArgumentParser(description='OpenEdu automation and POLYVSP self-check')
    parser.add_argument('--polyvsp', action='store_true', help='Standalone reference mode without OpenEdu login')
    args = parser.parse_args()
    print(version_string)
    if args.polyvsp:
        polyvsp_menu()
        return
    app = OpenEduAutoSolver(DummySolver(), DummyDescriber())
    try:
        require_login(app)
    except Unauthorized:
        print("Не удалось войти")
        exit(1)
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
