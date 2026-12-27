# Архитектура и исходный код

В основной рабочей копии находятся инженерные документы и OpenSpec. В отдельном worktree `.worktrees/telegram-business-mvp/` на ветке `feature/telegram-business-mvp` лежит незакоммиченный прототип. На момент аудита обе ветки указывали на `03f5d18`. Обычный diff между ветками пропускает эти файлы. Для инвентаризации используй `git worktree list` и `git -C .worktrees/telegram-business-mvp status --short -uall`.

| Существующий компонент прототипа | Файлы относительно worktree |
| --- | --- |
| Точка входа, aiogram, нормализация update, долговечный poller и обработчики очереди | `tg_secretary/app.py`, `telegram.py`, `runtime.py` в том же пакете |
| Ограниченный контекст, схема черновика Qwen, настройки и приватные команды | `tg_secretary/qwen.py`, `config.py`, `admin.py` |
| Хранение с psycopg, очередь и миграции | `tg_secretary/store.py`, `migrations/versions/0001_foundation.py`, `0002_owner_work.py` |
| Сборка и проверки | `pyproject.toml`, `Dockerfile`, `compose.yaml`, `scripts/verify-local-postgres.py`, `tests/` |

После согласования V1 исполнитель сверяет эти компоненты и переносит подходящие части вместе с тестами. Целевая архитектура — модульный монолит с PostgreSQL, SQLAlchemy и Alembic. При переносе нужны проверка совместимости схемы и отделение устаревших команд, адаптеров рабочих сервисов, рассылок и счетов. Расширения V1 включают клиентскую память, карточки, передачу контекста и базу знаний. Состояние реализации проверяется по каждой задаче. [Дизайн V1](../openspec/changes/tg-ai-secretary-v1/design.md)
