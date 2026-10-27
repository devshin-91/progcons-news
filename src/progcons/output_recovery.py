"""Identify a proven output limit and name its single durable alternate route."""
from __future__ import annotations

import json

from .llm_state import digest


def output_limit_response(row):
    """Accept provider completion evidence only, never a generic invalid-output label."""
    if not row or not row.get('result'):
        return False
    try:
        response = json.loads(row['result'])
        return (isinstance(response, dict) and response.get('status') == 'incomplete'
                and isinstance(response.get('incomplete_details'), dict)
                and response['incomplete_details'].get('reason') == 'max_output_tokens')
    except (ValueError, TypeError):
        return False


def alternate_key(parent):
    return digest({'output_limit_recovery': 1, 'parent': parent})
