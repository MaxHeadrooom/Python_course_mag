# school-lab

## Релиз 1.0 — быстрый запуск

Backend-вариант ЛР1–4. Нужны Python 3.12+ для генератора/демонстрации и Docker с Linux containers. Контейнер содержит установленный wheel версии 1.0.0, миграции и локальные анализаторы. При первой сборке нужен доступ к образам и PyPI; работающий baseline не обращается к внешней модели.

```powershell
python examples/setup_backend.py
docker compose --env-file data/local/backend.env -p school-lab-lr3 up --build -d --wait api
python examples/release_demo.py --output data/local/release_demo.json
```

Сохранено имя Compose-проекта из ЛР3, чтобы использовать прежний том PostgreSQL. `setup_backend.py` оставляет существующие секреты, а при первом запуске генерирует случайные токены, пароль и свободные порты в игнорируемом `data/local/`. `.env.example` описывает поля без действующих секретов. Compose передаёт секреты через окружение и монтирует auth.json только для чтения; они не входят в образ.

Сервисы: db → migrate → api. Миграция должна завершиться до API, health использует `/ready`, `/live` проверяет только живой HTTP-процесс. Внутри API один worker и ограниченный dispatcher; масштабирование несколькими экземплярами на одну схему не поддерживается. Процесс работает от uid 10001, файловая система API доступна только для чтения, временные файлы — в tmpfs.

URL берётся из `SCHOOL_LAB_API_PORT` в локальном env (для старой конфигурации — 8000). Swagger доступен по `/docs`. `release_demo.py` сам читает нужные локальные токены и не выводит их. Он проверяет сдачу с AI-декларацией, анализ, два ручных решения, повтор запроса, чтение студентом отчёта/обратной связи и отказы чужим пользователям.

Отчёт: [Word](docs/LR4_report.docx), [PDF](docs/LR4_report.pdf). [Схема, эксплуатация и границы](docs/RELEASE.md), [проверка одногруппником](docs/PEER_CHECK.md), [вклад ИИ](AI_USAGE.md).

### Ручное решение и доступ

TeacherDecision хранится отдельно от AnalysisReport: decision_id, report_id, teacher_id, outcome, rationale, created_at и явно опубликованный feedback. Outcome — no_issue, needs_clarification или policy_violation. Для последнего требуется непустое rationale. Teacher_id определяется токеном; score и AI-декларация не выставляют outcome автоматически.

| Маршрут | Кто и что получает |
|---|---|
| GET /reports/{id} | Student своего отчёта; teacher своего задания |
| POST /reports/{id}/decisions | Только teacher своего задания; 201 новая запись |
| GET /reports/{id}/decisions | Только teacher своего задания; полная история |
| GET /reports/{id}/feedback | Владелец/teacher; только опубликованные поля |

Внутреннее rationale и teacher_id не входят в StudentFeedback. Пустой feedback не заменяется внутренним текстом. Новое решение добавляется в историю. Опциональный UUID decision_id в POST позволяет безопасно повторить тот же запрос: 200 и прежняя запись; другая нагрузка под тем же id — 409. Без него каждый ручной POST создаёт новую запись. Чужой отчёт не раскрывается и возвращает 404; student не принимает решение и получает 403.

### Автоматические проверки релиза

```powershell
python -m pip install -e ".[dev]"
python benchmarks/check_lr4.py
docker compose --env-file data/local/backend.env -p school-lab-lr3 --profile checks build tests
docker compose --env-file data/local/backend.env -p school-lab-lr3 --profile checks run --rm tests
```

`check_lr4.py` использует настоящую PostgreSQL, запрещает пропуски, проверяет Alembic, все тесты, mypy strict, ruff, собирает dist/school_lab-1.0.0-py3-none-any.whl и повторяет тесты с ним вне исходного каталога. Версии Docker-зависимостей зафиксированы в requirements/, базовые образы — digest-ами. Workflow `.github/workflows/ci.yml` повторяет unit/integration и Compose-сценарий после отправки в GitHub; локальная проверка не выдаётся за уже выполненный GitHub Actions run.

Проверка отдельного стенда с новым томом и рестартом API:

```powershell
python examples/setup_backend.py --directory data/local/release-check
python benchmarks/check_release.py
```

Результаты: [Windows и wheel](docs/lr4/validation.json), [Linux Compose и перезапуск](docs/lr4/container_validation.json), [HTTP-сценарий](docs/lr4/release_demo.json). Проверка другим человеком пока ожидается; инструкция готова, пользователь передаст её одногруппнику. Его результат сохраняется отдельно и не подменяется автоматическими прогонами.

Остановка с сохранением данных: `docker compose --env-file data/local/backend.env -p school-lab-lr3 down`. Данные остаются в postgres_data. Известные ограничения: учебные токены вместо управления аккаунтами, один процесс API на схему, явный рестарт после конечного отказа БД, отсутствие sandbox для чужого кода. Анализ не является автоматическим вердиктом о нарушении.

---

Система онлайн-школы: приём сдач и анализаторы (ЛР 1), сходство и оценка качества (ЛР 2), PostgreSQL и HTTP API (ЛР 3), отказы и восстановление (ЛР 4, этап А).

**Траектория:** Backend · **Уровень:** основной + углубление Backend (сборка из конфигурации, проверка конфигурации до первого запроса) · **Этапы:** А и Б

Отчёт: [`docs/LR1_report.docx`](docs/LR1_report.docx) · использование ИИ: [`AI_USAGE.md`](AI_USAGE.md)

## Установка

Требуется Python 3.12+.

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1          # Windows PowerShell
# source .venv/bin/activate         # macOS / Linux
python -m pip install -e ".[dev]"
```

Проверка установки без `-e` в чистом окружении: `python -m pip install ".[dev]"` в новом venv, затем `python -m pytest`.

## Проверки

```bash
python -m pytest                    # тесты ЛР 1–3; PostgreSQL см. ниже
mypy src tests benchmarks           # статическая проверка типов (strict)
ruff check .                        # линтер
python benchmarks/run_benchmarks.py # замеры → docs/benchmark_results.json
```

## Пример использования

```python
from pathlib import Path

from school_lab.analyzers import AnalysisContext
from school_lab.app import build_application, load_assignment
from school_lab.importer import import_file

app = build_application()  # репозиторий, реестр анализаторов, сервисы
summary = import_file(Path("data/submissions.jsonl"), app.submission_service)
print(summary.to_dict())   # {"accepted": [...], "duplicate": [...], "errors": [...]}

context = AnalysisContext(load_assignment(Path("data/assignments.json")))
report = app.analysis_service.run("sub-001", "length", context)
print(report.findings[0].explanation)
```

Подключение нового анализатора — только регистрация, сервис не меняется:

```python
app.registry.register("declaration", DeclarationAnalyzer)
app.analysis_service.run("sub-001", "declaration", context)
```

## Устройство

```text
строка JSONL
   ↓  sources.py     JSONLSource / InMemorySource → SourceRecord(line_no, raw)
   ↓  parser.py      json.loads (строгий: без повторов ключей и NaN), проверка версии
   ↓  schemas.py     Pydantic DTO (strict, extra="forbid") → to_domain()
Submission (models.py, frozen dataclass)
   ↓  service.py     accept(): accepted / duplicate / conflict
Repository (repository.py, Protocol + in-memory)

AnalysisService.run(submission_id, analyzer_name, context)
   ↓  registry.py    AnalyzerRegistry.create(name)
   ↓  analyzers.py   analyzer.analyze(...) → validate_report(...)
AnalysisReport (findings + evidence по исходным строкам)
```

| Модуль | Ответственность |
|---|---|
| `models.py` | Доменные модели `Submission`, `AIDeclaration`, `Assignment`, `Evidence`, `Finding`, `AnalysisReport`: frozen dataclass, коллекции — кортежи |
| `errors.py` | `SubmissionError` с полями `code` / `field` / `message` и `to_dict()`; `AnalysisFailure` для ошибок анализа |
| `schemas.py` | Входные Pydantic-модели (DTO): типы, обязательные поля, правила полей; `to_domain()` переводит DTO в доменный объект |
| `parser.py` | Строка → `Submission`: строгий разбор JSON, проверка версии, перевод ошибок Pydantic в `SubmissionError` |
| `hashing.py` | Канонический JSON, `stable_hash`, SHA-256 сдачи для поиска дубликатов и конфликтов |
| `repository.py` | Протокол хранилища (`get` / `add`) и его in-memory реализация; никогда не перезаписывает запись |
| `service.py` | `SubmissionService.accept()` решает accepted / duplicate / conflict; `accept_payload()` — адаптер «сырой JSON → парсер → сервис» вместо будущего HTTP |
| `sources.py` | Протокол `SubmissionSource`; `InMemorySource` (копия списка) и `JSONLSource` (построчное чтение, владеет файлом) |
| `importer.py` | `import_source`: импорт из любого источника с частичным успехом и номерами строк |
| `analyzers.py` | `AnalysisContext`, протокол `Analyzer`, `make_report`, `validate_report`, `LengthAnalyzer`, `TemplateAnalyzer` |
| `registry.py` | Реестр фабрик анализаторов `AnalyzerRegistry` |
| `analysis_service.py` | `AnalysisService.run`: анализатор по имени из реестра, проверка отчёта |
| `app.py` | Точка сборки `build_application`, `AppConfig`, загрузка конфигурации и задания |

## Ошибки

Ошибки данных — `SubmissionError` с полями `code`, `field`, `message`; ошибки анализа — `AnalysisFailure`.

| code | Когда | Пример |
|---|---|---|
| `invalid_json` | Строка не является корректным JSON-объектом: синтаксическая ошибка, пустая строка, массив вместо объекта, повтор ключа, `NaN` / `Infinity` | `{broken`, `{"a": 1, "a": 2}` |
| `unsupported_version` | `schema_version` — целое число, но не `1` | `"schema_version": 2` |
| `schema_error` | JSON корректен, но нарушает схему: нет поля, лишнее поле, неверный тип, пустой id, время без часового пояса, `used=true` без `tool`/`purpose`, пустые и `text`, и `code` | `"student_id": "  "`, `"schema_version": "1"` |
| `conflict` | `submission_id` уже принят с другим содержимым (другой хеш) | тот же `sub-001`, изменённый `code` |

`field` указывает путь к полю (`ai_declaration.used`); для ошибок всего документа — `"$"`.

## Принятые решения

1. **Где валидация и почему аннотаций недостаточно.** Внешние данные проверяются на границе: `parser.py` (формат JSON и версия) и `schemas.py` (Pydantic в strict-режиме). Аннотации типов Python во время выполнения ничего не проверяют — `x: str = 42` выполнится без ошибки; их проверяет только mypy и только в нашем коде, а не во входящем JSON. По той же причине отчёт стороннего анализатора проверяется `validate_report`: `-> AnalysisReport` ничего не гарантирует.
2. **`submitted_at` хранится строкой.** Хеш считается от исходного представления. Если превратить строку в `datetime` и обратно, формат может измениться (например, `Z` → `+00:00`), и хеш той же сдачи станет другим. Строка проверяется через `datetime.fromisoformat`, но сохраняется без изменений.
3. **Конфликт — исключение, дубликат — результат.** Дубликат — нормальная ситуация (повторная отправка той же работы), импорт просто отмечает её. Конфликт — отказ: под занятым id пришло другое содержимое, принять его нельзя, а старая версия не должна перезаписываться. Поэтому у `Acceptance.status` только два значения, а конфликт идёт через `raise`.
4. **Проверка версии до Pydantic и через `type(...) is int`.** Версию проверяем первой, чтобы сдача другой версии получила понятный `unsupported_version`, а не набор ошибок схемы. `type(...) is int` нужен, потому что `bool` — подкласс `int`: `isinstance(True, int)` истинно. Всё, что не является настоящим `int` (`"1"`, `true`, отсутствие поля), уходит в Pydantic и даёт `schema_error`.
5. **`field = "$"`.** У ошибок, относящихся ко всему документу (битый JSON, массив вместо объекта, пустые одновременно `text` и `code`), нет конкретного поля; `"$"` — условное обозначение корня документа, как в JSONPath.
6. **Протокол, а не наследование.** `Analyzer`, `SubmissionRepository`, `SubmissionSource` — протоколы: реализация подходит, если у неё есть нужные методы, наследоваться не нужно. Протокол проверяет только форму, поэтому поведение реализаций проверяют контрактные тесты (`test_analyzer_contract.py`, контракт источников в `test_sources.py`).
7. **Реестр вместо ветвления.** `AnalysisService` получает анализатор по имени из `AnalyzerRegistry` и не содержит `if name == ...`. Новый анализатор подключается регистрацией; реестр проверяет пустые и повторные имена и совпадение имени с `analyzer_id`.
8. **Ресурсом управляет источник.** `JSONLSource.open()` открывает файл и закрывает его в `finally`: при полном чтении, раннем выходе из `with` и исключении потребителя. Импорт только потребляет записи, ловит лишь `SubmissionError`; неожиданный дефект не превращается в «ошибку строки».
9. **Точка сборки без глобального состояния.** `build_application` выбирает конкретные классы и передаёт их в сервисы через конструктор; каждый вызов создаёт независимое приложение. Некорректная конфигурация (`AppConfig`) отклоняется при сборке, до первого запроса.
10. **Пустые строки JSONL.** Пустая строка — это запись источника, которая при разборе даёт `invalid_json`; импорт продолжается. Шаблон задания сравнивается по полным строкам без нормализации пробелов; завершающий перевод строки не создаёт лишней строки.

## Известные ограничения

- Репозиторий хранится в памяти: после завершения процесса все принятые сдачи исчезают (постоянное хранение — ЛР 3).
- Последовательность `get` → `add` в сервисе не атомарна: при параллельной работе два одинаковых id могут пройти проверку одновременно. Для синхронной ЛР 1 это допустимо.
- Импорт атомарен на уровне одной строки, а не файла: строки, принятые до ошибки, остаются в репозитории.
- Принятый код не исполняется и не проверяется на синтаксис — это данные, а не программа.
- В отчёт об ошибке попадает только первая ошибка Pydantic в строке, а не все сразу.
- `TemplateAnalyzer` ищет только точное совпадение строк; нечёткое сходство и переименования не учитываются.
- `validate_report` проверяет результат анализатора, но не защищает от вредоносного плагина: он выполняется с правами процесса.

## ЛР 2 — сходство и оценка качества

**Траектория:** Backend. Основной вариант и углубление: версионируемый индекс с инкрементальным обновлением, проверка устаревшего кеша. Для сравнения качества реализованы два метода: token Jaccard и Jaccard нормализованных AST-поддеревьев.

Отчёт: [`docs/LR2_report.docx`](docs/LR2_report.docx), [`docs/LR2_report.pdf`](docs/LR2_report.pdf).
Результаты: [`docs/lr2/results.json`](docs/lr2/results.json), [`проверки`](docs/lr2/validation.json), [`разбор ошибок`](docs/lr2/error_analysis.json), [`версии индексов`](docs/lr2/index_manifest.json).

### Воспроизводимый запуск

Из папки `school-lab`, в окружении проекта:

```bash
python -m pip install -e ".[dev]"
python benchmarks/build_lr2_corpus.py
python benchmarks/run_lr2.py
python benchmarks/check_lr2.py
```

`build_lr2_corpus.py` создаёт корпус с фиксированным происхождением и split. `run_lr2.py` выбирает пороги только на tuning, оценивает два метода на evaluation, выполняет по три повтора нагрузочных замеров и сохраняет все отдельные результаты и медианы. Seed — `20261129`. `check_lr2.py` запускает pytest, mypy strict, ruff, устанавливает пакет без `-e` в отдельный каталог и повторяет тесты с импортом установленного пакета. Для установки проверки не обращаются к сети; setuptools и wheel должны быть доступны в окружении сборки.

Поиск похожих работ (вся команда одной строкой):

```bash
python -m school_lab compare --corpus data/lr2/submissions.jsonl --assignments data/lr2/assignments.json --config data/lr2/config_token.json --submission-id family-00-base --top-k 5 --mode indexed --output docs/lr2/demo.json
```

Для полного перебора укажите `--mode full`; для второго метода — `--config data/lr2/config_ast.json`. Параметр `--assignment-id` проверяет принадлежность запроса заданию. Без `--output` JSON печатается в stdout. Код возврата: 0 — импорт без ошибок строк, 1 — частичный импорт, 2 — ошибка конфигурации, файла или запроса. Неверный синтаксис принятой сдачи отмечается как `processing_error` и не останавливает корпус.

### Модули и контракты

| Модуль | Ответственность |
|---|---|
| `features.py` | `CodeToken`, `TrigramOccurrence`, токенизация, AST-поддеревья, `CodeFeatures` |
| `templates.py` | Точные блоки шаблона и исходные номера его строк; функция ЛР 1 переэкспортирована из `analyzers.py` |
| `similarity.py` | Написанная автором функция Jaccard |
| `comparison.py` | `ComparisonConfig`, кеш признаков, `PairReport`, evidence обеих сторон |
| `feature_index.py` | `SimilarityIndex` и `InMemoryFeatureIndex`: документы, postings, `generation`, `fingerprint` |
| `pipeline.py` | Ленивый `read → validate → features`; частичный успех с номерами строк |
| `similarity_service.py` | Независимый от HTTP и хранения сервис: `compare`, `top_k`, `upsert`, импорт |
| `corpus.py`, `__main__.py` | Чтение и проверка внешней конфигурации, CLI-адаптер |
| `evaluation.py` | Матрица ошибок, precision/recall/F1, отказы, порог |

Сервис получает индекс и кеш через конструктор. Модели пар неизменяемые и отделены от одностороннего `AnalysisReport` ЛР 1: `PairReport` хранит хеши обеих сдач, метод, версии, конфигурацию, score, основания в обоих исходниках и сведения о разрешённом шаблоне.

```python
from pathlib import Path
from school_lab.comparison import ComparisonConfig
from school_lab.corpus import load_assignments
from school_lab.similarity_service import SimilarityService
from school_lab.sources import JSONLSource

service = SimilarityService(
    load_assignments(Path("data/lr2/assignments.json")),
    ComparisonConfig(method="token", threshold=1.0),
)
service.import_source(JSONLSource(Path("data/lr2/submissions.jsonl")))
pair = service.compare("family-00-base", "family-00-copy")
assert pair.score == 1.0
result = service.top_k("family-00-base", k=5, mode="indexed")
```

### Правила сравнения

- Jaccard сравнивает множества признаков: размер пересечения / размер объединения. Пустое объединение даёт `None`; одно пустое множество при другом непустом даёт 0. Неверный Python даёт отдельный статус `processing_error`.
- Окна строятся **до** исключения шаблона. Все окна, пересекающие шаблонные строки, удаляются; ложные соседства через удалённый блок не возникают. Evidence сохраняет исходные строки и многострочные токены.
- AST-метод нормализует имена в порядке обхода и сравнивает множества поддеревьев. Это второй структурный метод; его признаки не являются токеновыми 3-граммами, хотя используют общий тип ключа из трёх строк.
- Пары допустимы только для одного задания, разных submission_id и разных student_id. Версии одного студента остаются отдельными записями, но не входят в межстуденческий top-k. При равенстве score порядок фиксирован по id кандидата.
- Индекс `признак → id сдач` сохраняет всех кандидатов с **положительным** score. Он может не вернуть нулевые и неопределённые результаты, поэтому indexed top-k не дополняется до k нулевыми совпадениями. Full служит эталоном проверки полноты положительных кандидатов.
- Кеш хранит признаки и ключуется `(submission_hash, config_hash)`. Хеш конфигурации включает весь Assignment, метод, версии, порог, лимит evidence и n=3. При замене исходника старые postings удаляются. Смена конфигурации без перестроения индекса обнаруживается явно; пример перестроения — новый сервис с новой конфигурацией и повторный импорт источника.
- `review_required` означает ручной разбор, а не вывод о нарушении. Совпадение шаблона разрешено. Код не исполняется.

### Корпус и качество

`data/lr2/submissions.jsonl` содержит 60 синтетических сдач, `pairs.json` — 438 размеченных пар. Для 12 семейств исходных решений сохранены base/copy/formatted/renamed. Дополнительно есть шаблонные и граничные примеры. `provenance.json` хранит assignment_id, family_id, parent_id, происхождение, split и хеш каждой сдачи; `manifest.json` фиксирует хеши артефактов.

Семейства разделены между tuning (36 сдач, 306 пар) и evaluation (24 сдачи, 132 пары). Производные одного исходника не попадают в разные split. `derivation_relation` — известное происхождение, `template_only` — совпадение только разрешённого шаблона, а не метка нарушения. AI-декларация не участвует в оценке.

На tuning для обоих методов выбран порог 1.0. На evaluation token имеет precision=1.0, recall=0.5, F1=0.667; AST — 1.0/1.0/1.0. Доли неопределённых результатов: 28/132 и 24/132 соответственно. Матрицы, operational recall с учётом положительных отказов, все парные отчёты и выбранные конфигурации сохранены в `docs/lr2/`. Эти цифры описывают только небольшой искусственный корпус; они не являются оценкой точности на реальных студентах.

### Производительность и ограничения

Размеры нагрузки: 100, 1000 и 5000 записей; по 3 повтора, медианы wall time и peak Python allocations. Построение полного индекса измеряется под tracemalloc, 20 поисковых запросов — отдельно без него. Записи нагрузки не используются для оценки качества.

На разреженной нагрузке из 100 токеновых семейств индекс сокращает число сравнений; на плотном контрольном корпусе из 1000 записей почти все кандидаты остаются. Все времена, размеры, отдельные повторы, среда, версии пакетов и хеш исходников записаны в `results.json`. При 100 записях положительных кандидатов нет, поэтому candidate recall не определён. На размерах 1000 и 5000 он равен 1.0.

Потоковый источник держит одну запись, но индекс, исходники и кеш занимают память, растущую с корпусом. Полный перебор всех пар требует N(N−1)/2 сравнений; приведённые поисковые замеры относятся к 20 запросам. В худшем случае индекс не сокращает перебор. cProfile и эксперимент с предварительным извлечением признаков сохранены в `profile.txt` и `results.json`; score до и после оптимизации совпадает.

Ограничения: точное сравнение строк шаблона, отсутствие полноценного scope analysis в AST-нормализации, in-memory индекс и кеш, отсутствие конкурентности и HTTP, измерение Python allocations вместо RSS. Отдельно разобраны ошибки переименования и ложное сходство наивного метода на разрешённом шаблоне. Для защиты можно изменить `allowed_template` и `template_version`, перестроить сервис и показать новый config_hash и PairReport.

### Воспроизведение отчёта

После замеров и проверок установите необязательные зависимости `python -m pip install ".[report]"`, затем выполните `python docs/lr2/build_report.py`. Скрипт читает реальные результаты и создаёт графики и DOCX на основе сохранённого отчёта ЛР 1; исходный отчёт не меняется. На Windows с установленным Word команда `powershell -File docs/lr2/export_report.ps1` экспортирует PDF. PDF в комплекте проверен по страницам.

## ЛР 3 — этап А — ограниченный исполнитель

**Траектория:** Backend. Этап А добавляет постановку, опрос, ожидание и отмену заданий через `JobService`. Синхронный контракт анализаторов ЛР 1 сохранён. История и очередь находятся в памяти одного процесса: durability, PostgreSQL, HTTP, авторизация и idempotency_key относятся к этапу Б.

### Запуск и проверки

```bash
python examples/jobs_demo.py --jobs 20 --concurrency 3 --queue-limit 20 --output docs/lr3_stage_a/demo.json
python -m pytest
python -m mypy src tests benchmarks examples
python -m ruff check .
python benchmarks/check_lr3_stage_a.py
python benchmarks/run_lr3_stage_a.py
```

Демонстрация импортирует учебные сдачи и ставит 20 заданий `length`/`template`. В JSON сохраняются финальные статусы, пиковое число активных заданий и пример отчёта. Команда `check_lr3_stage_a.py` дополнительно проверяет установку без `-e` и повторяет тесты с установленным пакетом, включая запуск внутреннего worker. Артефакты ЛР 2 при этом не перезаписываются.

Подробности: [`docs/LR3_stage_a.md`](docs/LR3_stage_a.md). Все повторы замеров: [`results.json`](docs/lr3_stage_a/results.json), проверки: [`validation.json`](docs/lr3_stage_a/validation.json).

### Использование сервиса

```python
from school_lab.analyzers import AnalysisContext
from school_lab.app import build_application, build_job_service
from school_lab.jobs import ExecutorConfig

# submission и assignment — уже проверенные доменные объекты.
app = build_application()

async def analyze(submission, assignment):
    app.submission_service.accept(submission)
    async with build_job_service(app, ExecutorConfig(3, 10, 30)) as jobs:
        job = jobs.enqueue(submission.submission_id, "length", AnalysisContext(assignment))
        current = jobs.get(job.job_id)       # не ждёт окончания анализа
        # Для отмены здесь: await jobs.cancel(job.job_id)
        finished = await jobs.wait(job.job_id)
        if finished.status == "succeeded":
            report = jobs.report(job.job_id)
```

Для своего I/O-адаптера используется `AsyncAnalyzerRegistry`, для существующего синхронного — `ProcessAnalyzerAdapter`. `build_job_service` оборачивает только анализаторы, включённые в собранном приложении. Имена регистрируются явно, ветвления по конкретным анализаторам в исполнителе нет.

### Статусы и ограничения

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running
    pending --> cancelled
    running --> succeeded
    running --> failed
    running --> cancelled
    running --> timed_out
```

`AnalysisJob` — frozen dataclass: id сдачи и её SHA-256, id и версия анализатора, config_hash, status, attempt_no, тайм-аут, created_at/started_at/finished_at, report_id и ошибка. Переход из терминального состояния запрещён. Успешный статус и отчёт записываются одним синхронным шагом без `await`; постоянной транзакции БД на этапе А нет.

- `concurrency_limit` ограничивает все работающие задания, включая запуск процесса и cleanup. Слот не освобождается, пока работающий процесс не завершён и его каналы не дочитаны.
- `queue_limit` ограничивает только ожидающие задания; 0 запрещает ожидание. При свободном слоте задание сразу становится running. При переполнении выбрасывается `JobServiceError(code="queue_full")`; новая попытка не создаётся, ранее принятая сдача остаётся в репозитории.
- Тайм-аут отсчитывается после выделения слота; у process-адаптера он включает запуск worker. Время в очереди в него не входит. `timed_out` отличается от обычного сбоя адаптера и неверного отчёта.
- Отмена pending сразу освобождает место в FIFO. Отмена running дожидается cleanup. Отмена `wait()` отменяет только ожидание вызывающего кода; само задание отменяется явно через `cancel()`.
- Политика — **collect-errors**: один failed/timed_out/cancelled не отменяет остальные задания. Автоматических повторов нет. Каждый новый принятый запрос создаёт отдельную попытку; история предыдущих попыток сохраняется в памяти.
- Используйте `async with` или `await close()`. Остановка отменяет pending и running, дожидается всех принадлежащих исполнителю задач и процессов. `CancelledError` передаётся дальше после необходимого cleanup, включая повторную отмену во время запуска процесса.
- Произвольный async-адаптер обязан уступать управление event loop и поддерживать отмену. CPU-код должен запускаться через process-адаптер. Сам `analyze(submission, context)` ЛР 1 остаётся синхронным.

### Почему отдельные процессы

Синхронный анализатор работает в отдельном Python-процессе через `asyncio.create_subprocess_exec`, без shell. Для выбранного Python 3.12+ это позволяет остановить конкретное зависшее вычисление, не останавливая соседние задания. При отмене/тайм-ауте вызывается kill, затем дочитываются каналы и ожидается завершение процесса. Отмена Future поточного executor уже выполняющуюся функцию не останавливает; потоки оставлены в сравнительном замере.

Worker запускает доверенный зарегистрированный анализатор и передаёт `Submission` как данные; код сдачи не исполняется. Внутренний pickle-протокол соединяет только родителя с созданным им worker, не является форматом внешнего API. Синхронные анализаторы должны быть импортируемыми и сериализуемыми; классы внутри функций и ресурсы наподобие открытых соединений не подходят. На Windows используется стандартный ProactorEventLoop.

Цена такого выбора — запуск процесса для каждой работы. В сохранённом CPU-замере короткие задания не ускоряются относительно прямого последовательного вызова. Это зафиксированный результат; выигрыш I/O не переносится на CPU. Время, throughput, ошибки, модель нагрузки и три повтора приведены в отчёте этапа А.

### Проверяемые сценарии

`test_jobs.py`, `test_job_executor.py`, `test_job_processes.py` проверяют 20 заданий с лимитом 3, переполнение очереди, её освобождение при отмене, тайм-аут, collect-errors, проверку отчёта, неизменность сдачи, отмену до первого шага корутины, остановку и отмену ожидания. Реальные процессы проверяются на бесконечном CPU-цикле, аварийном выходе, большом отчёте и большом stderr. Для гонок применяются Event/Condition и барьеры; случайные sleep в тестах не используются.

**Ограничение автономного исполнителя этапа А:** после рестарта теряются очередь, история попыток и отчёты. Сохранённая in-memory история растёт с числом принятых заданий. Backend этапа Б ниже использует постоянное хранение PostgreSQL.

## ЛР 3 — этап Б: Backend и PostgreSQL

Этот раздел описывает результат тега `lab-3`. Повторы и новая политика восстановления добавлены в ЛР4 А ниже.

Завершены основной Backend и углублённая проверка конкурентной постановки одного ключа. Итоговый тег — `lab-3`, промежуточный — `lab-3-stage-a`. Отчёт: [LR3_report.docx](docs/LR3_report.docx), [PDF](docs/LR3_report.pdf). Результаты реальных запусков находятся в `docs/lr3/`; архив этапа А сохранён отдельно.

### Запуск из каталога school-lab

Нужны Python 3.12+ и работающий Docker с Linux containers. На этой машине PostgreSQL уже создан; повторный запуск сохраняет пароль, токены и данные.

```powershell
python -m pip install -e ".[dev]"
python examples/setup_backend.py
docker compose --env-file data/local/backend.env -p school-lab-lr3 up -d --wait db
python -m alembic upgrade head
python -m uvicorn school_lab.api:create_app --factory --workers 1 --env-file data/local/backend.env
```

API доступен на `http://127.0.0.1:8000`, Swagger — `/docs`. Передавай `Authorization: Bearer <локальный токен>`. `setup_backend.py` создаёт случайные непрозрачные токены и пароль, не выводя их в консоль: значения лежат в игнорируемом `data/local/backend.env`, соответствия ролям — в `auth.json`. Это учебная аутентификация. Student привязан к student-000, Teacher — к lr2-squares; отдельные токены проверяют чужого студента и преподавателя другого задания. Значения не включаются в Git.

Перед запуском демонстрации останови свой uvicorn: она сама запускает два экземпляра последовательно на свободном локальном порту.

```powershell
python examples/backend_demo.py --output docs/lr3/demo.json
python benchmarks/check_lr3.py
python benchmarks/run_lr3.py
```

Демонстрация принимает синтетическую сдачу, запускает анализ, читает отчёт, перезапускает настоящий HTTP-сервер и проверяет прежние данные и ключ. `check_lr3.py` требует доступную PostgreSQL, не допускает пропусков тестов, проверяет миграции, mypy strict, ruff и повторяет все тесты с пакетом, установленным без `-e`. В pytest каждый PostgreSQL-сценарий получает отдельную случайную схему, которая удаляется после теста; рабочая public-схема не очищается. Для отдельной тестовой БД можно задать `SCHOOL_LAB_TEST_DATABASE_URL`. Без настроенной БД обычный pytest пропускает интеграционные тесты; такие пропуски не считаются полной проверкой.

### Маршруты и права

| Маршрут | Результат |
|---|---|
| POST /submissions | 201 новая сдача; 200 точный повтор; 409 изменение своего занятого id |
| POST /submissions/{id}/analysis | 202, тело с job_id, статусом и номером попытки |
| GET /jobs/{id} | Сохранённое состояние и безопасная ошибка |
| GET /submissions/{id}/reports | Сохранённые успешные отчёты |
| POST /jobs/{id}/cancel | 200 терминальное состояние; 202 если очистка ещё выполняется |

Student работает со своими сдачами, Teacher — со сдачами своего задания. Проверяется Principal из токена, а не произвольный student_id из тела. Чужой и отсутствующий объект возвращают одинаковый 404; попытка принять сдачу от чужого имени — 403. Неизвестный/отсутствующий токен — 401. Неизвестный анализатор — 400, некорректная HTTP-модель — 422, заполненная очередь — 503 с queue_full. Внутренние тексты ошибок анализатора не возвращаются клиенту.

### Хранение, транзакции и восстановление

SQLAlchemy хранит Submission, AnalysisJob и AnalysisReport в PostgreSQL. Миграция Alembic `0001_saved_analysis` создаёт таблицы, внешние ключи, проверки статусов и уникальные ограничения. Каждая операция открывает собственную AsyncSession; параллельные корутины её не разделяют.

`PostgresStore.finish` блокирует строку задания, вставляет отчёт и обновляет succeeded в одной транзакции. Ошибка между INSERT отчёта и UPDATE задания откатывает обе записи. CHECK и FK дополнительно запрещают succeeded без report_id/существующего отчёта. Исходная Submission неизменяема: повтор id с другим содержимым даёт conflict.

Ключ идемпотентности действует в пределах Principal (`role:principal_id`). Повтор ключа с теми же submission_hash, analyzer_id, config_hash возвращает тот же job, включая failed; другой payload даёт 409. Параметры первой принятой постановки, включая timeout, сохраняются. После failed для новой попытки нужен новый ключ; attempt_no увеличивается, старая история остаётся. DB UNIQUE(scope, key) защищает от дубликатов, транзакционная advisory-блокировка согласует приём, capacity и attempt_no. Тест одновременно отправляет 20 одинаковых HTTP-запросов и проверяет единственную строку БД.

Очередь находится в PostgreSQL. Приём ограничивает общее число pending + running значением C + Q; при занятых C исполнителях ожидающих не больше Q. Свободные C мест могут кратковременно отображаться как pending до захвата worker. C фоновых корутин забирают задания через FOR UPDATE SKIP LOCKED. Старые очереди при уменьшении лимита сохраняются, новые запросы отклоняются до освобождения мест. В памяти хранятся только активные исполнения, история читается из БД.

При старте pending продолжаются; оставшиеся running становятся failed с code=interrupted. Автоматического повторного выполнения прерванной попытки нет. Это честно фиксирует неизвестный результат незавершённого выполнения; новый ключ создаёт новую попытку. При штатном shutdown активные задания отменяются и освобождают ресурсы, незапущенные pending сохраняются. stdin процессного worker остаётся каналом связи с родителем: при аварийном исчезновении сервера EOF завершает CPU worker. Это проверено отдельным серверным процессом с os._exit.

Один процесс приложения на схему БД: запуск второго блокируется PostgreSQL advisory lock, поэтому uvicorn запускается с `--workers 1`. Это локальная durable очередь; распределённые lease, failover и автоматические повторы временных ошибок не реализованы. После потери соединения/перезапуска самой БД сервис нужно перезапустить. Аутентификация учебная, код сдач по-прежнему не исполняется.

## ЛР 4 — этап А: отказы и восстановление

Реализован основной Backend-вариант части А. Отчёт и схема переходов: [LR4_stage_a.md](docs/LR4_stage_a.md). Промежуточный тег — `lab-4-stage-a`; TeacherDecision, контейнер API и итоговый релиз остаются частью Б.

Установка и запуск PostgreSQL те же, что в ЛР3. Перед запуском API примени новую миграцию:

```powershell
python -m pip install -e ".[dev]"
docker compose --env-file data/local/backend.env -p school-lab-lr3 up -d --wait db
python -m alembic upgrade head
python -m uvicorn school_lab.api:create_app --factory --workers 1 --env-file data/local/backend.env
```

### Повторы и история

`TransientAnalysisError` с `dependency_unavailable` либо `rate_limited` означает, что адаптер допускает безопасный повтор. Остальные ошибки считаются permanent. Неверные схема, код и отчёт, неизвестная ошибка и timeout автоматически не повторяются. Timeout не доказывает отсутствие внешнего эффекта.

Новые задания получают снимок RetryPolicy: max_attempts=3 (первый вызов включён), base=0.1 с, cap=5 с, jitter=0.2. Настройки: `SCHOOL_LAB_MAX_ATTEMPTS`, `SCHOOL_LAB_BACKOFF`, `SCHOOL_LAB_BACKOFF_CAP`, `SCHOOL_LAB_JITTER`. Смена окружения не изменяет политику уже принятых заданий. В тестах генератор случайных чисел управляемый.

После transient-отказа одна транзакция закрывает execution_attempt и возвращает job в pending с `next_run_at`. Слот освобождается, задержка хранится в БД и переживает рестарт; повтор не создаёт новый job. Все исполнения записываются в `execution_attempts`. Поле `AnalysisJob.attempt_no` из ЛР3 по-прежнему нумерует новые клиентские запуски с новыми ключами; номера автоматических выполнений внутри одного job находятся в `/jobs/{id}/attempts` и журналах.

Startup продолжает pending, а незаконченное исполнение running записывает как interrupted. Для явно помеченного `recovery_safe=True` анализатора, если бюджет не исчерпан, назначается новое выполнение того же job с backoff. Встроенные локальные анализаторы безопасны для такого повторения; пользовательские по умолчанию не помечены. Для них применяется прежний failed/interrupted. Старые задания после миграции сохраняют политику ЛР3 (max_attempts=1). История не перезаписывается.

### Commit и доступность

Итоговый отчёт, succeeded и исход исполнения записываются одной транзакцией. Отчёт нового Backend-job имеет стабильный id на основе job_id; UNIQUE(job_id) дополнительно обеспечивает один канонический результат. Повтор уже сохранённого исхода возвращает его и не обновляет историю.

Временная ошибка доставки результата в БД повторяется отдельным конечным циклом с тем же job, execution и report, без нового вызова анализатора. Если commit прошёл, а подтверждение потеряно, повтор читает готовый результат. После исчерпания доставки сервис прекращает приём и останавливает исполнителей. Неизвестный исход commit не выдаётся за достоверный failed: сохранённое состояние сверяется на следующем старте. Автоматического reconnect/failover нет; нужен перезапуск сервиса.

`GET /live` — 200, если процесс отвечает. `GET /ready` — 200 только при работающем dispatcher и проверенном соединении, удерживающем singleton lock PostgreSQL; иначе 503. `/health` оставлен как alias readiness. При недоступной БД на старте HTTP-процесс остаётся жив, но не принимает сдачи. Один процесс API на схему БД по-прежнему обязателен.

### Диагностика и проверки

`X-Correlation-ID` принимает UUID либо заменяется новым; токены и произвольный текст не отражаются в журнале. У принятого job correlation_id сохраняется. JSON-события содержат correlation_id, job_id, attempt_no выполнения, status, duration_ms, error_code и analyzer_version. Полный код, тела запросов и тексты исключений анализатора не журналируются; неизвестный код ошибки маскируется также в API.

`GET /jobs/{id}/attempts` возвращает доступную владельцу историю. `GET /diagnostics` доступен teacher и суммирует только его задания: статусы jobs, длительности исполнений и число повторов. Student получает 403; чужой job по-прежнему даёт 404.

```powershell
python examples/reliability_demo.py --output docs/lr4_stage_a/demo.json
python benchmarks/check_lr4_stage_a.py
```

Демонстрация использует отдельную временную `demo_lr4_` схему и удаляет только её, сохраняя [результаты](docs/lr4_stage_a/demo.json) и [JSON-журнал](docs/lr4_stage_a/demo.events.jsonl). Проверка сохраняет [validation.json](docs/lr4_stage_a/validation.json), требует настоящую PostgreSQL без пропусков тестов и повторяет тесты с установленным wheel вне исходного каталога. Проверены реальные os._exit в обоих окнах crash, исчерпание повторов, ошибка commit, потеря подтверждения, недоступная БД, durable backoff, отмена и отсутствие секретов. Релиз другим человеком в чистом окружении ещё не проверялся — это шаг части Б.
