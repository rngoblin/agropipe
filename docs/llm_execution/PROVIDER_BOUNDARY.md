# Provider boundary

## Интерфейс

`LLMProvider.execute(request, inputs) → ProviderResponse`

`request` – сериализуемый application‑owned `LLMRequest`. `inputs` –
гидратированный immutable runtime snapshot: prompt text, bytes входных
artifacts и ordered media. Он не сохраняет provider objects и не меняет
manifest.

Normalized `ProviderResponse` содержит status, provider, model, output text,
usage, error category, безопасное диагностическое представление response.

## Adapter может

* выполнять transport к одному provider;
* собирать provider request из prompt, text artifacts и ordered media;
* кодировать multimodal blocks в provider‑специфичном формате;
* применять timeout из generation requirements;
* извлекать output text или structured payload;
* нормализовать token usage;
* переводить provider errors в timeout, rate limit, refusal, truncation или
  generic provider error;
* очищать диагностическое представление response от secrets и лишних данных.

## Adapter не может

* считать SCORE, cropcalc, урожайность, вегетацию или применимость;
* интерпретировать агрономический результат;
* добавлять, удалять или переписывать domain rules;
* выбирать schema, отличный от request;
* запускать `build_case.py`, renderer или PDF;
* менять case state machine и approval;
* публиковать `extraction.json` или `reasoning.json`;
* выполнять semantic validation;
* выбирать fallback provider;
* скрывать фактические provider и model;
* подменять отказ, truncation или malformed output пустым success;
* принимать либо возвращать provider SDK objects через application boundary.

## Ответственность executor

Executor выбирает один заранее переданный adapter, создаёт attempts,
применяет bounded retry policy, выполняет validation в заданном порядке,
проверяет case revision, сохраняет provenance и публикует accepted artifact.

Provider selection и fallback являются внешней явной policy. В P0.4 router,
automatic fallback и production configuration отсутствуют.

## Mock provider

`MockLLMProvider` не обращается к сети. Он возвращает существующие sanitized
fixtures для success и детерминированно моделирует invalid JSON, invalid
schema, semantic rejection, timeout, refusal, truncation, rate limit и
generic provider error. Его назначение – доказать границу до подключения
OpenAI или Anthropic.

## Будущий adapter

Следующий provider adapter должен реализовать только этот интерфейс и пройти
те же contract tests. Provider package, API key loading, model choice,
structured output dialect, image encoding и cost accounting появятся только
в отдельной задаче. Никакой такой зависимости P0.4 не добавляет.
