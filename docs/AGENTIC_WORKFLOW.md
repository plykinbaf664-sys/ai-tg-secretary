# Context Engineer, OneSpec и Superpowers

- Context Engineer отвечает за [структуру контекста](../README_CONTEXT_ENGINEERING.md), журнал решений и [политику распределения задач](AGENT_WORK_STYLE.md).
- Проектный `onespec` ведёт согласование и состояние в `openspec/changes/<id>/.onespec.yaml`. Проектный OpenSpec CLI создаёт и проверяет артефакты. Superpowers поддерживает план исполнения и независимую проверку.
- Coordinator передаёт Executor только ID, нужные артефакты и критерии. Supervisor получает diff и критерии без полной истории. Один Executor, один Supervisor, максимум два раунда исправлений по результатам FAIL. Обычная реализация использует минимально достаточную модель. Стоимость субагента по отдельности эта сессия не показала.

## Локальные команды

В PowerShell из корня проекта доступны локальные CLI. Команды меняют PATH только в текущем процессе.

```powershell
$tooling = Join-Path $PWD '.agent/tooling/node_modules/.bin'
$env:Path = "$tooling;C:\Program Files\Git\bin;$env:Path"
$env:OPENSPEC_TELEMETRY = '0'
onespec.cmd doctor . --scope project --platform codex --json
openspec.cmd validate telegram-business-mvp --strict
bash -c '. .agents/skills/onespec/scripts/onespec-env.sh && "$ONESPEC_BASH" "$ONESPEC_STATE" recover telegram-business-mvp'
```

По lockfile установка повторяется командой `npm.cmd --prefix .agent/tooling ci --ignore-scripts --no-fund --no-audit`. Superpowers взят из релиза v7.0.2, commit `22f0b463e7a5e579904dd6211a520321035526f7`. Размещены 15 папок навыков. Лицензия и точные зависимости находятся в `.agent/tooling/`. CLI и навыки установлены в рамках одного проекта, без регистрации глобальных hooks.

## Доказательства текущего этапа

- OneSpec doctor обнаружил оба навыка OneSpec, требуемые справочные файлы, локальный OpenSpec CLI и все шесть требуемых навыков Superpowers, missingSkills и missingFiles пусты.
- Свежий локальный Codex App Server вернул проектные `onespec`, `openspec-propose`, `brainstorming` и `subagent-driven-development` через `skills/list`, без ошибок сканирования.
- `openspec validate telegram-business-mvp --strict` прошёл после исправления замечаний к формату требований. Независимый Supervisor проверил черновик и нашёл уточнения по авторизации, Calendar и неопределённым внешним записям. Координатор внёс исправления.
- Реальный запуск и проверки Compose отсутствуют. [Состояние Windows-хоста](LOCAL_ENVIRONMENT.md)


Изолированная синтетическая спецификация smoke-observe-default прошла strict validation. Состояние OneSpec успешно восстановилось как proposal-ready с next_gate proposal-approval. Основное изменение дошло до того же шлюза, handoff сохранил шесть артефактов. Фаза исполнения требует согласования владельца.
