from __future__ import annotations

import os
import subprocess
import sys

from common import OpsError, python, save_json, worker_environment


def probe(root, cfg, out):
    env = worker_environment(root)
    if not env.get('OPENAI_API_KEY'):
        raise OpsError('openai_worker_key_required')
    free = subprocess.run([python(root), str(root / 'deploy/diagnostics/batch_check.py'),
        'providers', '--root', str(root), '--probe-limit', str(cfg['live_provider_probe_limit'])],
        cwd=root, env=env, check=False, timeout=220)
    # This explicit smoke test is outside production request state and billing reservations.
    # It never tests with article/comment inputs or rewrites production routing state.
    os.environ.clear()
    os.environ.update(env)
    sys.path.insert(0, str(root / 'deploy/diagnostics'))
    from batchcheck.smoke import BatchProbeOutput, probe_options
    from openai import OpenAI

    client = OpenAI(api_key=env['OPENAI_API_KEY'], base_url='https://api.openai.com/v1',
                    timeout=35, max_retries=0)
    options = probe_options()
    try:
        response = client.responses.create(**options)
        content = BatchProbeOutput.model_validate_json(response.output_text)
        if response.status != 'completed' or content.os != 'Ubuntu' or content.ram_gb != 8:
            raise OpsError('paid_synthetic_probe_did_not_validate')
        save_json(out / 'provider-probe.json', {'paid_direct_small_probe': 'PASS',
            'free_diagnostic_returncode': free.returncode, 'production_state_changed': False,
            'test_calls_are_outside_operational_daily_request_counter': True,
            'request_id': getattr(response, '_request_id', None),
            'full_workload_or_completion_time_proven': False})
    finally:
        client.close()
    if free.returncode:
        raise OpsError('free_diagnostic_not_passed_paid_small_probe_passed_see_report')
