"""Activate a paid Gemini transport model only from a fresh successful generation probe."""
from __future__ import annotations

import re
import time

from .llm_state import digest

KEY = 'paid_gemini_model_v37'
PROOF = 'paid_probe_v37:'


def allowed(model):
    return isinstance(model,str) and re.fullmatch(r'gemini-[a-z0-9.-]*flash-lite(?:-[a-z0-9.-]+)?',model) is not None


def model(settings, state):
    saved = state.get(KEY)
    if (isinstance(saved,dict) and saved.get('version')==1 and allowed(saved.get('model'))
            and saved.get('credential_digest')==digest(settings.gemini_paid_api_key or '')):
        return saved['model']
    return settings.llm_gemini_paid_backup_model


def activate(settings, state, proof_id):
    from .analysis_schemas import CommentBatchAnalysisOutput
    from .gpt_client import OpenAIResponsesGPT
    proof = state.get(PROOF+proof_id) or {}
    if (proof.get('success') is not True or proof.get('provider')!='gemini_paid'
            or not allowed(proof.get('model')) or not 0 <= time.time()-proof.get('finished',0) <= 3600
            or proof.get('credential_digest')!=digest(settings.gemini_paid_api_key or '')
            or proof.get('schema_hash')!=digest(OpenAIResponsesGPT._format(CommentBatchAnalysisOutput))):
        raise ValueError('fresh_successful_generation_proof_required')
    if state.model_excluded('gemini_paid',proof['model']):
        raise ValueError('excluded_model_cannot_be_activated')
    with state.db() as db:
        attempt = db.execute('SELECT status,model FROM llm_paid_attempts WHERE request_key=? AND provider=?',
                             (proof_id,'gemini_paid')).fetchone()
    if not attempt or attempt['status']!='completed' or attempt['model']!=proof['model']:
        raise ValueError('completed_probe_reservation_required')
    record = {'version':1,'model':proof['model'],'credential_digest':proof['credential_digest'],
              'proof_id':proof_id,'validated_at':proof['finished']}
    state.set(KEY,record)
    state.event('paid_model_activated',provider='gemini_paid',model=proof['model'],reason='generation_contract_passed')
    return {'activated':True,'provider':'gemini_paid','model':proof['model'],'proof_id':proof_id,
            'service_restarted':False,'inputs_refreshed':False}
