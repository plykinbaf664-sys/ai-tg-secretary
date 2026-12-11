# Архитектура и исходный код

В основной рабочей копии находятся инженерные документы и OpenSpec. В отдельном worktree `.worktrees/telegram-business-mvp/` на ветке `feature/telegram-business-mvp` лежит незакоммиченный прототип. На момент аудита обе ветки указывали на `03f5d18`. Обычный diff между ветками пропускает эти файлы. Для инвентаризации используй `git worktree list` и `git -C .worktrees/telegram-business-mvp status --short -uall`.

| Существующий компонент прототипа | Файлы относительно worktree |
| --- | --- |
| Точка входа, aiogram, нормализация update, долговечный poller и обработчики очереди | `tg_secretary/app.py`, `telegram.py`, `runtime.py` в том же пакете |
| Ограниченный контекст, схема черновика Qwen, настройки и приватные команды | `tg_secretary/qwen.py`, `config.py`, `admin.py` |
| Хранение с psycopg, очередь и миграции | `tg_secretary/store.py`, `migrations/versions/0001_foundation.py`, `0002_owner_work.py` |
| Сборка и проверки | `pyproject.toml`, `Dockerfile`, `compose.yaml`, `scripts/verify-local-postgres.py`, `tests/` |

## Реализация V1

Рабочая копия V1 находится в ветке feature/tg-ai-secretary-v1, каталог .worktrees/tg-ai-secretary-v1 относительно основного репозитория. Следующие пути указаны относительно этой рабочей копии.

| Участок | Файлы |
| --- | --- |
| Запуск и настройка | tg_secretary/app.py, config.py, .env.example |
| Приём событий, транзакции и память | telegram.py, runtime.py, store.py, schema.py, context.py в пакете tg_secretary; migrations/versions/v1_foundation.py |
| Вызов Qwen и отправка | tg_secretary/qwen.py, policy.py, work.py, profile.py |
| Команды, карточки и handoff | tg_secretary/admin.py, cards.py, handoff.py |
| Удаление и восстановление | tg_secretary/erase.py, restore.py, scripts/ |
| Развёртывание и синтетическая проверка | compose.yaml, Dockerfile, tests/, scripts/verify-local-postgres.py |

Рабочий процесс объединяет aiogram, HTTP-вход Threads и обработку очередей. Состояние хранится в PostgreSQL через SQLAlchemy. Статус технической приёмки и внешних испытаний находится в индексе проекта.
