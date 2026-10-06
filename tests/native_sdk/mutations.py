"""Explicit process-only R07 negative proof. Never changes runtime source files."""
import os


def pytest_sessionstart(session):
    variant=os.environ['R07_MUTATION']
    from llm_execution.openai_provider import OpenAIProvider
    from llm_execution.anthropic_provider import AnthropicProvider
    if variant=='M1':
        for cls in (OpenAIProvider,AnthropicProvider):
            original=cls._client_for_request
            def retries(self,timeout,original=original):
                return original(self,timeout).with_options(max_retries=1)
            cls._client_for_request=retries
    elif variant=='M2':
        for cls in (OpenAIProvider,AnthropicProvider):
            original=cls._normalize_response
            def wrong_id(self,response,count,original=original):
                result=original(self,response,count)
                metadata=dict(result.sanitized_response)
                metadata['provider_request_id']=metadata.get('provider_response_id')
                return result.model_copy(update={'sanitized_response':metadata})
            cls._normalize_response=wrong_id
    elif variant=='M3':
        import dataclasses
        import llm_execution.evidence as evidence
        original=evidence.prepare_execution
        def wrong_profile(*args,**kwargs):
            plan=original(*args,**kwargs)
            return dataclasses.replace(plan,profile=plan.profile.model_copy(update={
                'effective_max_output_tokens':plan.profile.effective_max_output_tokens+1}))
        evidence.prepare_execution=wrong_profile
    elif variant=='M4':
        import llm_execution.anthropic_provider as adapter
        original=adapter._output_text
        def leak(response):
            return ''.join(getattr(b,'thinking','') for b in response.content)+original(response)
        adapter._output_text=leak
    elif variant=='M5':
        import llm_execution.anthropic_provider as adapter
        original=adapter._usage
        def wrong_cache(response):
            usage=original(response)
            if usage and usage.canonical.input_cache_read_tokens is not None:
                canonical=usage.canonical.model_copy(update={
                    'input_uncached_tokens':usage.canonical.input_uncached_tokens-usage.canonical.input_cache_read_tokens})
                return usage.model_copy(update={'canonical':canonical})
            return usage
        adapter._usage=wrong_cache
    elif variant=='M6':
        import harness
        harness.require_local=lambda request:None
    else:
        raise RuntimeError('unknown process-only mutation')
