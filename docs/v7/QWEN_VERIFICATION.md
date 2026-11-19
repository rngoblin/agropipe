# Qwen documentation verification — 2026-11-19

Public documentation reviewed without API credentials or inference. Intended account/workspace/region has not been selected or verified. No live transport is implemented in this slice.

| Topic | Evidence and implementation decision |
|---|---|
| Model and regions | Official model page lists `qwen4-max` (not preview), text/image/video input, 1M context and six regions. Singapore is described as International scope; Frankfurt and several other regions as Global. A region name alone is not a data-residency guarantee. |
| Thinking and pricing | Model page documents `enable_thinking`, `reasoning_effort` low/high/xhigh, default high and large default thinking budget. Singapore listed input/output prices are USD 1.5/4.5 per million tokens; output includes thinking. Explicit small bounds and verified usage reconciliation needed; no default maximum reasoning. |
| Rate limits | Page lists region/tier-dependent limits, including 5M TPM entry tier for Singapore. Actual account quota and concurrency unverified. |
| Image transport | Official vision examples use OpenAI-compatible Chat Completions, `image_url` content and workspace-scoped region endpoint. Prefer inline sanitized images over public customer URLs. Documented body limit 64 MB on workspace domains versus 16 MiB DashScope; data URI and image limits also apply. Application limit will be stricter, at most four distinct photos. |
| Structured output | JSON-object mode requires JSON in prompt; multimodal JSON-schema requests may fall back to JSON-object, and the page describes regional/schema limitations. Local validation is mandatory regardless of HTTP success. |
| Budget ceiling | Provider offers budget/service-stop controls but documents delayed enforcement and charges during delay. This cannot replace atomic local reservations and UNKNOWN exposure control. |
| Retention | Standard inference retention up to 30 days with stated exceptions. ZDR requires eligible enterprise setup and supported model/workspace coverage; it is not assumed from model name or API compatibility. Stateful features have different retention. |
| Errors | Official error-code overview links endpoint-specific errors. A complete Qwen error/usage parser remains to be implemented and mocked, then verified through separately authorized probes. Ambiguous transport failures must not automatically retry. |

Sources: [model specification](https://www.alibabacloud.com/help/en/model-studio/qwen4-max), [vision transport and limits](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/vision), [structured output limitations](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/qwen-structured-output), [budget enforcement](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/budget-management), [retention policy](https://www.alibabacloud.com/help/en/model-studio/data-retention-policy), [error-code overview](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/error-code-start).

Open gates: selected workspace/region endpoint and model access, actual account rate limits, pricing snapshot and billed thinking usage, explicit data-processing/residency agreement and retention configuration, provider request ID handling, Timeweb DNS/TLS/egress reachability. No authenticated reachability test was made. Existing A egress policy must not be altered during offline development. Benchmark reasoning modes only after specific spending authorization. USD 10 is not an available balance or permission.
