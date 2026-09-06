# Идемпотентность webhook

## Stable identity

Официальный объект Update не документирует единый top level `update_id`. Фактические production payload до cutover это подтверждают. Поэтому key строится из наиболее сильного идентификатора конкретного типа:

- `message_created` – `message.body.mid`, официальный ID сообщения;
- `message_callback` – `callback.callback_id`, официальный ID callback;
- `bot_started` – композиция `user_id`, `chat_id` и top level `timestamp`, потому что отдельного ID у этого типа нет.

В базе хранится `event_key = max:` плюс SHA-256 от namespace, типа и source identity. Оригинальный opaque source ID хранится отдельно для message и callback, но никогда не выводится status CLI. Для `bot_started` source ID равен null.

Canonical payload сериализуется с отсортированными ключами без лишних пробелов. Его SHA-256 хранится рядом с event key.

## Решение для повтора

Unique primary key в SQLite обеспечивает один ledger row на logical event.

- Тот же key и тот же hash – valid duplicate, HTTP 200, счётчик `duplicates` увеличивается, новая работа не создаётся.
- Тот же key и другой hash – conflict, HTTP 409, исходный payload не заменяется. В bounded conflict record сохраняются только hashes, время и число повторов.
- Другой key – новое событие.

Эта проверка выполняется внутри `BEGIN IMMEDIATE` transaction, поэтому параллельные одинаковые POST не создают две работы.

## Типы материалов

Text, voice, photo, обычная команда, document, location и sticker внутри `message_created` используют один message ID. Поэтому повтор всего Update не добавляет повторный текст, voice-файл, photo-файл или ответ о неподдерживаемом вложении.

Photo content hash в старом intake остаётся дополнительной защитой, но event-level ledger больше не полагается на него. Voice и text, у которых раньше не было защиты, теперь блокируются до повторного входа в handler.

Callback защищён по `callback_id`. Повтор нажатия после restart не собирает второй кейс и не повторяет owner action.

## Граница exactly once

В нормальном выполнении, при повторе во время `processing` и при повторе после restart бизнес-handler запускается один раз.

SQLite ledger и файловый `cases/` не являются одной общей транзакционной системой, а вызов MAX API является внешним действием. Поэтому математически гарантировать exactly once во всех точках SIGKILL без transactional outbox невозможно.

P0.7B выбирает fail closed правило:

- crash до `mutation_started` безопасно возвращает событие в `accepted`;
- crash после `mutation_started` не вызывает handler повторно и переводит событие в terminal `ambiguous`;
- attachment network failure повторяется только потому, что все скачанные части сначала staged и до ошибки ни один attachment не записан.

Таким образом неоднозначное внешнее действие не повторяется молча. Полное объединение business mutation, file projection и outbound outbox относится к отдельному архитектурному этапу, а не маскируется заявлением о невозможной атомарности. P0.7C в этой работе не выполняется.
