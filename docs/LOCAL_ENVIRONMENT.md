# Локальная среда

Подтверждено на этом хосте: Windows 10 Pro 21H2, build 19044. Docker, Compose и доступная PostgreSQL CLI не обнаружены. WSL executable отвечает справкой на команды статуса и дистрибутивов. Готовность WSL 2 не подтверждена. Текущий Docker Desktop для Windows 10 требует 22H2 build 19045 и WSL 2.1.5+ для WSL backend. [Docker Desktop требования](https://docs.docker.com/desktop/setup/install/windows-install/)

Вариант для разработки: синтетические проверки на текущем Python-хосте и интеграционные PostgreSQL/Compose проверки на совместимом Windows/Linux runner. Вариант для локального Compose: согласовать обновление Windows и включение или обновление WSL 2, проверить виртуализацию и затем установить Docker Desktop per-user, когда требования выполнены. Системные изменения и перезапуск не выполнялись.

Критерии готовности хоста после подготовки: `wsl --version` показывает совместимую версию (для WSL backend), `docker version` видит клиента и сервер, `docker compose version` работает. Затем проверить миграцию и Compose на синтетической базе. Эти проверки пока BLOCKED на текущем хосте. Для реализации в OBSERVE доступы реальных аккаунтов не нужны.

