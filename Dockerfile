FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS wheel
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /build
RUN python -m pip install --no-cache-dir setuptools==84.2.1 wheel==0.48.0 packaging==26.3
COPY pyproject.toml ./
COPY src ./src
RUN python -m pip wheel --no-deps --no-build-isolation --wheel-dir /wheels .

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements/runtime.txt /requirements/runtime.txt
RUN python -m pip install --no-cache-dir -r /requirements/runtime.txt
COPY --from=wheel /wheels /wheels
RUN python -m pip install --no-cache-dir --no-deps /wheels/*.whl && python -m pip check
COPY alembic.ini ./
COPY alembic ./alembic
COPY data/lr2/assignments.json ./data/lr2/assignments.json
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=3s --timeout=2s --start-period=5s --retries=20 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=1).read()"]
CMD ["python", "-m", "uvicorn", "school_lab.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]

FROM runtime AS tests
USER root
COPY requirements/test.txt /requirements/test.txt
RUN python -m pip install --no-cache-dir -r /requirements/test.txt && python -m pip check
COPY tests ./tests
COPY benchmarks ./benchmarks
COPY examples ./examples
COPY data ./data
COPY pyproject.toml ./
RUN chown -R 10001:10001 /app
USER 10001:10001
HEALTHCHECK NONE
CMD ["python", "-m", "pytest", "-q", "--tb=short"]
