# Проверка релиза одногруппником

Нужны Git, Python 3.12+ и Docker с Linux containers. Первую сборку выполняй с доступом к Docker Hub/PyPI. Проверка рассчитана на новый checkout без прежнего venv, конфигурации и тома этого проекта.

Автор сначала отправляет commit и tag release-1.0 на GitHub. Затем проверяющий выполняет:

```powershell
git clone --branch release-1.0 https://github.com/MaxHeadrooom/Python_course_mag.git school-lab-release
cd school-lab-release
python examples/setup_backend.py
docker compose --env-file data/local/backend.env -p school-lab-peer up --build -d --wait api
python examples/verify_release.py --tester "имя или псевдоним" --clean-environment
docker compose --env-file data/local/backend.env -p school-lab-peer --profile checks build tests
docker compose --env-file data/local/backend.env -p school-lab-peer --profile checks run --rm tests
```

Ожидается: db healthy, migrate завершён с кодом 0, api healthy. Verify_release проверяет реальный HTTP-путь: студент отправляет синтетическую сдачу с AI-декларацией; анализатор сохраняет отчёт без TeacherDecision; teacher создаёт два решения; повтор idempotency не дублирует запись; student получает отчёт и публичный feedback; чужой доступ запрещён. Результат — `data/local/peer_verification.json`, без паролей и токенов.

В дополнение сохрани итоговую строку pytest и команду запуска в отдельный текстовый файл. При неуспехе напиши, какая команда и на каком шаге остановилась; не отмечай результат passed вручную. Параметр clean-environment — собственное подтверждение проверяющего, программа его независимо не удостоверяет.

Верни автору peer_verification.json и итоговую строку тестов. Backend.env/auth.json передавать не нужно. Автор добавит фактический результат к материалам лабораторной. Пока он не получен, внешний запуск остаётся pending, даже если локальные автоматические проверки прошли.

Остановка после проверки с сохранением созданного тома:

```powershell
docker compose --env-file data/local/backend.env -p school-lab-peer down
```
