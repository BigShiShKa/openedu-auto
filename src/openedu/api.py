import logging
import math
import time
import urllib.parse
from json import JSONDecodeError
from typing import Any

from requests import Session

from src import config
from errors import Unauthorized, GenericOpenEduError
from src.openedu.auth import OpenEduAuth
from src.openedu.course import Course, Chapter
from src.openedu.ids import CourseID, VerticalBlockID, BlockID, ProblemBlockID, SequentialBlockID
from src.openedu.local_api_storage import LocalApiStorage

referer_params = urllib.parse.urlencode({
    "show_title": 0,
    "show_bookmark_button": 0,
    "recheck_access": 1,
    "view": "student_view",
    "format": "Тест к практическому занятию"
}, quote_via=urllib.parse.quote)


def ensure_login(method):
    def wrapper(self, *args, **kwargs):
        if not self.refreshed:
            logging.debug("Refreshing login")
            self.auth.refresh()
            self.refreshed = True
            if not int(self.status()['auth']):
                raise Unauthorized('Auth is 0 after login refresh')
        return method(self, *args, **kwargs)
    return wrapper


class OpenEduAPI:
    api_storage: LocalApiStorage
    session: Session
    refreshed: bool

    def __init__(self, api_storage: LocalApiStorage):
        self.api_storage = api_storage
        self.auth = OpenEduAuth()
        self.session = self.auth.session
        self.refreshed = False
        self._html_fetched_at: dict[str, float] = {}

    @ensure_login
    def get_sequential_block(self, course_id: CourseID, block_id: SequentialBlockID):
        url = (f"https://courses.openedu.ru/api/courseware/sequence/"
               f"{block_id}")
        hdrs = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/113.0",
            "Referer": 'https://apps.openedu.ru/',
            "Origin": 'https://apps.openedu.ru',
            "USE-JWT-COOKIE": 'true',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-site',
            "Accept": "application/json, text/plain, */*"
        }

        r = self.session.get(url, headers=hdrs)
        if r.status_code == 401:
            self.auth.refresh()
            r = self.session.get(url, headers=hdrs)
            if r.status_code == 401:
                raise Unauthorized("Unauthorized even after refresh")
        r.raise_for_status()
        json_result = r.json()
        if 'developer_message' in json_result:
            raise GenericOpenEduError('sequence_unavailable', 'OpenEdu did not provide access to this sequence')
        return json_result

    @ensure_login
    def publish_completion(self, course_id: CourseID, html_block_id: BlockID):
        url = (f"https://courses.openedu.ru/courses/course-v1:{course_id}"
               f"/xblock/{html_block_id}"
               f"/handler/publish_completion")

        if html_block_id not in self.api_storage.solved:
            logging.debug(f"[COMPLETE] {url}")

            referer = f"https://courses.openedu.ru/xblock/{html_block_id}?show_title=0&show_bookmark_button=0&recheck_access=1&view=student_view"
            csrf = self.session.cookies.get('csrftoken', domain='courses.openedu.ru')
            if csrf is None:
                raise Exception("csrf not found")
            hdrs = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/113.0",
                'X-CSRFToken': csrf,
                "Referer": referer
            }
            if not config.config.get('restrict-actions'):
                logging.debug("[POST] publish completion")
                r = self.session.post(url, headers=hdrs, json={"completion": 1})
                try:
                    data = r.json()
                except JSONDecodeError as e:
                    logging.error(f"Could not decode JSON for publish completion response: {e}")
                    return  # remains not marked as complete

                if 'error' in data or (data['result'] != 'ok'):
                    logging.error(f"Completion was not okay: {data}")
                if r.status_code == 200:
                    logging.debug("Completion successful")
                else:
                    logging.error(f"Completion error: {r}")
        self.api_storage.mark_block_as_completed(html_block_id)

    @ensure_login
    def problem_check(self, course_id: CourseID, blk: ProblemBlockID, answers: dict[str, str | list[str]], *,
                      timeout: float | None = None, allow_redirects: bool = True):
        logging.info(f"Checking answer: {answers}")
        url = f"https://courses.openedu.ru/courses/course-v1:{course_id}/xblock/{blk}/handler/xmodule_handler/problem_check"

        cccc = self.session.cookies.get('csrftoken', domain='courses.openedu.ru')
        if cccc is None:
            raise Exception
        hdrs = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/113.0",
            'X-CSRFToken': cccc,
            "Referer": f"https://courses.openedu.ru/xblock/{blk}?" + referer_params,
            "Origin": "https://courses.openedu.ru"
        }

        if not config.config.get('restrict-actions'):
            print(f"[POST] {answers}")
            post_options: dict[str, Any] = {}
            if timeout is not None:
                post_options['timeout'] = timeout
            if not allow_redirects:
                post_options['allow_redirects'] = False
            r = self.session.post(url, headers=hdrs, data=answers, **post_options)
            if not allow_redirects and not 200 <= r.status_code < 300:
                raise GenericOpenEduError('submission_rejected', 'OpenEdu did not accept the answer request')
            logging.debug(f"Response status: {r.status_code}")
            r.raise_for_status()
            # Answer state in any cached vertical may now be stale.
            for cached_url in list(self.api_storage.cache):
                if cached_url.startswith('https://courses.openedu.ru/xblock/'):
                    del self.api_storage.cache[cached_url]
                    self._html_fetched_at.pop(cached_url, None)
            try:
                submission = r.json()
                if submission.get('error') or submission.get('success') is False:
                    raise GenericOpenEduError('submission_rejected', 'OpenEdu returned a submission error')
                current = submission['current_score']
                maxscore = submission['total_possible']
                print(f"{current}/{maxscore}")
            except KeyError as e:
                logging.warning(e)
                return 0, 0
            if (type(current) not in {int, float} or type(maxscore) not in {int, float}
                    or not math.isfinite(current) or not math.isfinite(maxscore)
                    or maxscore < 0 or not 0 <= current <= maxscore):
                raise GenericOpenEduError('invalid_score', 'OpenEdu returned an invalid score')
            if maxscore > 0 and current >= maxscore:
                self.api_storage.mark_block_as_completed(blk)
            return current, maxscore
        else:
            logging.debug(f"False answer check {answers}")
            return 0, 0

    @ensure_login
    def course_info(self, course_id: CourseID):
        headers = {
            "Origin": "https://apps.openedu.ru",
            "Referer": "https://apps.openedu.ru/",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site",
            "USE-JWT-COOKIE": "true",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:135.0) Gecko/20100101 Firefox/135.0"
        }
        r_meta = self.session.get(f'https://courses.openedu.ru/api/course_home/course_metadata/course-v1:{course_id}')
        meta_data = r_meta.json()
        if not meta_data['course_access']['has_access']:
            logging.critical(meta_data['course_access']['user_message'])
            if meta_data['course_access']['error_code'] == 'enrollment_required':
                raise GenericOpenEduError(meta_data['course_access']['error_code'], meta_data['course_access']['user_message'])
            raise Unauthorized(meta_data['course_access']['user_message'])
        r = self.session.get(f"https://courses.openedu.ru/api/course_home/outline/course-v1:{course_id}",
                             headers=headers)
        data = r.json()
        course_block = None
        blocks = data['course_blocks']['blocks']
        for blk in blocks.values():
            if blk['type'] == 'course':
                course_block = blk
                break
        if course_block is None:
            raise ValueError("Invalid course data")

        course_name = course_block['display_name']
        chapters = []
        for chapter_id in course_block['children']:
            chapter_name = blocks[chapter_id]['display_name']
            chapters.append(Chapter(name=chapter_name, sequentials=blocks[chapter_id]['children']))

        return Course(id=course_id, name=course_name, chapters=chapters)

    @ensure_login
    def get_vertical_html(self, blk: VerticalBlockID) -> str:
        logging.debug("Requesting xblock")
        url = f"https://courses.openedu.ru/xblock/{blk}"
        return self.get(url)

    @ensure_login
    def get(self, url, is_json=False):
        html_expired = not is_json and (
            url not in self._html_fetched_at or time.monotonic() - self._html_fetched_at[url] >= 300
        )
        if url not in self.api_storage.cache or html_expired:
            r = self.session.get(url)
            r.raise_for_status()
            if is_json:
                self.api_storage.cache[url] = r.json()
            else:
                self.api_storage.cache[url] = r.text
                self._html_fetched_at[url] = time.monotonic()
            self.api_storage.save()
        return self.api_storage.cache[url]

    def status(self):
        r = self.session.get("https://openedu.ru/auth/status?url=/")
        return r.json()
