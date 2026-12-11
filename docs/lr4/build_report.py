"""Отчёт ЛР4 по стилю ЛР1 и сохранённым фактическим проверкам."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from docx.table import Table
from docx.text.paragraph import Paragraph

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/lr4"
REFERENCE_HASH = "b3bcd0dee4431e1770673c7ecfc7a1819ac756a4acd0aa39235e7dd591be1f05"


class Report:
    def __init__(self):
        self.reference = ROOT / "docs/LR1_report.docx"
        assert hashlib.sha256(self.reference.read_bytes()).hexdigest() == REFERENCE_HASH
        self.doc = Document(self.reference)
        self.roles = {name: deepcopy(self.doc.paragraphs[index]._p) for name, index in (("heading", 33), ("body", 34), ("code", 44))}
        self.table_template = deepcopy(next(table._tbl for table in self.doc.tables if len(table.columns) == 2))
        for index, value in ((6, "Лабораторная работа №4"), (10, "Надёжность интеллектуального сервиса и релиз")):
            self.doc.paragraphs[index].runs[0].text = value
            for run in self.doc.paragraphs[index].runs[1:]:
                run.text = ""
        self.body = self.doc._element.body
        for element in list(self.body)[self.body.index(self.doc.paragraphs[33]._p):]:
            if element.tag != qn("w:sectPr"):
                self.body.remove(element)

    def paragraph(self, text, role="body", page=False):
        element = deepcopy(self.roles[role])
        first_run = deepcopy(element.find(qn("w:r")))
        for child in list(element):
            if child.tag != qn("w:pPr"):
                element.remove(child)
        if first_run is not None:
            for child in list(first_run):
                if child.tag != qn("w:rPr"):
                    first_run.remove(child)
            element.append(first_run)
        self.body.insert(len(self.body) - 1, element)
        paragraph = Paragraph(element, self.doc._body)
        run = paragraph.runs[0] if paragraph.runs else paragraph.add_run()
        run.text = text
        if role == "heading":
            paragraph.paragraph_format.keep_with_next = True
            paragraph.paragraph_format.page_break_before = page
        if role == "code":
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            paragraph.paragraph_format.first_line_indent = Cm(0)
            paragraph.paragraph_format.space_before = Pt(0)
            paragraph.paragraph_format.space_after = Pt(1)

    def heading(self, text, page=False):
        self.paragraph(text, "heading", page)

    def code(self, text):
        for line in text.splitlines():
            self.paragraph(line, "code")

    def table(self, headers, rows, widths=(6, 10.9)):
        element = deepcopy(self.table_template)
        self.body.insert(len(self.body) - 1, element)
        table = Table(element, self.doc._body)
        for row in list(table.rows)[1:]:
            table._tbl.remove(row._tr)
        for i, label in enumerate(headers):
            table.rows[0].cells[i].text = label
        for values in rows:
            cells = table.add_row().cells
            for i, value in enumerate(values):
                cells[i].text = str(value)
        table.autofit = False
        for i, width in enumerate(widths):
            table.columns[i].width = Cm(width)
            for row in table.rows:
                row.cells[i].width = Cm(width)
        for index, row in enumerate(table.rows):
            properties = row._tr.get_or_add_trPr()
            properties.append(OxmlElement("w:cantSplit"))
            if index == 0:
                properties.append(OxmlElement("w:tblHeader"))
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.first_line_indent = Cm(0)
                    paragraph.paragraph_format.space_before = Pt(1)
                    paragraph.paragraph_format.space_after = Pt(1)
                    paragraph.paragraph_format.line_spacing = 1.0
                    paragraph.paragraph_format.keep_with_next = index == 0
                    for run in paragraph.runs:
                        run.font.name = "Arial"
                        run.font.size = Pt(10)
                        run.bold = index == 0

    def save(self):
        self.doc.core_properties.title = "Лабораторная работа 4 Надёжность интеллектуального сервиса и релиз"
        self.doc.core_properties.subject = "Backend, этапы А и Б; версия 1.0.0"
        self.doc.core_properties.comments = "По шаблону ЛР1. Использование ИИ раскрыто; внешняя проверка ожидается."
        target = ROOT / "docs/LR4_report.docx"
        self.doc.save(target)
        temporary = target.with_suffix(".tmp.docx")
        with ZipFile(self.reference) as reference, ZipFile(target) as current, ZipFile(temporary, "w") as output:
            for item in current.infolist():
                payload = reference.read(item.filename) if item.filename in reference.namelist() and item.filename not in {"word/document.xml", "docProps/core.xml"} else current.read(item.filename)
                output.writestr(item, payload)
        temporary.replace(target)
        print(target)


def build():
    validation = json.loads((OUT / "validation.json").read_text(encoding="utf-8"))
    container = json.loads((OUT / "container_validation.json").read_text(encoding="utf-8"))
    failure_demo = json.loads((ROOT / "docs/lr4_stage_a/demo.json").read_text(encoding="utf-8"))
    demo = container["demo"]
    report = Report()
    p, h, table, code = report.paragraph, report.heading, report.table, report.code

    h("Условие и результат")
    p("Траектория Backend, этапы А и Б. Реализованы обработка отказов, конечные повторы, восстановление, диагностика, ручное решение преподавателя и контейнерный релиз версии 1.0.0. Дополнительно используется durable очередь с тестами повторной доставки и окон отказа.")
    p("Система продолжает ЛР1–3: студент отправляет исходную сдачу и AI-декларацию, анализатор сохраняет основания, преподаватель отдельно принимает решение, студент читает свой отчёт и опубликованную обратную связь. Код сдачи не исполняется; score не становится автоматическим вердиктом.")
    p("Автоматические проверки исходников, wheel и Linux-контейнера выполнены. Обязательная проверка другим человеком пока ожидается: автор передаст одногруппнику готовую инструкцию. Этот пункт не подменяется автоматическим запуском и не отмечен выполненным.")
    h("Описание программы")
    table(("Компонент", "Назначение"), [
        ("reliability, diagnostics", "Классификация ошибок, backoff/jitter, JSON-события"),
        ("backend_service, postgres_store", "Durable очередь, попытки, атомарный результат, recovery"),
        ("models, api, auth", "TeacherDecision, публикация feedback, контроль доступа"),
        ("alembic, Dockerfile, Compose", "Схема, wheel, db/migrate/api и health"),
        ("examples, benchmarks, tests", "Сквозной сценарий, отказы, проверка установки и релиза"),
    ])

    h("Отказы, повторы и восстановление", True)
    p("Permanent по умолчанию: неверная схема, недопустимый код, невалидный отчёт, неизвестная ошибка и timeout не повторяются автоматически. TransientAnalysisError с dependency_unavailable/rate_limited означает безопасный для повторения отказ. Timeout не доказывает отсутствие внешнего эффекта.")
    p("RetryPolicy сохраняется при приёме job: max_attempts=3 включает первый вызов, base=0.1 с, cap=5 с, jitter=0.2. Генератор случайных чисел внедряется для тестов. Исчерпание оставляет failed с последней причиной. Смена окружения не меняет политику уже принятых работ.")
    code("pending -> running -> succeeded / failed / cancelled / timed_out\nrunning -- transient + бюджет --> pending(next_run_at)\nstartup: running execution -> interrupted; safe + бюджет -> retry")
    p("Execution_attempts хранит отдельные выполнения внутри job. Закрытие transient-попытки и next_run_at записываются одной транзакцией. Отложенная работа освобождает слот и переживает рестарт; повтор ждёт cleanup предыдущего исполнения даже при backoff=0. Клиентский AnalysisJob.attempt_no из ЛР3 остаётся отдельным номером нового запуска с новым ключом.")
    p("Startup продолжает pending. Незавершённое running становится interrupted в истории. Для recovery_safe анализатора в пределах бюджета назначается новое выполнение того же job; иначе job получает failed/interrupted. Встроенные локальные анализаторы безопасны для повторения, пользовательские по умолчанию не помечены.")

    h("Транзакции и окна отказа", True)
    p("PostgreSQL хранит submissions, analysis_jobs, execution_attempts, analysis_reports и teacher_decisions. Alembic-миграции 0001–0003 проверены upgrade/check и обратным проходом. Каждая параллельная операция имеет свою AsyncSession. Исходная Submission неизменяема.")
    p("Отчёт, succeeded и исход execution сохраняются одним commit. Report_id нового job детерминирован по job_id, UNIQUE(job_id) ограничивает канонический результат. Повтор уже записанного исхода возвращает его и не изменяет историю.")
    table(("Окно отказа", "Сохранённое состояние и восстановление"), [
        ("После вычисления, до записи", "Отчёта нет; running execution → interrupted; safe retry в пределах бюджета"),
        ("После commit, до подтверждения", "Готовый job и отчёт читаются без нового вычисления"),
        ("Повторные crash до commit", "Каждая попытка остаётся в истории; при лимите 3 четвёртого запуска нет"),
        ("Временная ошибка доставки", "Повтор той же записи, не анализатора; rollback/потеря подтверждения не дают дубль"),
    ])
    p("Доставка результата имеет отдельный конечный бюджет, не больше max_attempts. После исчерпания сервис прекращает приём; неизвестный исход commit не выдаётся за достоверный failed, а сверяется при startup. Один владелец схемы защищён advisory lock. После конечного отказа БД нужен явный restart.")
    p("Exactly-once внешних побочных эффектов не заявляется. recovery_safe — обещание автора доверенного адаптера: отсутствие внешних записей либо собственная идемпотентность. CPU worker управляемо завершается при отмене или исчезновении родителя.")

    h("Решение преподавателя и права", True)
    p("TeacherDecision — отдельная frozen-модель и таблица: decision_id, report_id, teacher_id, outcome, rationale, created_at и опубликованный feedback. Outcome: no_issue, needs_clarification либо policy_violation. Для последнего непустое rationale обязательно в API, модели и БД. Teacher_id определяется Principal, а не телом запроса.")
    table(("HTTP-маршрут", "Контракт"), [
        ("GET /reports/{id}", "Student своего отчёта, teacher своего задания"),
        ("POST /reports/{id}/decisions", "Только teacher; 201 новая запись, 200 точный повтор id"),
        ("GET /reports/{id}/decisions", "Teacher своего задания; полная история"),
        ("GET /reports/{id}/feedback", "Владелец/teacher; только опубликованные поля"),
    ], widths=(8.8, 8.1))
    p("Новое решение добавляется к истории. UUID decision_id в POST позволяет повторить запрос без дубликата; другая нагрузка даёт 409. Без id создаётся новая запись. Два разных решения, в том числе разных преподавателей того же задания, сохраняются независимо и переживают restart.")
    p("StudentFeedback не содержит внутреннего rationale и teacher_id. Пустой feedback не заполняется внутренним текстом. Student не принимает решение (403), чужой пользователь не видит объект (404). Анализатор сохраняет только AnalysisReport и не создаёт TeacherDecision; score и AI-декларация автоматически outcome не присваивают.")

    h("Контейнерный релиз и запуск", True)
    p("Dockerfile собирает wheel отдельно и устанавливает его в runtime. Версия пакета 1.0.0. Python и PostgreSQL закреплены digest-ами, runtime/test зависимости — точными версиями requirements/. В образ не включаются Git, локальные env, auth.json и тесты. Тестовый target отделён от runtime.")
    p("Compose запускает db → migrate → api. API ждёт healthy БД и успешную миграцию. Используется один worker, uid 10001, read-only rootfs и tmpfs. Пароль передаётся окружением, auth.json — read-only mount. Генератор создаёт локальные случайные токены/пароль, не выводя их в консоль.")
    code('python examples/setup_backend.py\ndocker compose --env-file data/local/backend.env `\n  -p school-lab-lr3 up --build -d --wait api\npython examples/release_demo.py')
    p("Нужны Python 3.12+ и работающий Docker с Linux containers. Первая сборка использует Docker Hub/PyPI. После сборки локальный baseline не обращается к внешней модели. Прежнее имя Compose сохраняет том ЛР3; миграция не очищает данные.")
    p("/live проверяет живой HTTP-процесс. /ready дополнительно проверяет dispatcher, БД и соединение singleton lock; /health — alias readiness. При недоступной БД процесс может отвечать live=200 и ready=503. Workflow GitHub Actions подготовлен; remote run до push не заявляется.")

    h("Проверки и фактические результаты", True)
    table(("Проверка", "Фактический результат"), [
        ("Исходники Windows", f"{validation['tests']} тестов без пропусков"),
        ("Wheel вне исходников", f"{validation['installed_package_tests']} тестов, используется установленный пакет"),
        ("Linux Compose", f"{container['linux_tests']} тестов на настоящей PostgreSQL"),
        ("mypy strict / ruff / Alembic", "Все проверки прошли"),
        ("Отказы", "Оба os._exit окна, transient/permanent, исчерпание, commit и недоступная БД"),
        ("Ручной разбор", "История двух решений, доступ, пустое rationale, повтор decision_id"),
        ("Рестарт API", "Новый PID; прежние report, decisions и feedback"),
        ("Секреты", "В логах API и runtime-образе не обнаружены локальные credentials"),
    ])
    p(f"Среда: Windows Python {validation['python'].split()[0]}, PostgreSQL {validation['postgresql']}; контейнер Python {container['runtime']['python']}, uid {container['runtime']['uid']}. Хеш текстов исходников установленного runtime совпадает с текущими исходниками; пути приведены к POSIX для сопоставления Windows/Linux.")
    code("SHA-256 исходников проверенного состояния:\n" + validation["source_hash"])
    p("Результаты и команды сохранены в docs/lr4/validation.json, container_validation.json и release_demo.json. Архивные результаты ЛР2–3 и этапа А не перезаписывались. Full-suite сохраняет проверки качества/контрактов ЛР2; новая оценка качества на реальных студентах не заявляется.")
    code("python benchmarks/check_lr4.py\npython examples/setup_backend.py --directory data/local/release-check\npython benchmarks/check_release.py")

    h("Эксперименты и сквозной сценарий", True)
    p("В сохранённой демонстрации отказов этапа А — 5 jobs, 9 executions и 4 повтора. Две временные ошибки заканчиваются успехом на третьем вызове; недоступная зависимость исчерпывает три попытки; неверные схема/результат выполняются один раз; здоровое соседнее задание успешно. Итого 2 succeeded, 3 failed. Seed=7, реальные PostgreSQL и журнал из 18 событий.")
    p(f"Wall time того эксперимента: {failure_demo['wall_seconds']:.3f} с. Это время сценария отказов, не production throughput. Длительности executions — интервалы между сохранённым стартом и окончанием; interrupted может включать простой до восстановления.")
    p(f"В итоговом HTTP-сценарии студент отправляет синтетическую сдачу с AI-декларацией. Анализ заканчивается {demo['analysis_status']}; до ручного POST решений {demo['analyzer_created_decisions']}. Teacher создаёт needs_clarification, затем no_issue; студент получает свой отчёт и опубликованный feedback. Повторы возвращают прежние job/decision, чужой отчёт и решение дают 404, student POST — 403, пустое обоснование policy_violation — 422.")
    p("Демонстрационный скрипт делает явные запросы с teacher-токеном для проверки учебного сценария. Это не решение анализатора о реальном студенте. После перезапуска контейнера сравниваются те же отчёт, полная история решений и публичная обратная связь; совпадение подтверждено.")
    p("По JSON-журналу находятся job_id, correlation_id, attempt_no, status, duration_ms, error_code и analyzer_version. Полный код, токены и тексты произвольных исключений не журналируются; неизвестные коды маскируются. Сводка /diagnostics ограничена assignment-ами teacher.")

    h("Передача, ограничения и использование ИИ", True)
    p("Проверка другим студентом/преподавателем остаётся pending. Автор подтвердил, что передаст инструкцию одногруппнику. PEER_CHECK.md содержит новый checkout и Compose-проект, команды сборки/тестов и verify_release.py. Последний сохраняет commit, имя/псевдоним со слов проверяющего, подтверждение чистого окружения и фактический HTTP-сценарий без секретов.")
    code('python examples/verify_release.py --tester "имя или псевдоним" `\n  --clean-environment')
    p("После получения peer_verification.json и итоговой строки pytest результат будет добавлен отдельно. Автоматический контейнерный прогон не выдаётся за такую внешнюю проверку. Локальные теги lab-4 и release-1.0 отмечают подготовленный код; отправку выполняет автор.")
    p("Ограничения: учебная аутентификация, один процесс API на схему БД, без distributed lease/failover и retention. После конечного отказа БД нужен restart. Доверенный plugin обязан быть безопасен для повтора. Process worker не является sandbox для исполнения чужого Python; принятый код не запускается. Similarity/review_required — основания для ручного разбора, не автоматическая санкция.")
    h("Использование ИИ")
    p("Codex реализовал этапы А и Б по прямым просьбам автора: модели, retry/recovery, API, решения, контейнеры, тесты, демонстрации и оформление. Вклад раскрыт в AI_USAGE.md. Успешные тесты не заменяют самостоятельный разбор автором транзакций, статусов, повторов и контроля доступа перед защитой.")
    h("Вывод")
    p("Backend-релиз подготовлен и автоматически проверен на Windows, установленном wheel и Linux Compose. Ручное решение отделено от машинного отчёта, история и права сохраняются. Оставшийся внешний шаг — запуск одногруппником по готовой инструкции с сохранением фактического результата.")
    report.save()


if __name__ == "__main__":
    build()
