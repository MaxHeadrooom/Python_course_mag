# Backend 1.0 — передача проекта

## Схема данных

| Таблица | Назначение и ограничения |
|---|---|
| submissions | Неизменяемый payload и hash исходной версии; занятый id не перезаписывается |
| analysis_jobs | Идентичность анализа, статусы, ключ запроса, snapshot RetryPolicy и durable next_run_at |
| execution_attempts | PK(job_id, attempt_no); история выполнений, interrupted и длительности |
| analysis_reports | UNIQUE(job_id); один канонический итоговый результат, атомарно с succeeded |
| teacher_decisions | FK(report_id); отдельная история ручных решений и опубликованный feedback |

Миграции: 0001_saved_analysis → 0002_execution_attempts → 0003_teacher_decisions. Alembic upgrade выполняется отдельным Compose-сервисом migrate; API зависит от его успешного завершения. SQLAlchemy создаёт новую AsyncSession на каждую операцию.

```mermaid
erDiagram
  submissions ||--o{ analysis_jobs : submitted
  analysis_jobs ||--o{ execution_attempts : executes
  analysis_jobs ||--o| analysis_reports : canonical_result
  analysis_reports ||--o{ teacher_decisions : human_review
```

## Переходы и окна отказа

Pending → running → succeeded/failed/cancelled/timed_out; pending также можно отменить. Transient-отказ с оставшимся бюджетом закрывает execution и переводит тот же job в pending с next_run_at. Новый вызов ждёт cleanup предыдущего исполнения даже при backoff=0. Permanent, invalid_code/schema и timeout не повторяются автоматически. По умолчанию max_attempts=3 включает первый вызов.

Startup восстанавливает pending; у незаконченного running сохраняет execution=interrupted. Recovery-safe анализатор получает новую execution того же job в пределах бюджета; остальные получают failed/interrupted. Завершённые попытки не переписываются. Анализаторы должны быть без внешних эффектов либо иметь собственный безопасный идемпотентный протокол.

Отчёт и succeeded записываются одним commit. При ошибке доставки повторяются те же job/execution/report, не вычисление. Если процесс остановлен до записи, новый безопасный запуск может повторить вычисление. Если commit прошёл, а подтверждение потеряно, повтор возвращает уже сохранённое состояние. Стабильный report_id и UNIQUE(job_id) исключают второй канонический отчёт. Реальные тесты используют os._exit в обоих окнах и повторные crash до исчерпания бюджета.

Это durable очередь одного процесса, а не distributed lease/outbox. Advisory lock исключает второго владельца схемы. После конечного отказа PostgreSQL intake прекращается, ресурсы освобождаются, нужен явный restart. /live может оставаться 200 при /ready=503. Нет exactly-once внешних побочных эффектов.

## Решение преподавателя

TeacherDecision — frozen-модель и отдельная SQL-таблица, не поле AnalysisReport. Только защищённый POST создаёт решение. Teacher_id берётся из Principal; произвольные teacher_id/score/outcome в сдаче не дают прав. Проверяется доступ к assignment отчёта. Policy_violation требует непустое rationale на уровне API, модели и БД.

Новое решение добавляется, а не обновляет предыдущее. Переданный клиентом decision_id делает повтор POST идемпотентным; другой payload даёт conflict. Без id создаётся новая запись. StudentFeedback публикует только decision_id, report_id, outcome, feedback и created_at. Внутренние rationale/teacher_id студенту не передаются. Это учебная политика публикации; анализатор не принимает человеческое решение.

## Контейнеры и зависимости

Dockerfile собирает wheel в отдельном этапе и устанавливает его в runtime. В runtime нет исходного Git checkout, локальных env, токенов и тестов. Образ Python и PostgreSQL закреплён digest-ами, runtime/test зависимости — точными версиями requirements/. Обновление выполняется осознанно с повтором проверок; команда benchmarks/lock_dependencies.py делает snapshot текущего подготовленного developer-окружения для Python 3.13/Linux.

Compose передаёт DB_PASSWORD окружением, auth.json — read-only bind mount, API работает с uid 10001 и read-only rootfs. Нужны исходники, Docker и Python для генератора; первые pull/build используют сеть. Baseline после сборки не использует внешнюю модель или облачный API. Тестовый target содержит dev-зависимости и синтетические данные; его результаты не выдаются за чистое окружение другого человека.

Для существующего тома запускай те же имя проекта и локальные секреты. Изменение пароля в env не меняет пароль уже созданного PostgreSQL-пользователя. `down` сохраняет том; удаление тома не входит в обычные инструкции запуска.

## Эксплуатация

Команды выполняются из корня репозитория:

```powershell
docker compose --env-file data/local/backend.env -p school-lab-lr3 ps
docker compose --env-file data/local/backend.env -p school-lab-lr3 logs --tail 50 api
docker compose --env-file data/local/backend.env -p school-lab-lr3 restart api
docker compose --env-file data/local/backend.env -p school-lab-lr3 up -d --wait api
```

JSON-журнал содержит correlation_id/job_id/attempt_no/status/duration_ms/error_code/analyzer_version. Не включаются полный код, токены и тексты произвольных исключений. /diagnostics ограничен заданиями teacher. /reports/{id}/feedback не раскрывает внутреннее обоснование. При обращении за помощью передавай безопасный job_id и код ошибки, не backend.env/auth.json.

Для резервной копии PostgreSQL можно использовать pg_dump внутри db и скопировать архив в игнорируемый локальный каталог:

```powershell
docker compose --env-file data/local/backend.env -p school-lab-lr3 exec -T db pg_dump -U school_lab -d school_lab -Fc -f /tmp/school_lab.dump
docker compose --env-file data/local/backend.env -p school-lab-lr3 cp db:/tmp/school_lab.dump data/local/school_lab.dump
```

Восстановление сначала проверяется в новой отдельно созданной БД через pg_restore; рабочая БД автоматически не очищается и не восстанавливается поверх существующих записей. Сам архив содержит работы и решения, поэтому его нельзя включать в Git.

## Что подтверждено и что ожидается

Автоматические результаты находятся в docs/lr4/: исходники и установленный wheel, реальные unit/integration на PostgreSQL, Linux-контейнер, новый процесс API и сохранённая история после рестарта, проверка логов/образа на секреты. Workflow CI подготовлен, но его remote run до push не заявляется.

Отдельная проверка другим студентом/преподавателем пока ожидается. Автор подтвердил, что передаст инструкцию одногруппнику. [PEER_CHECK.md](PEER_CHECK.md) даёт точные команды, а verify_release.py сохраняет commit, имя/псевдоним со слов проверяющего, подтверждение чистого окружения и фактический HTTP-сценарий. Это не автоматическое удостоверение личности. До получения файла её нельзя отмечать выполненной.

Масштаб: учебный сервис одного процесса и ограниченного числа параллельных анализов. Нет управления аккаунтами, distributed failover, политики retention и безопасного выполнения чужого Python. Код сдачи не запускается. Similarity/review_required — основания для ручного разбора; нарушение определяет только преподаватель с обоснованием.
