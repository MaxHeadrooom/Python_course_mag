"""Оформление ЛР 2 из фактических results.json и шаблона отчёта ЛР 1.

Запуск в окружении с python-docx и matplotlib: python docs/lr2/build_report.py
PDF экспортируется из созданного DOCX в Word. Замеры этот скрипт не подменяет.
"""

import json
from copy import deepcopy
from pathlib import Path
from zipfile import ZipFile

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "lr2"


def charts(data):
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10})
    colors = ("#3274a1", "#e78b35")
    methods = data["methods"]
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.1))
    for ax, field, title in zip(
        axes,
        ("f1", "abstention_rate"),
        ("F1 среди определённых результатов", "Доля неопределённых результатов"),
        strict=True,
    ):
        values = [methods[method]["evaluation"][field] for method in ("token", "ast")]
        ax.bar(["Token", "AST"], values, color=colors, width=0.55)
        ax.set_ylim(0, 1.15 if field == "f1" else 0.3)
        ax.set_title(title, fontsize=10)
        ax.grid(axis="y", alpha=0.25)
        ax.set_axisbelow(True)
        for i, value in enumerate(values):
            ax.text(
                i,
                value + (0.03 if field == "f1" else 0.008),
                f"{value:.3f}",
                ha="center",
            )
    fig.tight_layout()
    fig.savefig(OUT / "quality.png", dpi=180)
    plt.close(fig)

    rows = [row for row in data["performance"] if row["kind"] != "dense"]
    fig, ax = plt.subplots(figsize=(7.6, 3.2))
    for field, label, color in zip(
        ("full_ms", "indexed_ms"),
        ("Полный перебор", "Индекс кандидатов"),
        colors,
        strict=True,
    ):
        ax.plot(
            [row["size"] for row in rows],
            [row["median"][field] for row in rows],
            "o-",
            label=label,
            color=color,
        )
    ax.set(
        xlabel="Количество сдач",
        ylabel="20 запросов, мс, логарифмическая шкала",
        yscale="log",
    )
    ax.grid(alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(OUT / "search_time.png", dpi=180)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(7.6, 3.1))
    ax.plot(
        [row["size"] for row in rows],
        [row["median"]["peak_mib"] for row in rows],
        "o-",
        color=colors[0],
    )
    ax.set(xlabel="Количество сдач", ylabel="Пик Python allocations, МиБ")
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(OUT / "memory.png", dpi=180)
    plt.close(fig)


def build():
    data = json.loads((OUT / "results.json").read_text(encoding="utf-8"))
    validation = json.loads((OUT / "validation.json").read_text(encoding="utf-8"))
    errors = json.loads((OUT / "error_analysis.json").read_text(encoding="utf-8"))
    charts(data)
    doc = Document(ROOT / "docs" / "LR1_report.docx")
    heading_template = deepcopy(doc.paragraphs[33]._p)
    body_template = deepcopy(doc.paragraphs[34]._p)
    code_template = deepcopy(doc.paragraphs[44]._p)
    table_templates = {len(table.columns): deepcopy(table._tbl) for table in doc.tables}

    def replace_text(paragraph, text):
        first = paragraph.runs[0] if paragraph.runs else paragraph.add_run()
        first.text = text
        for run in paragraph.runs[1:]:
            run.text = ""

    replace_text(doc.paragraphs[6], "Лабораторная работа №2")
    replace_text(doc.paragraphs[10], "Анализ сходства и оценка качества")
    body = doc._element.body
    boundary = body.index(doc.paragraphs[33]._p)
    for element in list(body)[boundary:]:
        if element.tag != qn("w:sectPr"):
            body.remove(element)

    def paragraph(text, role="body", new_page=False):
        source = (
            heading_template
            if role == "heading"
            else code_template
            if role == "code"
            else body_template
        )
        element = deepcopy(source)
        for child in list(element):
            if child.tag != qn("w:pPr"):
                element.remove(child)
        body.insert(len(body) - 1, element)
        from docx.text.paragraph import Paragraph

        p = Paragraph(element, doc._body)
        run = p.add_run(text)
        run.font.name = "Consolas" if role == "code" else "Arial"
        run.font.size = Pt(9 if role == "code" else 14)
        run.bold = role == "heading"
        if role == "heading":
            p.paragraph_format.keep_with_next = True
            p.paragraph_format.page_break_before = new_page
        elif role == "code":
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(1)
            p.paragraph_format.keep_with_next = False
        return p

    def heading(text, page=False):
        paragraph(text, "heading", page)

    def table(headers, rows, font_size=10):
        source = table_templates[len(headers)]
        element = deepcopy(source)
        from docx.table import Table

        body.insert(len(body) - 1, element)
        t = Table(element, doc._body)
        for row in list(t.rows)[1:]:
            t._tbl.remove(row._tr)
        for i, text in enumerate(headers):
            t.rows[0].cells[i].text = text
        for values in rows:
            row = t.add_row()
            for i, value in enumerate(values):
                row.cells[i].text = str(value)
        for row_no, row in enumerate(t.rows):
            properties = row._tr.get_or_add_trPr()
            properties.append(OxmlElement("w:cantSplit"))
            if row_no == 0:
                properties.append(OxmlElement("w:tblHeader"))
            for cell in row.cells:
                for p in cell.paragraphs:
                    p.paragraph_format.first_line_indent = Cm(0)
                    p.paragraph_format.space_before = Pt(1)
                    p.paragraph_format.space_after = Pt(1)
                    p.paragraph_format.line_spacing = 1.0
                    p.paragraph_format.keep_with_next = row_no == 0
                    for run in p.runs:
                        run.font.name = "Arial"
                        run.font.size = Pt(font_size)
                        run.bold = row_no == 0
        return t

    def figure(filename, caption):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.keep_with_next = True
        p.add_run().add_picture(str(OUT / filename), width=Cm(16.2))
        p = doc.add_paragraph(caption)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(4)
        for run in p.runs:
            run.font.name = "Arial"
            run.font.size = Pt(10)

    heading("Условие")
    paragraph(
        "Цель работы. Расширить проект ЛР 1 анализом сходства сдач и воспроизводимой оценкой методов. Освоить потоковую обработку JSONL, tokenize, AST, профилирование и оценку качества на корпусе с известным происхождением примеров."
    )
    paragraph(
        "Этап А: поток read → validate → features, токеновые 3-граммы, Jaccard, исключение разрешённого шаблона, исходные строки evidence, сервис сравнения и top-k. Этап Б: два метода, порог ручного разбора, метрики, сравнение полного перебора с индексом и нагрузочные измерения."
    )
    paragraph(
        "Траектория: Backend. Выполнены основной вариант и углубление Backend: версионируемый индекс, инкрементальное обновление и проверка устаревшего кеша. AST добавлен как второй метод оценки качества. Сходство не является решением о нарушении."
    )
    heading("Программное и аппаратное обеспечение")
    env = data["reproducibility"]
    table(
        ["Компонент", "Характеристики"],
        [
            ("Python", env["python"].splitlines()[0]),
            ("ОС", env["platform"]),
            ("Процессор", env["processor"]),
            ("Проверки", "pytest, mypy strict, ruff"),
            (
                "Воспроизводимость",
                f"seed={env['seed']}; по {env['repeats']} повтора; версии пакетов в results.json",
            ),
        ],
    )
    paragraph(
        "Исходные данные: 60 синтетических сдач по двум заданиям и 438 размеченных пар. Реальные работы студентов не используются. Файлы корпуса, происхождения, разбиения и конфигурации находятся в data/lr2/."
    )

    heading("Метод решения", True)
    for line in [
        "JSONLSource → parse_submission → Submission",
        "→ FeatureCache → CodeFeatures с исходными координатами",
        "→ InMemoryFeatureIndex: документы и postings признаков",
        "→ SimilarityService: допустимые кандидаты → Jaccard → top-k",
        "→ PairReport: score, evidence обеих сдач, шаблон, версии, review_required",
    ]:
        paragraph(line, "code")
    paragraph(
        "Token baseline исключает комментарии и служебные токены. Из оставшихся токенов формируются последовательные тройки; для Jaccard используется множество уникальных троек. При пустом объединении score равен null, при одном пустом множестве и другом непустом равен 0. Неверный Python получает processing_error, а код не исполняется."
    )
    paragraph(
        "Сначала строятся окна с координатами, затем исключаются окна, пересекающие точные строки разрешённого шаблона. Если удалить токены шаблона заранее, соседями могли бы стать участки, которые в исходнике не соседствовали. Номера строк сохраняются, включая многострочные литералы."
    )
    paragraph(
        "Второй метод строит AST, последовательно нормализует имена и сравнивает множества поддеревьев через тот же Jaccard. Признак AST содержит тип узла и ast.dump без координат; исходный диапазон узла хранится отдельно. Это структурное представление, а не доказательство эквивалентного поведения."
    )
    paragraph(
        "Сравниваются только разные студенты одного задания. Версии одного студента хранятся под разными id, но исключаются из межстуденческого top-k. Положительный score из полного перебора сохраняется в индексе: кандидат имеет хотя бы один общий признак. Нулевые и неопределённые результаты индекс может не возвращать."
    )

    heading("Описание программы и выполненные требования", True)
    table(
        ["Модуль", "Ответственность"],
        [
            (
                "features.py / templates.py",
                "Токены, вхождения 3-грамм, AST, исключение шаблона и исходные диапазоны",
            ),
            (
                "similarity.py",
                "Написанная автором функция Jaccard с явным None для пустого объединения",
            ),
            (
                "comparison.py",
                "Конфигурация, кеш признаков, правила допустимых пар, PairReport и evidence обеих сторон",
            ),
            (
                "feature_index.py",
                "Протокол хранилища и in-memory индекс с postings, generation и fingerprint",
            ),
            (
                "pipeline.py",
                "Ленивый read → validate → features; ошибки строк не останавливают импорт",
            ),
            (
                "similarity_service.py",
                "Импорт, сравнение, top-k, фильтры, инкрементальная замена признаков",
            ),
            (
                "corpus.py / __main__.py",
                "Проверка внешней конфигурации и независимый CLI-адаптер",
            ),
            (
                "evaluation.py",
                "Матрица ошибок, precision, recall, F1, отказы и выбор порога",
            ),
            (
                "benchmarks/\nbuild_lr2_corpus.py",
                "Воспроизводимая генерация корпуса и размеченных пар",
            ),
            (
                "benchmarks/\nrun_lr2.py",
                "Фиксированная оценка, сравнение индекса с full, профиль и замеры",
            ),
        ],
    )
    paragraph(
        "Сервис не зависит от HTTP и ORM; конкретный индекс и кеш передаются через конструктор. Контракт отчёта ЛР 1 сохранён. Для пар используется отдельная неизменяемая модель PairReport: основания относятся к обеим исходным сдачам."
    )
    paragraph(
        "Ключ кеша: SHA-256 полной сдачи и хеш конфигурации вместе с Assignment. Поэтому смена кода, метода, шаблона или его версии меняет ключ. Upsert удаляет старые postings; смена конфигурации без перестроения обнаруживается до поиска. Fingerprint и версия индекса сохраняются в index_manifest.json."
    )

    heading("Проверки и воспроизводимый запуск", True)
    paragraph(
        f"Результат проверки: {validation['tests']} тестов проходят. mypy src tests benchmarks и ruff check . завершаются без ошибок. Тесты ЛР 1 продолжают проходить; проверка установки без editable-режима выполнена отдельно."
    )
    table(
        ["Набор", "Основные сценарии"],
        [
            (
                "test_features / test_similarity",
                "Токены, синтаксис, 3-граммы, многострочные координаты, пустые и частично общие множества",
            ),
            (
                "test_lr2_features",
                "Повторы вхождений, шаблон, отсутствие ложных соседств, AST и переименование",
            ),
            (
                "test_similarity_service",
                "Self-match, другой студент/задание, версии, top-k, evidence, обновление индекса и кеша",
            ),
            (
                "test_lr2_evaluation",
                "Отсутствие утечки семейств, контроль хешей, метрики с отказами, CLI, полнота кандидатов",
            ),
        ],
    )
    heading("Команды проверки")
    for line in [
        'python -m pip install -e ".[dev]"',
        "python -m pytest",
        "python -m mypy src tests benchmarks",
        "python -m ruff check .",
        "python benchmarks/build_lr2_corpus.py",
        "python benchmarks/run_lr2.py",
        "python -m school_lab compare --corpus data/lr2/submissions.jsonl",
        "  --assignments data/lr2/assignments.json --config data/lr2/config_token.json",
        "  --submission-id family-00-base --top-k 5 --output docs/lr2/demo.json",
    ]:
        paragraph(line, "code")
    paragraph(
        "Последние три строки образуют одну команду. В CLI импорт повреждённой строки отражается с её номером; корректные строки продолжают обрабатываться. Источник закрывается при завершении, ошибке потребителя и раннем закрытии генератора."
    )

    heading("Корпус и оценка качества", True)
    paragraph(
        "Корпус содержит 12 семейств исходных решений двух заданий. Для каждого сохранены исходник, точная копия, вариант с форматированием и комментариями и вариант с переименованием. Дополнительно включены разрешённые шаблоны, пустой, короткий и синтаксически неверный код."
    )
    paragraph(
        "В tuning входят 36 сдач и 306 пар, в evaluation — 24 сдачи и 132 пары. Семейства не пересекаются; пары создаются внутри задания и split. Разметка derivation_relation фиксирует происхождение вариантов, template_only выделяет пары с одним разрешённым шаблоном. AI-декларация не используется как метка."
    )
    paragraph(
        "Для каждого метода порог выбран по максимальному F1 только на tuning; при равенстве берётся больший порог. Для обоих методов получился порог 1.0. Затем пороги заморожены и применены к одному evaluation-набору."
    )
    rows = []
    for method in ("token", "ast"):
        m = data["methods"][method]["evaluation"]
        rows.append(
            (
                method,
                f"{m['tp']}/{m['fp']}/{m['fn']}/{m['tn']}",
                f"{m['precision']:.3f}",
                f"{m['recall']:.3f}",
                f"{m['f1']:.3f}",
                f"{m['abstentions']}/132",
            )
        )
    table(["Метод", "TP/FP/FN/TN", "Precision", "Recall", "F1", "Отказы"], rows, 9)
    figure(
        "quality.png",
        "Рисунок 1. Качество и доля неопределённых результатов на evaluation",
    )
    paragraph(
        "Матрица и P/R/F1 считаются для определённых результатов. Доля отказов приводится отдельно; operational recall также учитывает положительные отказы как ненайденные случаи. В этом корпусе положительных отказов нет. Единичный F1 AST относится только к искусственному учебному набору."
    )

    heading("Разбор ошибок", True)
    selected = []
    seen = set()
    for error in errors["evaluation_errors"]:
        family = error["left_id"].rsplit("-", 1)[0]
        if family not in seen:
            selected.append(error)
            seen.add(family)
        if len(selected) == 2:
            break
    for i, error in enumerate(selected, 1):
        paragraph(
            f"Случай {i}. {error['left_id']} и {error['right_id']}. Это варианты одного исходного решения, derivation_relation=true. Token score={error['score']:.4f} при пороге {error['threshold']:.1f}: ложный отрицательный результат. Переименование меняет сразу несколько троек с именами. AST-нормализация на этих парах сохраняет совпадение, но не решает задачу установления авторства."
        )
    paragraph(
        "Случай 3. Две независимо добавленные записи с разрешённым шаблоном from typing import Iterable. Наивный token-метод без исключения шаблона даёт score=1.0 и ложный сигнал при любом выбранном пороге не выше 1. После исключения шаблона обе стороны пусты: score=null, review_required=false. Это диагностическая ошибка наивного метода, а не ошибка исправленного анализатора на evaluation."
    )
    paragraph(
        f"Всего на evaluation обнаружено {data['error_count']} ошибок token-метода; детали всех пар и их score сохранены в error_analysis.json. Ошибки группируются по переименованным вариантам. Шаблонный диагностический случай сохранён отдельно, чтобы не смешивать его с финальной матрицей ошибок."
    )
    paragraph(
        "Высокое сходство независимых простых программ возможно из-за общей структуры задания. Низкий score также не исключает общего происхождения. Поэтому review_required означает только необходимость ручного разбора, а автоматический вывод о санкции отсутствует."
    )

    heading("Производительность", True)
    paragraph(
        "Нагрузочные данные отделены от корпуса качества. Для 100, 1000 и 5000 записей используется 100 семейств токенов с равномерным распределением. На каждом размере выполнены три запуска; приведены медианы. Время — perf_counter, память — peak tracemalloc при полном построении индекса. Время построения измеряется под tracemalloc, время запросов отдельно без него."
    )
    rows = [row for row in data["performance"] if row["kind"] != "dense"]
    table(
        ["Сдач", "Сборка мс", "Пик МиБ", "Full мс", "Index мс", "Ускорение"],
        [
            (
                r["size"],
                f"{r['median']['build_ms_tracemalloc']:.1f}",
                f"{r['median']['peak_mib']:.2f}",
                f"{r['median']['full_ms']:.2f}",
                f"{r['median']['indexed_ms']:.2f}",
                f"{r['speedup']:.1f}x",
            )
            for r in rows
        ],
        9,
    )
    figure(
        "search_time.png",
        "Рисунок 2. Медиана времени 20 запросов для разреженного нагрузочного корпуса",
    )
    paragraph(
        "Для 5000 записей полный перебор выполняет 99 980 сравнений на 20 запросов, индекс — 980. Полнота кандидатов с положительным score равна 1.0 на размерах 1000 и 5000; потерь нет. При 100 записях каждая семья представлена одним документом, положительных кандидатов нет и recall не определён."
    )
    paragraph(
        "Для полного сравнения всех неупорядоченных пар число проверок равно N(N−1)/2: 4 950, 499 500 и 12 497 500. В замере используются 20 запросов, а не все пары. Результаты не характеризуют произвольный реальный корпус."
    )

    heading("Память и профилирование", True)
    figure(
        "memory.png",
        "Рисунок 3. Пиковая память при потоковом импорте и построении полного индекса",
    )
    paragraph(
        "Построчное чтение не делает весь процесс константным по памяти. Индекс хранит сдачи, вхождения, множества признаков и postings; кеш тоже растёт с числом версий. В измеренном диапазоне расход близок к линейному. tracemalloc отражает выделения Python, а не полный RSS процесса."
    )
    profile = data["profile"]
    table(
        ["Вариант", "Медиана на 190 парах"],
        [
            (
                "Повторная токенизация обеих сторон каждой пары",
                f"{profile['slow_median_ms']:.2f} мс",
            ),
            (
                "Одно извлечение признаков на документ",
                f"{profile['cached_median_ms']:.2f} мс",
            ),
        ],
    )
    paragraph(
        f"cProfile выявил повторный разбор исходников. На 20 документах предварительное вычисление признаков ускорило сравнение в {profile['speedup']:.1f} раза; списки всех 190 score до и после совпадают. Профиль сохранён в profile.txt, все три повтора — в results.json."
    )
    dense = next(row for row in data["performance"] if row["kind"] == "dense")
    paragraph(
        f"Контроль на плотном корпусе из 1000 записей: full {dense['median']['full_ms']:.2f} мс, index {dense['median']['indexed_ms']:.2f} мс, отношение {dense['speedup']:.2f}x. Оба выполняют 19 980 сравнений. При общем признаке почти у всех документов индекс не сокращает кандидатов и заметного выигрыша не гарантирует."
    )

    heading("Ограничения и вывод", True)
    for text in [
        "Корпус маленький и синтетический. Пары зависимы: одна сдача участвует в нескольких сравнениях. Метрики нельзя переносить на реальные студенческие работы.",
        "Шаблон определяется точными строками; изменение форматирования шаблона может потребовать новой политики. При смене шаблона нужно пересчитать признаки и версию конфигурации.",
        "AST-нормализация использует общую таблицу имён без полноценного анализа областей видимости. Совпадение поддеревьев не доказывает семантическую эквивалентность; построение dump больших поддеревьев может быть дорогим.",
        "Хранилище и кеш находятся в памяти. Конкурентность, HTTP и постоянное хранение относятся к следующим работам. В худшем случае индекс возвращает почти весь корпус.",
        "Top-k индекса может быть короче k: он не дополняется нулевыми совпадениями. Отсутствие кандидатов и processing_error следует учитывать отдельно от низкого сходства.",
    ]:
        paragraph(text)
    heading("Использование ИИ")
    paragraph(
        "Токенизация, token_trigrams и Jaccard, а также исходные тесты написаны автором в учебном формате с подсказками и проверкой ИИ. По прямой просьбе автора Codex завершил вхождения и evidence, шаблоны, AST-метод, сервис, индекс, кеш, дополнительные тесты, синтетический корпус, эксперименты и этот отчёт. Подробное разделение вклада находится в AI_USAGE.md."
    )
    heading("Вывод")
    paragraph(
        "Реализован воспроизводимый Backend-сервис сравнения. Полный перебор служит эталоном для проверки отбора кандидатов. Индекс сокращает число сравнений на разреженных данных, а его эффект зависит от корпуса. Проверки подтверждают корректность evidence, разбиения и обновления кеша. Сходство остаётся основанием для ручного разбора."
    )

    doc.core_properties.title = (
        "Лабораторная работа 2 Анализ сходства и оценка качества"
    )
    doc.core_properties.subject = "Backend основной вариант и версионируемый индекс"
    doc.core_properties.comments = (
        "Оформлено по образцу отчёта ЛР 1. Вклад ИИ описан в AI_USAGE.md."
    )
    target = ROOT / "docs" / "LR2_report.docx"
    doc.save(target)
    # python-docx может пересериализовать неизменённые служебные XML.
    # Возвращаем исходные байты всех частей вне явно изменяемых слотов.
    mutable = {
        "word/document.xml",
        "word/_rels/document.xml.rels",
        "docProps/core.xml",
        "[Content_Types].xml",
    }
    temporary = target.with_suffix(".tmp.docx")
    with (
        ZipFile(ROOT / "docs" / "LR1_report.docx") as reference,
        ZipFile(target) as current,
        ZipFile(temporary, "w") as result,
    ):
        for item in current.infolist():
            if item.filename in reference.namelist() and item.filename not in mutable:
                payload = reference.read(item.filename)
            else:
                payload = current.read(item.filename)
            result.writestr(item, payload)
    temporary.replace(target)
    print(target)


if __name__ == "__main__":
    build()
