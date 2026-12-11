# Синтетическая матрица приёмки V1

Основная команда из корня рабочего дерева: `python -B scripts/verify-local-postgres.py`. Скрипт применяет миграцию до head, выполняет `alembic check` и запускает pytest с выделенной PostgreSQL. Имена ниже относятся к тестам в `tests/test_acceptance.py`, если рядом не указан другой файл.

| ID | Тест | Проверяемый результат |
| --- | --- | --- |
| V01 | `test_v01_scope_and_durable_series` | Только разрешённый вход сохранён и назначен серии. |
| V02 | `test_v02_v03_cards_and_small_talk` | Первая карточка содержит существенный контекст и явно обозначает источник. |
| V03 | `test_v02_v03_cards_and_small_talk` | Существенное продолжение создаёт карточку, благодарность её не создаёт. |
| V04 | `test_v04_v17_old_agreement_and_isolation` | Старая договорённость доступна на дальней странице и в краткой выборке. |
| V05 | `test_v05_combines_series_in_order_and_caps_wait` | Обе реплики входят в один вызов с устойчивым порядком. |
| V06 | `test_v06_v07_stale_evidence_and_tombstones` | Изменение версии отзывает черновик и зависимый факт. |
| V07 | `test_v06_v07_stale_evidence_and_tombstones` | Сохраняется отметка удаления, в том числе при поздней доставке оригинала. |
| V08 | `test_v08_deduplication_and_new_epoch` | Повтор и смена эпохи не дублируют сообщение, новый вход сохраняется. |
| V09 | `test_v09_reflection_before_api_result_is_reconciled` | Раннее отражение подтверждает единственный исходящий без новой серии или паузы. |
| V10 | `test_v10_manual_takeover_persists` | Ручной ответ отзывает черновик, перезапуск сохраняет паузу, resume снимает её. |
| V11 | `test_v11_v12_pause_independent_and_ingest_continues` | Пауза одного чата не закрывает другой чат. |
| V12 | `test_v11_v12_pause_independent_and_ingest_continues` | Глобальная пауза сохраняется после resume отдельного чата, вход сохраняется. |
| V13 | `test_v13_v14_rights_revalidated_each_time` | Отключение и недоступная проверка отзывают право отправки. |
| V14 | `test_v13_v14_rights_revalidated_each_time` | Отзыв can_reply, исключение чата и конец суток блокируют отправку. |
| V15 | `test_v15_error_is_manual_without_losing_history`, `test_transports.py` | Ошибка Qwen приводит к ручной эскалации с сохранением истории. |
| V16 | `test_v16_database_failure_leaves_offset_and_no_external_effect` | Ошибка транзакции при polling оставляет offset, повтор сохраняет вход. |
| V17 | `test_v04_v17_old_agreement_and_isolation` | Чужой текст с совпадающим ID сообщения отсутствует в выдержках. |
| V18 | `test_v18_injection_is_handled_locally`, `test_v18_authorization_named_recipient_scope_and_revocation`, `tests/test_policy.py` | Нет выпуска при попытке подмены политики, доказательства или допуска, категория и получатель проверяются. |
| V19 | `test_v19_v20_durable_notification_parts`, `test_v19_known_rejection_is_terminal_and_visible` в `test_additional_contracts.py` | Только проверенный личный чат, упорядоченные части, 429 допускает повтор, известный и неизвестный исходы видны. |
| V20 | `test_v19_v20_durable_notification_parts` | Подтверждённая часть пропускается при восстановлении, неизвестная блокирует следующие. |
| V21 | `test_v21_v22_threads_signature_pair_and_code_redaction`, `test_v21_v22_concurrent_handoffs_and_code_presentations` в `test_additional_contracts.py` | Подпись, атомарная идемпотентность, одна карточка и подтверждённая пара лид–чат. |
| V22 | `test_v21_v22_threads_signature_pair_and_code_redaction`, `test_v22_expired_link_cannot_create_context` | Неверная, чужая, погашенная и просроченная попытки не переносят контекст, значение кода из входа и правки не сохраняется. |
| V23 | `test_v23_partial_lead_and_unknown_source` | Частичный источник остаётся частичным, автономный Telegram-чат имеет неизвестный источник. |
| V24 | `test_v24_observe_never_sends` | Предложение сохраняется, клиентского разрешения на отправку нет. |
| V25 | `test_v25_approval_exact_proposal_callback_and_single_send`, `test_v25_fresh_input_and_expired_approval_rejected` | Ровно одна клиентская отправка точного текста, подделка, повтор, просрочка и новый вход блокируют старую. |
| V26 | `test_v26_autonomous_requires_flags_and_accepts_novel_neutral_question` | Закрыто до отдельного допуска, допустимый новый вопрос проходит, неподтверждённая услуга отклоняется. |
| V27 | `test_v27_recovery_preserves_mode_state_budget_and_unknown`, `test_restore.py` | Сохраняются режим, пауза, курсор, бюджет и неизвестный исход. Барьер восстановления останавливает прежние задачи и применяет удаления. |
| V28 | `test_v28_budget_reservation_before_provider_call`, `test_transports.py` | При лимите внешнего вызова нет, транспорт проверяет модель и использование токенов. |
| V29 | `test_v29_grounded_terms_and_ai_disclosure`, `test_v29_imports_only_approved_profile_rows` в `test_additional_contracts.py` | Подтверждённая фраза доступна после утверждения, первый ответ представляет ИИ. |
| V30 | `test_v30_escalation_local_card`, `test_slow_model_does_not_block_revocation_and_takeover` | Основание и следующий шаг отображаются владельцу, отзыв и перехват отменяют ожидающий результат. |

Дополнительные проверки покрывают роли БД, нормализацию Telegram-полей, точный транспорт Qwen на синтетической фикстуре, конкурентный Threads handoff и реальное восстановление логической копии PostgreSQL на loopback. Проверки Telegram на аккаунтах, Qwen на реальном workspace, Linux LUKS, возрастных ключей `age` и запуск Compose требуют других заранее подготовленных сред. Конкретные результаты запуска указываются в отчёте выполнения.
