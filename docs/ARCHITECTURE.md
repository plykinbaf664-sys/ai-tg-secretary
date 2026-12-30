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

## Пилот Revenue OS

Ветка `feature/revenue-os-secretary-integration` расширяет существующий Runtime. Пилотные задачи синхронизации живут рядом с состоянием чата. Настоящий клиент Revenue читает активный каталог из NeuroSeller и передаёт структурированные факты к общему PostgreSQL. Секретарь проверяет допуск перед его существующим вызовом транспорта. Переписка, карточки, разрешение Qwen, транспортное окно, локальный владелец и правила удаления остаются в V1.

Для возобновления после ручного вмешательства владелец снимает общую блокировку `release` по текущей ревизии, затем выполняет `/resume <ID чата>` в секретаре. Отказ клиента закрывает контакт локально и в Revenue. Роль продаж использует единое состояние, чтобы подготавливать реактивацию. Она не использует Telegram-токен секретаря. Подключение обоих агентов к боевым отправкам и изменение Timeweb не входят в пилот. [Дизайн V1](../openspec/changes/tg-ai-secretary-v1/design.md)

## Владение диалогом Revenue OS

При включённой интеграции секретарь принимает допустимые входящие через текущий Business Runtime и свою локальную очередь. Revenue OS 024 хранит владельца диалога и ограничения независимо от локальной истории. Для обращения к Qwen Runtime требует актуального назначения Секретарю и совпадения последнего входящего. Для клиентской отправки он также требует одноразового допуска актуальной ревизии и каталога. Любой исходящий общего аккаунта проверяется по области сообщения через Revenue OS. Если надёжного доказательства нет, чат переходит в ручную паузу. Переписка остаётся в PostgreSQL Секретаря.
