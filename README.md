# openedu-auto

Форк с **POLYVSP: справочником и самопроверкой**. Оригинальный проект:
[usiqwerty/openedu-auto](https://github.com/usiqwerty/openedu-auto), автор — usiqwerty.
Лицензия GPL-3.0 и исходная история сохранены.

Новый режим загружает базу дисциплины целиком, хранит проверяемый JSON-кэш,
ищет точные и нечёткие совпадения и при необходимости использует существующий
LLM/ConsensusSolver. Неоднозначные ответы получают статус `unresolved`.
POLYVSP и резервный LLM в этом режиме **не отправляют ответы в OpenEdu**.
Прежние пункты меню и решатели доступны отдельно.

Добавлен **автоответ на одну страницу OpenEdu по ссылке**: просмотр результатов
по умолчанию, отправка полных ответов через явный флаг `--submit`. В справочном
меню это пункт **11 «Тест OpenEdu по ссылке»**, в основном меню — пункт 8.
Резервный LLM для запуска по ссылке включается отдельно: `--llm-fallback`.

## Установка и запуск справочника

Требуется Python 3.12 или новее (проверено на Python 3.13).

```powershell
git clone https://github.com/BigShiShKa/openedu-auto.git
cd openedu-auto
git switch feature/polyvsp-integration
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python main.py --polyvsp
```

Этот запуск не требует учётной записи OpenEdu. В обычном `python main.py`
сохранены прежние пункты 1–6 и добавлены пункты 7 «POLYVSP» и 8 «Тест по ссылке».

## Автоответ по ссылке на тест

Из справочника: пункт **11**, вставить ссылку, выбрать **2 — автоотправка**,
затем `n` для работы только с POLYVSP. Вход в OpenEdu потребуется при отсутствии
сохранённой сессии; пароль вводится скрыто в терминале.

Или через PowerShell (пример для «Истории России. Часть 2»):

```powershell
$testUrl = 'https://apps.openedu.ru/learning/course/course-v1:spbstu+RUSHIS2+fall_2026/block-v1:spbstu+RUSHIS2+fall_2026+type@sequential+block@455169075d4946649f4e2bab89e8854f/block-v1:spbstu+RUSHIS2+fall_2026+type@vertical+block@94a079896b254d099e840eacfdaa034f'
.\.venv\Scripts\python main.py --polyvsp-url $testUrl
.\.venv\Scripts\python main.py --polyvsp-url $testUrl --submit
```

Первая команда показывает ответы, вторая отправляет подготовленные задания.
Отправка выполняется один раз на задание, только если сопоставлены все его поля.
Неоднозначные, неподдерживаемые, закрытые и полностью решённые задания пропускаются.
После неполного балла или неопределённого результата отправки запуск останавливается.
После успешной отправки обновите страницу теста в браузере.

Для резерва LLM добавьте `--llm-fallback` после настройки ключа и модели.
Без этого флага запуск по ссылке использует только POLYVSP независимо от настройки
резерва справочника. Подробности и ограничения — в [руководстве](docs/user/polyvsp.md).

В `userdata/config.json` можно добавить:

```json
{
  "polyvsp-enabled": true,
  "polyvsp-course-url": "https://polyvsp.ru/istrus2/",
  "polyvsp-cache-ttl-hours": 168,
  "polyvsp-match-threshold": 95,
  "polyvsp-review-threshold": 85,
  "polyvsp-match-margin": 3,
  "polyvsp-fallback-llm": false,
  "polyvsp-review-only": true
}
```

Без новых параметров старый режим работает как прежде. При отсутствии настроек
POLYVSP выключен; вход в справочное меню включает его. Резервный LLM по умолчанию
разрешён, но создаётся только при отсутствии однозначного результата и требует
отдельного API-ключа. Для полностью локального поиска выключите резервный LLM.

Выберите дисциплину из каталога или введите её HTTPS URL на `polyvsp.ru`,
обновите базу и используйте «Найти ответ» / «Самопроверка». Для выбора вариантов
введите их текст через `|`; номера вариантов источника не используются.
Можно проверить локально сохранённую HTML-страницу OpenEdu через пункт 9.

[Подробная настройка, архитектура, ограничения и примеры](docs/user/polyvsp.md).
[Технический план](docs/superpowers/plans/2026-12-12-polyvsp-integration.md).
[Отчёт о реализации и проверках](docs/polyvsp-report.md).

## Проверки

```powershell
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\ruff check .
.\.venv\Scripts\python -m mypy
```

Тесты используют локальные фикстуры и mock HTTP; аккаунт, API-ключ и подключение
к POLYVSP не нужны. В отчёте отдельно указаны унаследованные замечания Ruff/mypy.

---

Ниже — описание возможностей оригинального проекта.
Автоматический решатель тестов для OpenEdu

Тестировалось на Python 3.12

## Возможности
- Автоматическое решение через нейросеть
- Автоматическое решение с ответами из файла
- Сохранение ответов уже решённого курса в файл
- Авторизация через почту и через университет (УрФУ)

## Поддерживаемые типы заданий
- Одиночный и множественный выбор
- Поле ввода текста
- Выпадающий список
- Таблицы
- Кроссворд

## Инструкция
[Инструкция для пользователей](docs/user/guide.md)

[Документация для разрабов](docs/dev.md)

## Быстрый старт
```shell
git clone https://github.com/usiqwerty/openedu-auto.git -b master
cd openedu-auto
pip install -r requirements.txt
python main.py
```
