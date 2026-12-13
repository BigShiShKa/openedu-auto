"""Desktop actions. Only Bridge is exposed to the bundled page."""

import base64
import hashlib
import json
import re
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from requests import RequestException

from errors import (
    GenericOpenEduError,
    NoSolutionFoundError,
    ReloginReceived,
    Unauthorized,
)
from src import config
from src.auth_providers.urfu import login_urfu
from src.automation.polyvsp_test_runner import (
    PolyVSPTestRunner,
    RunCancelled,
    TestRunReport,
    is_full,
    load_wrappers,
    parse_test_url,
)
from src.desktop.course_view import build_view_plan, publish_view_plan
from src.desktop.progress import restore_progress, update_test
from src.openedu.auth import cookiejar_to_dict, dict_to_cookiejar
from src.openedu.ids import CourseID
from src.openedu.local_api_storage import DummyApiStorage
from src.openedu.openedu import OpenEdu
from src.openedu.questions.choice import ChoiceQuestion
from src.openedu.questions.fill import FillQuestion
from src.openedu.questions.select import SelectQuestion
from src.providers.polyvsp.models import PolyVSPError
from src.providers.polyvsp.security import validate_source_url
from src.solvers.codex_solver import CodexSolver
from src.solvers.utils import extract_choice_from_id
from src.ui.polyvsp import ReferenceImageDescriber, ReferenceSession


class Notice(ValueError):
    pass


def course_id(url):
    u = urlsplit(url.strip())
    match = re.search(r"/course-v1:(\w+\+\w+\+\w+)(?:/|$)", unquote(u.path))
    if (
        u.scheme != "https"
        or u.netloc not in ("apps.openedu.ru", "courses.openedu.ru", "openedu.ru")
        or not match
    ):
        raise Notice(
            "Откройте курс в OpenEdu и скопируйте ссылку с course-v1 из адресной строки."
        )
    return CourseID.parse(match[1])


def selected_urls(cid, urls):
    result = {}
    for url in urls:
        try:
            course, seq, vert = parse_test_url(url.strip())
        except ValueError:
            raise Notice(
                "Нужна полная ссылка на страницу теста в apps.openedu.ru."
            ) from None
        if str(course) != str(cid):
            raise Notice("Этот тест относится к другому курсу.")
        result[str(vert)] = (
            f"https://apps.openedu.ru/learning/course/course-v1:{course}/{seq}/{vert}"
        )
    return list(result.values())


def is_trainer(title):
    # The course marks both the reading and the actual activity as ungraded HTML.
    return bool(
        re.match(
            r"^\s*(?:\d+[.)]?\s*)?(?:диалоговый\s+)?(?:онлайн[\s‐‑–—-]*)?тренаж[её]р\b",
            title,
            re.IGNORECASE,
        )
    )


def discover(app, cid, update=lambda _: None):
    course = app._api.course_info(cid)
    tests = {}
    skipped = 0
    for i, chapter in enumerate(course.chapters, 1):
        for seq in chapter.sequentials:
            update(f"Раздел {i} из {len(course.chapters)} · {chapter.name}")
            try:
                data = app._api.get_sequential_block(cid, seq)
                if (
                    (data.get("gated_content") or {}).get("gated")
                    or data.get("gated_sequence_paywall")
                    or data.get("is_hidden_after_due")
                    or data.get("is_proctored")
                ):
                    skipped += 1
                    continue
                for item in app.parser.parse_sequential_block_(data):
                    trainer = is_trainer(item.title)
                    if item.type != "problem" and not item.graded and not trainer:
                        continue
                    url = f"https://apps.openedu.ru/learning/course/course-v1:{cid}/{seq}/{item.id}"
                    selected_urls(cid, [url])
                    tests[str(item.id)] = {
                        "url": url,
                        "title": item.title,
                        "chapter": chapter.name,
                        "visited": item.complete,
                        "trainer": trainer,
                    }
            except (RequestException, GenericOpenEduError, KeyError, ValueError):
                skipped += 1
    return {
        "id": str(cid),
        "name": course.name,
        "org": cid.org,
        "tests": list(tests.values()),
        "skipped": skipped,
    }


def write_private(path, data):
    import win32crypt

    blob = win32crypt.CryptProtectData(
        json.dumps(data).encode(), "OpenEdu Auto", None, None, None, 1
    )
    temp = path.with_suffix(".tmp")
    temp.write_bytes(blob)
    temp.replace(path)


def read_private(path):
    import win32crypt

    return json.loads(
        win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1]
    )


def describe(p):
    return {
        "status": p.status,
        "reason": p.reason,
        "score": p.score,
        "total": p.total,
        "questions": [
            {
                "text": r.question,
                "answer": r.answer if r.status == "resolved" else [],
                "source": r.source,
                "reason": r.reason,
            }
            for r in p.resolutions
        ],
    }


class Interrupted(RunCancelled):
    pass


class Service:
    def __init__(self):
        self.root = Path(config.userdata_dir) / "desktop"
        self.root.mkdir(exist_ok=True, parents=True)
        self.session = self.root / "session.bin"
        self.user = ""
        self.state = {}
        self.progress = {}
        self.lock = threading.Lock()
        self.condition = threading.Condition()
        self._pictures = []
        self._draft_pending = False
        self._draft_problem = None
        self._draft_stats = None
        self._view_plan = None
        self.answer = None
        self.cancelled = False
        self.paused = False
        self.app = None

    def _connect(self, user, jar=None, login=None):
        app = OpenEdu(ReferenceImageDescriber(), storage=DummyApiStorage())
        api = app._api
        original = api.session.send

        def bounded(request, **kw):
            kw["timeout"] = kw.get("timeout") or 25
            return original(request, **kw)

        api.session.send = bounded
        if jar is not None:
            api.session.cookies = dict_to_cookiejar(jar)
        if login:
            api.session.cookies.clear()
            provider, username, password = login
            if provider == "УрФУ":
                login_urfu(api.session, username, password)
            else:
                api.auth.login(username, password)
        if not app.has_login_data:
            raise Unauthorized()
        api.auth.refresh()
        if api.status().get("auth") not in (True, 1, "1"):
            raise Unauthorized()
        api.refreshed = True
        profile = self.root / (hashlib.sha256(user.encode()).hexdigest() + ".bin")
        state = (
            read_private(profile)
            if profile.exists()
            else {"courses": [], "history": [], "codex": False}
        )
        restore_progress(state)
        self.app, self.user, self.profile, self.state = app, user, profile, state
        self._view_plan = None
        self._save()
        (self.root / "signed-out").touch()

    def _save(self):
        if self.user:
            write_private(self.profile, self.state)
            write_private(
                self.session,
                {
                    "user": self.user,
                    "jar": cookiejar_to_dict(self.app._api.session.cookies),
                },
            )

    def _clear(self):
        self.user = ""
        self.state = {}
        self._view_plan = None
        if self.app:
            self.app._api.session.close()
        self.app = None
        self.session.unlink(missing_ok=True)

    def _checkpoint(self, label):
        with self.condition:
            self.progress["step"] = label
            self.condition.wait_for(lambda: self.cancelled or not self.paused)
            if self.cancelled:
                raise Interrupted()

    def _wait_for_review(self, kind, payload):
        with self.condition:
            self.answer = None
            self.progress["ticket"] = uuid.uuid4().hex
            self.progress[kind] = payload
            self.condition.wait_for(
                lambda: (self.cancelled or self.answer is not None) and not self._draft_pending
            )
            self.progress.pop(kind, None)
            self.progress.pop("ticket", None)
            if self.cancelled:
                raise Interrupted()
            return self.answer

    def _confirm(self, ready):
        self.progress["editable"] = all(
            isinstance(q, (ChoiceQuestion, SelectQuestion, FillQuestion))
            for p in ready
            for q in p.questions
        )
        action = self._wait_for_review("review", [describe(p) for p in ready])
        if action == "edit":
            for problem in ready:
                problem.status = "unresolved"
                problem.answers = {}
                problem.reason = "Выбрана ручная проверка."
        return action is True

    def _manual(self, number, problem, *, stats=None):
        fields = []
        for q, r in zip(problem.questions, problem.resolutions, strict=True):
            options = []
            kind = "text"
            ids = []
            if isinstance(q, ChoiceQuestion):
                options = q.options
                ids = [extract_choice_from_id(oid)[1] for oid in q.ids]
                kind = "checkbox" if q.multiple else "radio"
            elif isinstance(q, SelectQuestion):
                options = [text for text, _ in q.options]
                ids = [oid for _, oid in q.options]
                kind = "radio"
            # Never preselect an unverified suggestion.
            selected = []
            if r.status == "resolved" and r.composed is not None:
                value = r.composed[1]
                values = value if isinstance(value, list) else [value]
                selected = (
                    values
                    if kind == "text"
                    else [i for i, oid in enumerate(ids) if oid in values]
                )
            fields.append(
                {
                    "text": q.text,
                    "kind": kind,
                    "options": options,
                    "selected": selected,
                    "hint": r.answer if r.match.method == "manual_candidate" else [],
                    "reason": r.reason,
                    "images": bool(q.image_paths),
                }
            )
        self._pictures = [q.image_paths for q in problem.questions]
        self._draft_problem, self._draft_stats = problem, stats
        try:
            response = self._wait_for_review(
                "manual",
                {
                    "number": number,
                    "fields": fields,
                    "reason": problem.reason,
                    "rejected": problem.rejected_fill,
                    "table_headers": problem.table_headers,
                    "table_prompt": problem.table_prompt,
                },
            )
        finally:
            self._draft_problem = self._draft_stats = None
        return response if isinstance(response, list) else None

    def _queue(self, c, params, session):
        urls = selected_urls(c["id"], params["urls"])
        tests = {
            t["url"]: t
            for t in c["tests"]
            if not t.get("trainer") and not is_trainer(t["title"])
        }
        mode = params["mode"]
        if (
            not urls
            or any(u not in tests for u in urls)
            or mode not in ("preview", "codex", "auto", "all")
        ):
            raise Notice("Проверьте режим и список выбранных тестов.")
        if mode == "codex" and not self.state["codex"]:
            raise Notice("Включите Codex или выберите другой режим.")
        solver = session.load()
        results = []
        self.progress.update(count=len(urls), results=results)
        for i, url in enumerate(urls, 1):
            t = tests[url]
            self.progress.update(index=i, title=t["title"])
            self._checkpoint("Проверка доступа")
            self.app._api.refreshed = False
            runner = PolyVSPTestRunner(
                self.app,
                solver,
                submit=mode != "preview",
                review=mode,
                confirm=self._confirm,
                manual=lambda number, problem: self._manual(number, problem, stats=solver.stats),
                checkpoint=self._checkpoint,
            )
            before = solver.stats.llm_calls
            entry = {
                "course": c["name"],
                "url": url,
                "chapter": t.get("chapter", ""),
                "title": t["title"],
                "date": time.strftime("%d.%m.%Y %H:%M"),
                "mode": mode,
                "status": "interrupted",
                "problems": [],
                "calls": 0,
                "reason": "",
            }
            self.state["history"].insert(0, entry)
            update_test(t, entry)
            self._save()
            try:
                report = runner.run(url)
                entry.update(
                    status=report.status,
                    reason=report.reason,
                    problems=[describe(p) for p in report.problems],
                )
                entry["total"] = len(report.initial_full)
                entry["remaining_full"] = sum(
                    report.initial_full[len(report.problems) :]
                )
            finally:
                update_test(t, entry)
                entry["calls"] = solver.stats.llm_calls - before
                results.append(entry)
                self._save()
            if report.status == "stopped":
                break
        return results

    def _scores(self, course):
        tests = [t for t in course["tests"] if not t.get("trainer")]
        for i, test in enumerate(tests, 1):
            self._checkpoint(f"Сверяем баллы · {i} из {len(tests)}")
            url = selected_urls(course["id"], [test["url"]])[0]
            report = TestRunReport(url)
            wrappers = load_wrappers(self.app, report)
            rows = []
            for wrapper in wrappers:
                if is_full(wrapper):
                    rows.append({"status": "submitted"})
                else:
                    rows.append({"status": "incomplete", "reason": ""})
            previous = test.get("progress", {})
            if wrappers and len(rows) == previous.get("total"):
                for issue in previous["issues"]:
                    n = issue["number"]
                    if n and rows[n - 1]["status"] == "incomplete":
                        rows[n - 1] = issue
            if (
                rows
                and (not previous or (previous.get("mode") == "scores" and not previous["issues"]))
                and not test.get("done")
                and not test.get("visited")
                and all(row["status"] == "incomplete" for row in rows)
                and all(w.get("data-attempts-used") in ("0", 0) for w in wrappers)
            ):
                for row in rows:
                    row["status"] = "untouched"
            update_test(
                test,
                {
                    "problems": rows,
                    "mode": "scores",
                    "status": report.status,
                    "reason": report.reason,
                    "date": time.strftime("%d.%m.%Y %H:%M"),
                },
            )
            self._save()

    def _action(self, action, p):
        if action == "boot":
            if self.session.exists():
                try:
                    saved = read_private(self.session)
                except Exception:  # noqa: BLE001 - handle invalid Windows protection keys
                    raise Notice(
                        "Не удалось открыть сессию Windows. Войдите заново."
                    ) from None
                self._connect(saved["user"], saved["jar"])
            elif (
                not (self.root / "signed-out").exists()
                and Path(config.cookies_fn).exists()
            ):
                self._connect("Сессия консоли")
            if self.session.exists() or Path(config.cookies_fn).exists():
                (self.root / "signed-out").touch()
            return
        if action == "login":
            name = p["name"].strip()
            if (
                not name
                or not p["password"]
                or p["provider"] not in ("OpenEdu", "УрФУ")
            ):
                raise Notice("Введите логин и пароль.")
            self._connect(
                p["provider"] + " · " + name, login=(p["provider"], name, p["password"])
            )
            return
        if action == "logout":
            (self.root / "signed-out").touch()
            self._clear()
            return
        if not self.user:
            raise Unauthorized()
        courses = self.state["courses"]
        if action == "pref":
            self.state["codex"] = p["codex"] is True
            return
        c = next((x for x in courses if x["id"] == p.get("id")), None)
        if action == "scan":
            cid = course_id(p["url"])
            c = next((x for x in courses if x["id"] == str(cid)), None)
            new = discover(self.app, cid, self._checkpoint)
            new["base"] = (
                c["base"]
                if c
                else (
                    config.get_polyvsp_settings().course_url
                    if cid.course_id == "RUSHIS2"
                    else ""
                )
            )
            if c:
                old = {t["url"]: t for t in c["tests"]}
                for t in new["tests"]:
                    previous = old.pop(t["url"], {})
                    t["done"] = not t["trainer"] and previous.get("done", False)
                    if not t["trainer"] and "progress" in previous:
                        t["progress"] = previous["progress"]
                new["tests"].extend(t for t in old.values() if t.get("manual"))
                courses[courses.index(c)] = new
            else:
                courses.append(new)
            restore_progress(self.state)
            return new["id"]
        if action == "scores" and c:
            self._scores(c)
            return c["id"]
        if action == "view_plan" and c:
            self._view_plan = None
            cid = CourseID.parse(c["id"])
            sections, unavailable = build_view_plan(self.app, cid, self._checkpoint)
            self._view_plan = (cid, sections)
            return {"sections": [section.summary() for section in sections], "unavailable": unavailable}
        if action == "view_publish" and c:
            if config.config.get("restrict-actions"):
                raise Notice("Отправка отметок отключена в конфигурации OpenEdu Auto.")
            plan = self._view_plan
            indices = p.get("sections")
            if not plan or str(plan[0]) != c["id"] or not isinstance(indices, list) or not indices:
                raise Notice("Выберите разделы из списка материалов курса.")
            cid, sections = plan
            if any(type(i) is not int or not 0 <= i < len(sections) for i in indices):
                raise Notice("Некорректный выбор разделов.")
            self._view_plan = None
            selected = [sections[i] for i in sorted(set(indices))]
            self.progress["publishing_views"] = True
            return publish_view_plan(self.app, cid, selected, self._checkpoint)
        if action in ("open_trainer", "open_test") and c:
            url = selected_urls(c["id"], [p["url"]])[0]
            if not any(
                t["url"] == url and bool(t.get("trainer")) == (action == "open_trainer")
                for t in c["tests"]
            ):
                raise Notice("Задание не найдено в выбранном курсе.")
            if not webbrowser.open_new_tab(url):
                raise Notice("Не удалось открыть браузер.")
            return
        if action == "manual" and c:
            url = selected_urls(c["id"], [p["url"]])[0]
            if any(t["url"].split("/")[-1] == url.split("/")[-1] for t in c["tests"]):
                raise Notice("Этот тест уже есть в курсе.")
            cid, seq, vert = parse_test_url(url)
            data = self.app._api.get_sequential_block(cid, seq)
            item = next(
                (
                    t
                    for t in self.app.parser.parse_sequential_block_(data)
                    if t.id == vert
                ),
                None,
            )
            if (
                not item
                or (data.get("gated_content") or {}).get("gated")
                or data.get("gated_sequence_paywall")
                or data.get("is_hidden_after_due")
            ):
                raise Notice("Тест недоступен для этого аккаунта.")
            c["tests"].append(
                {
                    "url": url,
                    "title": item.title,
                    "chapter": "Добавлено вручную",
                    "manual": True,
                    "trainer": is_trainer(item.title),
                }
            )
            return
        if action == "remove" and c:
            courses.remove(c)
            return
        if action == "catalog":
            session = ReferenceSession(config.get_polyvsp_settings())
            try:
                return [d.model_dump() for d in session.repository.catalog()]
            finally:
                session.client.close()
        try:
            base = validate_source_url(p["base"].strip())
        except ValueError:
            raise Notice(
                "Укажите ссылку на дисциплину POLYVSP, например https://polyvsp.ru/istrus2/"
            ) from None
        settings = config.get_polyvsp_settings().model_copy(
            update={
                "course_url": base,
                "fallback_llm": action == "run" and p.get("codex") is True,
            }
        )
        session = ReferenceSession(settings)
        try:
            if action == "run" and c:
                self.state["codex"] = settings.fallback_llm
                c["base"] = base
                return self._queue(c, p, session)
            if action == "refresh":
                session.load(force=True)
                if c:
                    c["base"] = base
                return {
                    "count": len(session.data.records),
                    "title": session.data.title,
                    "stale": session.data.stale,
                }
            if action == "lookup":
                solver = session.load()
                r = solver.resolve(FillQuestion(id="reference", text=p["text"].strip()))
                if not r.match.record:
                    return []
                return [
                    {
                        "text": row.question,
                        "answers": row.answers,
                        "conflict": row.conflicting,
                        "similarity": r.match.similarity,
                    }
                    for row in session.data.records
                    if row.normalized_question == r.match.record.normalized_question
                ]
            raise Notice("Неизвестная операция.")
        finally:
            session.client.close()


class Bridge:
    def __init__(self, service):
        self._s = service

    def poll(self):
        s = self._s
        with s.condition:
            return {**s.progress, "paused": s.paused, "cancelled": s.cancelled}

    def suggest(self, ticket):
        s = self._s
        with s.condition:
            problem = s._draft_problem
            if (
                problem is None or s.cancelled or s.answer is not None
                or not s.progress.get("manual") or s.progress.get("ticket") != ticket
            ):
                return {"error": "Окно проверки уже закрыто."}
            if s._draft_pending:
                return {"error": "Codex уже готовит черновик."}
            fields = s.progress["manual"]["fields"]
            s._draft_pending = True
        model = None
        try:
            model = CodexSolver()
            entries = []
            for question, resolution in zip(problem.questions, problem.resolutions, strict=True):
                record = resolution.match.record
                references = [{"question": record.question, "answer": record.raw_answer}] if record else []
                entries.append((question, references))
            prompt = (problem.table_prompt or "Сопоставьте отдельные пункты задания с вариантами.")
            if problem.table_headers:
                prompt += "\nСтолбцы: " + " | ".join(problem.table_headers)
            items = model.batch(entries, group_prompt=prompt if len(entries) > 1 else None)
            drafts = []
            for (question, _), field, item in zip(entries, fields, items, strict=True):
                value = None
                if item and item.status == "resolved":
                    try:
                        model.compose_response(question, item)
                    except (NoSolutionFoundError, ValueError):
                        pass
                    else:
                        if field["kind"] == "text":
                            value = item.answers[0].strip()
                        else:
                            value = [field["options"].index(answer) for answer in item.answers]
                drafts.append({"value": value, "reason": item.reason if item else ""})
            return {"drafts": drafts}
        except (NoSolutionFoundError, OSError, ValueError):
            return {"error": "Codex не вернул черновик. Проверьте вход в Codex и доступный лимит."}
        finally:
            with s.condition:
                if model is not None and s._draft_stats is not None:
                    s._draft_stats.llm_calls += model.request_count
                s._draft_pending = False
                s.condition.notify_all()

    def pictures(self, ticket, field):
        s = self._s
        with s.condition:
            if (
                not s.progress.get("manual")
                or s.progress.get("ticket") != ticket
                or type(field) is not int
                or not 0 <= field < len(s._pictures)
            ):
                return []
            paths = s._pictures[field]
        images = []
        for path in paths:
            image = Path(path).resolve()
            if image.parent != (Path(config.userdata_dir) / "codex_images").resolve():
                continue
            mime = {".png": "png", ".jpg": "jpeg", ".webp": "webp"}.get(image.suffix)
            if mime and image.is_file() and image.stat().st_size <= 2 * 1024 * 1024:
                images.append(
                    f"data:image/{mime};base64,"
                    + base64.b64encode(image.read_bytes()).decode()
                )
        return images

    def control(self, cmd, ticket=None, values=None):
        s = self._s
        with s.condition:
            if cmd == "stop":
                s.cancelled = True
            elif (
                cmd in ("yes", "no", "edit")
                and s.progress.get("review")
                and ticket == s.progress.get("ticket")
                and s.answer is None
            ):
                s.answer = "edit" if cmd == "edit" else cmd == "yes"
            elif (
                cmd in ("manual", "no")
                and s.progress.get("manual")
                and ticket == s.progress.get("ticket")
                and s.answer is None
            ):
                s.answer = (
                    values if cmd == "manual" and isinstance(values, list) else False
                )
            elif cmd in ("pause", "resume"):
                s.paused = cmd == "pause"
            s.condition.notify_all()

    def call(self, action, params):
        s = self._s
        if not s.lock.acquire(False):
            return {"error": "Дождитесь завершения операции."}
        s.progress = {"step": "Подготовка"}
        s.cancelled = s.paused = False
        result = {}
        try:
            result["value"] = s._action(action, params)
            s._save()
        except Interrupted:
            result["error"] = (
                "Поиск материалов остановлен."
                if action == "view_plan"
                else "Задача остановлена. Уже отправленные ответы сохранены в OpenEdu."
            )
        except (Unauthorized, ReloginReceived, AssertionError):
            s._clear()
            result["error"] = "Войдите заново. Проверьте способ входа, логин и пароль."
        except Notice as e:
            result["error"] = str(e)
        except (RequestException, GenericOpenEduError):
            result["error"] = (
                "Проверьте сеть и доступ к курсу. Перед повтором сверьте баллы в OpenEdu."
            )
        except PolyVSPError:
            result["error"] = (
                "Не удалось загрузить базу POLYVSP. Проверьте дисциплину и подключение."
            )
        except UnicodeError:
            result["error"] = (
                "Ошибка кодировки текста. Перезапустите актуальную версию приложения."
            )
        except ValueError:
            result["error"] = {
                "login": "Не удалось выполнить вход. Проверьте способ авторизации.",
                "run": "Не удалось обработать данные задания. Проверьте историю перед повтором.",
                "scan": "Не удалось прочитать структуру курса OpenEdu.",
            }.get(action, "Не удалось обработать данные. Проверьте параметры операции.")
        except Exception as e:  # noqa: BLE001 - redact exceptions at UI boundary
            result["error"] = (
                f"Операция прервана ({type(e).__name__}). Проверьте подключение и состояние аккаунта."
            )
        finally:
            result.update(user=s.user, state=s.state)
            s.progress = {}
            s.lock.release()
        return result
