"""Итоговый отчёт ЛР3 по шаблону ЛР1 и фактическим результатам запусков."""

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
OUT = ROOT / "docs/lr3"
REFERENCE_HASH = "b3bcd0dee4431e1770673c7ecfc7a1819ac756a4acd0aa39235e7dd591be1f05"


def build():
    reference = ROOT / "docs/LR1_report.docx"
    assert hashlib.sha256(reference.read_bytes()).hexdigest() == REFERENCE_HASH
    validation = json.loads((OUT / "validation.json").read_text(encoding="utf-8"))
    results = json.loads((OUT / "results.json").read_text(encoding="utf-8"))
    demo = json.loads((OUT / "demo.json").read_text(encoding="utf-8"))
    doc = Document(reference)
    heading_template = deepcopy(doc.paragraphs[33]._p)
    body_template = deepcopy(doc.paragraphs[34]._p)
    code_template = deepcopy(doc.paragraphs[44]._p)
    table_templates = {len(table.columns): deepcopy(table._tbl) for table in doc.tables}

    def replace_text(paragraph, text):
        paragraph.runs[0].text = text
        for run in paragraph.runs[1:]:
            run.text = ""

    replace_text(doc.paragraphs[6], "Лабораторная работа №3")
    replace_text(doc.paragraphs[10], "Конкурентная обработка и состояние системы")
    body = doc._element.body
    for element in list(body)[body.index(doc.paragraphs[33]._p):]:
        if element.tag != qn("w:sectPr"):
            body.remove(element)

    def paragraph(text, role="body", page=False):
        element = deepcopy(heading_template if role == "heading" else code_template if role == "code" else body_template)
        # Сохранить исходные свойства абзаца и первого run, заменить только контент.
        run_properties = deepcopy(element.find(qn("w:r")))
        for child in list(element):
            if child.tag != qn("w:pPr"):
                element.remove(child)
        if run_properties is not None:
            for child in list(run_properties):
                if child.tag != qn("w:rPr"):
                    run_properties.remove(child)
            element.append(run_properties)
        body.insert(len(body) - 1, element)
        p = Paragraph(element, doc._body)
        run = p.runs[0] if p.runs else p.add_run()
        run.text = text
        if role == "heading":
            p.paragraph_format.keep_with_next = True
            p.paragraph_format.page_break_before = page
        if role == "code":
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            p.paragraph_format.first_line_indent = Cm(0)
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(1)
        return p

    def heading(text, page=False):
        paragraph(text, "heading", page)

    def code(text):
        for line in text.splitlines():
            paragraph(line, "code")

    def table(headers, rows, font_size=10, widths=None):
        element = deepcopy(table_templates[len(headers)])
        body.insert(len(body) - 1, element)
        t = Table(element, doc._body)
        for row in list(t.rows)[1:]:
            t._tbl.remove(row._tr)
        for i, label in enumerate(headers):
            t.rows[0].cells[i].text = label
        for values in rows:
            cells = t.add_row().cells
            for i, value in enumerate(values):
                cells[i].text = str(value)
        if widths is not None:
            t.autofit = False
            for i, width in enumerate(widths):
                t.columns[i].width = Cm(width)
                for row in t.rows:
                    row.cells[i].width = Cm(width)
        for index, row in enumerate(t.rows):
            properties = row._tr.get_or_add_trPr()
            properties.append(OxmlElement("w:cantSplit"))
            if index == 0:
                properties.append(OxmlElement("w:tblHeader"))
            for cell in row.cells:
                for p in cell.paragraphs:
                    p.paragraph_format.first_line_indent = Cm(0)
                    p.paragraph_format.space_before = Pt(1)
                    p.paragraph_format.space_after = Pt(1)
                    p.paragraph_format.line_spacing = 1.0
                    p.paragraph_format.keep_with_next = index == 0
                    for run in p.runs:
                        run.font.name = "Arial"
                        run.font.size = Pt(font_size)
                        run.bold = index == 0

    heading("Условие и результат")
    paragraph("Траектория Backend, этапы А и Б. Основной уровень выполнен; дополнительно реализованы конкурентная постановка одного ключа с UNIQUE БД и durable очередь одного процесса. Лабораторная продолжает систему приёма и анализаторов ЛР1–2.")
    paragraph("Требовалось отделить постановку от выполнения, ограничить ресурсы, поддержать отмену и тайм-аут, сохранить исходные сдачи, задания и отчёты. После перезапуска история должна читаться, а незавершённые попытки иметь однозначную политику восстановления.")
    paragraph("Результат: ограниченный исполнитель, PostgreSQL, миграция Alembic, HTTP API с учебной авторизацией. Код принятой сдачи остаётся данными и не исполняется. Итоговый тег lab-3; этап А отмечен lab-3-stage-a.")
    heading("Описание программы")
    table(("Модуль", "Назначение"), [
        ("jobs, job_executor", "Модель, переходы, лимиты, отмена и timeout"),
        ("job_adapters, job_worker", "I/O-контракт и процессы sync-анализаторов"),
        ("database, postgres_store", "SQLAlchemy, отдельные сессии, транзакции"),
        ("backend_service", "Очередь в БД, dispatch, восстановление"),
        ("api, auth, backend_settings", "FastAPI, Principal, локальная конфигурация"),
        ("alembic, compose.yaml", "Схема и локальная PostgreSQL"),
        ("tests, examples, benchmarks", "Проверки, демонстрация и измерения"),
    ])

    heading("Конкурентность и статусы", True)
    paragraph("AnalysisJob хранит job_id, submission_id, submission_hash, analyzer_id, analyzer_version, config_hash, status, attempt_no, timeout_seconds и timestamps. Терминальный результат не перезаписывается.")
    code("pending -> running -> succeeded / failed / cancelled / timed_out\npending -> cancelled")
    paragraph("C фоновых корутин захватывают сохранённые задания через SELECT FOR UPDATE SKIP LOCKED. Одновременно анализаторов не больше C. Допуск новых работ ограничивает pending + running значением C + Q: при полностью занятых C исполнителях ожидающих не больше Q. Свободные слоты могут кратковременно иметь pending до захвата.")
    paragraph("Переполнение даёт queue_full/503 без удаления Submission. История находится в PostgreSQL, в памяти остаются активные исполнения. Для них переиспользован исполнитель этапа А; синхронные analyze выполняются в отдельных процессах, I/O — в asyncio. Ошибка одного job не отменяет остальные: политика collect-errors.")
    paragraph("Тайм-аут охватывает запуск и исполнение анализатора после выделения слота; очередь в него не входит. Отмена процесса означает kill, дочитывание каналов и ожидание выхода. CancelledError передаётся после cleanup. Отмена ожидания клиента и отмена самого задания разделены.")
    paragraph("При штатной остановке активные работы отменяются, незапущенные pending сохраняются. При аварии сервера канал stdin worker закрывается; служебный наблюдатель завершает CPU worker по EOF. Это проверено реальным os._exit родительского процесса.")

    heading("Хранение и граница транзакции", True)
    paragraph("PostgreSQL содержит submissions, analysis_jobs и analysis_reports. JSONB хранит полный неизменяемый payload и снимок AnalysisContext; отдельные столбцы нужны для поиска, ограничений и проверки владельца. Миграция 0001_saved_analysis создаёт таблицы, индексы, UNIQUE, CHECK и внешние ключи.")
    paragraph("PostgresStore.finish открывает транзакцию и блокирует строку задания. Сначала INSERT отчёта, затем UPDATE job в succeeded с report_id; commit общий. Исключение после INSERT откатывает обе операции. CHECK требует report_id для succeeded, FK — существующий отчёт. Отдельная AsyncSession открывается на каждую операцию; параллельные задачи сессию не разделяют.")
    heading("Идемпотентность и попытки")
    paragraph("Ключ ограничен Principal (role:principal_id). При одинаковых submission_hash, analyzer_id и config_hash возвращается сохранённый job, даже если он failed. Другой payload с тем же ключом получает 409. Параметры первой принятой постановки, включая timeout, остаются в силе. Новый ключ создаёт новую попытку с увеличением attempt_no, история сохраняется.")
    paragraph("UNIQUE(scope, key) защищает ключ на уровне БД. Транзакционная PostgreSQL advisory-блокировка согласует проверку ключа, capacity и следующий attempt_no. Гонка 20 HTTP-запросов подтверждает единственный job, а прямой INSERT в обход сервиса подтверждает ограничение UNIQUE.")
    paragraph("При старте pending продолжаются. Оставшиеся running становятся failed с code=interrupted; автоматического повторного выполнения прерванной попытки нет. Это фиксирует неизвестный результат до commit. Для новой попытки клиент передаёт новый ключ.")

    heading("HTTP API и права", True)
    table(("Маршрут", "Контракт"), [
        ("POST /submissions", "201 новая сдача; 200 повтор; 409 изменение id"),
        ("POST /submissions/{id}/analysis", "202 и сохранённый job_id"),
        ("GET /jobs/{id}", "Состояние и безопасная ошибка"),
        ("GET /submissions/{id}/reports", "Успешные сохранённые отчёты"),
        ("POST /jobs/{id}/cancel", "200 терминальный; 202 очистка в процессе"),
    ], widths=(8.8, 8.1))
    paragraph("Непрозрачный токен из локального auth.json определяет Principal. Student видит свои сдачи, Teacher — своё задание. Произвольный student_id не даёт прав. Чужой и отсутствующий объект возвращают одинаковый 404; подмена автора при приёме — 403, неверный токен — 401. Внутренние сообщения worker маскируются.")
    heading("Команды запуска из school-lab")
    code('python -m pip install -e ".[dev]"\npython examples/setup_backend.py\ndocker compose --env-file data/local/backend.env `\n  -p school-lab-lr3 up -d --wait db\npython -m alembic upgrade head\npython -m uvicorn school_lab.api:create_app --factory `\n  --workers 1 --env-file data/local/backend.env')
    paragraph("Нужны Python 3.12+ и работающий Docker с Linux containers. Swagger доступен по /docs. Случайные пароль и токены создаются один раз в игнорируемом data/local; повторный setup сохраняет их. Пример запроса и рестарта: python examples/backend_demo.py.")

    heading("Проверки и воспроизводимость", True)
    paragraph(f"Итог: {validation['tests']} теста без пропусков, включая реальные PostgreSQL-сценарии и проверки ЛР1–2. mypy strict и ruff прошли. Пакет установлен без editable-режима; все {validation['installed_package_tests']} теста повторно прошли с установленным пакетом и worker из него.")
    table(("Проверка", "Подтверждённое поведение"), [
        ("20 работ, C=3", "Пик 3, 18 succeeded, 2 failed, результаты не потеряны"),
        ("Очередь, cancel, timeout", "Явный отказ; отмена pending/running; timed_out"),
        ("Гонка ключа", "20 запросов возвращают один job и одну строку"),
        ("Conflict и retry", "Другой payload — 409; новый ключ — новая попытка"),
        ("Rollback", "Сбой после INSERT: нет отчёта и нет succeeded"),
        ("Рестарт и авария", "История сохранена; running interrupted; pending продолжен"),
        ("HTTP и роли", "Своя работа доступна; чужой student/teacher — 404"),
        ("Миграции", "upgrade, check, downgrade, повторный upgrade"),
    ])
    paragraph("PostgreSQL-тесты создают отдельные случайные test_lr3_ схемы и удаляют только их; рабочая public-схема не очищается. Events и барьеры задают момент выполнения, короткий polling только ожидает уже заданное условие. check_lr3 требует доступную БД и запрещает пропуски.")
    code("python benchmarks/check_lr3.py\npython examples/backend_demo.py --output docs/lr3/demo.json\npython benchmarks/run_lr3.py")
    paragraph(f"Демонстрация использует настоящий HTTP и {demo['server_processes']} последовательных процесса сервера. После рестарта совпадают job, report и повтор ключа. Исходные подтверждения: docs/lr3/validation.json, demo.json и results.json.")

    heading("Измерения и выбор исполнения", True)
    paragraph("Одинаковые 20 сдач, три повтора каждого режима. I/O: задержка 10 мс и две заданные ошибки. CPU: 1000 повторов токенизации на сдачу. Throughput включает все завершённые запросы. Wall time учитывает жизненный цикл, валидацию, старт worker и cleanup; подготовка данных исключена.")
    rows = []
    for kind, modes in results["medians"].items():
        for mode, value in modes.items():
            rows.append((kind, mode, f"{value['wall_seconds']:.4f}", f"{value['throughput']:.2f}", int(value["errors"])))
    table(("Нагрузка", "Режим", "Время, с", "Заданий/с", "Ошибки"), rows, 9)
    medians = results["medians"]
    io_gain = medians["io"]["async_io_1"]["wall_seconds"] / medians["io"]["async_io_3"]["wall_seconds"]
    cpu_gain = medians["cpu"]["processes_1"]["wall_seconds"] / medians["cpu"]["processes_3"]["wall_seconds"]
    paragraph(f"I/O с C=3 быстрее C=1 в {io_gain:.2f} раза. Процессы C=3 быстрее процессов C=1 в {cpu_gain:.2f} раза, но медленнее прямого последовательного вызова: короткая нагрузка не окупает новый Python worker на каждую работу. Потоки дают близкое последовательному время; общее CPU-ускорение не заявляется.")
    paragraph("Процессы выбраны для свободного event loop и независимой остановки зависшего CPU-анализа. Эти замеры измеряют общий исполнитель и адаптеры, без HTTP и SQL; end-to-end throughput PostgreSQL-сервиса здесь не заявлен. Содержательные результаты между режимами совпадают.")
    paragraph(f"Среда: Python {results['environment']['python'].split()[0]}, PostgreSQL {validation['postgresql']}; {results['environment']['platform']}.")
    code("SHA-256 исходников измеренного состояния:\n" + results["environment"]["source_hash"])

    heading("Известные ограничения и защита", True)
    paragraph("Поддерживается один процесс приложения на схему PostgreSQL. Второй владелец отклоняется advisory lock; uvicorn запускается с workers=1. Нет распределённых lease, автоматического failover и повторов временных ошибок. После потери соединения или перезапуска самой БД сервис нужно перезапустить.")
    paragraph("Очередь durable, но срок хранения истории не ограничен. При уменьшении capacity сохранённый backlog не удаляется; новые постановки отклоняются до освобождения допуска. Порядок захвата FIFO не означает одинаковый порядок завершения. Пользовательский async-анализатор должен корректно реагировать на отмену.")
    paragraph("Аутентификация учебная: локальные фиксированные токены, без регистрации аккаунтов. Process worker обеспечивает управление выполнением, а не sandbox для недоверенного кода. Внутренний pickle используется только между доверенным родителем и его worker; принятый код студента не запускается.")
    heading("Сценарий защиты")
    paragraph("Показать 202 и job_id, отменить работающий job, получить cancelled; повторить ключ и получить тот же job. Выполнить успешный анализ, перезапустить сервер и открыть тот же отчёт. Объяснить переходы статусов, общий commit отчёта и succeeded, rollback и отличие pending от interrupted после аварии.")
    heading("Использование ИИ")
    paragraph("Этапы А и Б реализованы Codex по прямым просьбам автора. ИИ написал исполнитель, PostgreSQL-хранилище, API, авторизацию, миграции, тесты, демонстрации, измерения и оформление. Вклад подробно указан в AI_USAGE.md. Проверки не подменяют самостоятельный разбор автором кода перед защитой.")
    heading("Вывод")
    paragraph("Система ограничивает ресурсы, сохраняет историю, атомарно записывает результат и управляет отменой. Рестарт и авария имеют явный контракт. Backend-вариант ЛР3 завершён; автоматические повторы и дальнейшая надёжность относятся к следующей работе.")

    doc.core_properties.title = "Лабораторная работа 3 Конкурентная обработка и состояние системы"
    doc.core_properties.subject = "Backend, этапы А и Б, PostgreSQL и HTTP API"
    doc.core_properties.comments = "По шаблону ЛР1. Использование ИИ раскрыто в AI_USAGE.md."
    target = ROOT / "docs/LR3_report.docx"
    doc.save(target)
    temporary = target.with_suffix(".tmp.docx")
    mutable = {"word/document.xml", "docProps/core.xml"}
    with ZipFile(reference) as source, ZipFile(target) as current, ZipFile(temporary, "w") as output:
        for item in current.infolist():
            payload = source.read(item.filename) if item.filename in source.namelist() and item.filename not in mutable else current.read(item.filename)
            output.writestr(item, payload)
    temporary.replace(target)
    print(target)


if __name__ == "__main__":
    build()
