FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/secretary
COPY pyproject.toml alembic.ini ./
COPY tg_secretary ./tg_secretary
COPY migrations ./migrations
RUN pip install --no-cache-dir . && useradd --uid 10001 --no-create-home secretary
USER secretary
CMD ["python", "-m", "tg_secretary.app", "serve"]
