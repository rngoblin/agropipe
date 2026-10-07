"""Explicit R08 process-only mutation proof; never edits production source."""
import inspect
import os


def pytest_sessionstart(session):
    import llm_execution.usage as accounting
    variant = os.environ['R08_COST_MUTATION']
    if variant == 'M3':
        from llm_execution.openai_provider import OpenAIProvider
        original = OpenAIProvider._normalize_response
        def drop_tier(self, response, image_count):
            return original(self, response, image_count).model_copy(update={'actual_service_tier': None})
        OpenAIProvider._normalize_response = drop_tier
        return
    replacements = {
        'M1': ('(usage.input_cache_write_tokens, rates.input_cache_write_per_million)',
               '(usage.input_cache_write_tokens, rates.input_uncached_per_million)'),
        'M2': ('ordinary - usage.input_cache_write_tokens', 'ordinary'),
        'M4': ('safe_service_tier(actual_service_tier)',
               'safe_service_tier(requested_service_tier or actual_service_tier)'),
        'M5': ('(usage.output_total_tokens, rates.output_per_million)',
               '(usage.output_total_tokens + (usage.output_reasoning_tokens or 0), rates.output_per_million)'),
        'M6': ('safe_service_tier(actual_service_tier)',
               "safe_service_tier(actual_service_tier) or 'default'"),
    }
    old, new = replacements[variant]
    source = inspect.getsource(accounting.estimate)
    assert source.count(old) == 1, 'mutation target drift'
    exec(compile(source.replace(old, new), '<process-only-cost-mutation>', 'exec'), accounting.__dict__)
