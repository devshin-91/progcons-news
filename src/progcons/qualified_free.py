"""Quality approval is separate from live free eligibility and model health."""
from __future__ import annotations


def approved(settings, schema, provider):
    from .model_routing_policy import free_enabled
    if not free_enabled(settings):
        return []
    if not settings.llm_qualified_free_only:
        from .fresh_policy import read
        if read(settings) is None:
            return None
    # No size/name-based equivalence to Luna, wildcard, or empty-list 'allow all'.
    return [m for m in settings.llm_qualified_free_models.get(schema, {}).get(provider, [])
            if m and '*' not in m]
