"""An upgrade must not replace the user's connection or research settings."""
import importlib.util
from pathlib import Path

from progcons.config import Settings


def test_env_upgrade_preserves_private_values_and_is_idempotent():
    script = Path(__file__).resolve().parents[1] / "scripts/configure_category_agents.py"
    spec = importlib.util.spec_from_file_location("configure_agents", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original = ('# 운영 설정\nDATABASE_URL=postgresql://user:example@host/db\n'
                'OPENAI_API_KEY=synthetic-secret\nRIGHTS_PROFILE=research\n'
                'RESEARCH_MODEL=gpt-5-mini\nADMIN_PASSWORD="existing-password"\n'
                'OPENAI_COMMENT_MODEL=old-model\nexport OPENAI_COMMENT_MODEL=duplicate\n')
    updated = module.update_env(original, module.VALUES)
    for retained in original.splitlines()[:6]:
        assert retained in updated.splitlines()
    assert 'ADMIN_PASSWORD="existing-password"' in updated
    assert updated.count("OPENAI_COMMENT_MODEL=") == 1
    assert "OPENAI_COMMENT_MODEL=gpt-6-luna" in updated
    assert module.update_env(updated, module.VALUES) == updated


def test_runtime_only_upgrade_preserves_custom_models_and_comment_policy(tmp_path):
    import subprocess
    import sys
    script = Path(__file__).resolve().parents[1] / "scripts/configure_category_agents.py"
    env = tmp_path / "private.env"
    original = 'OPENAI_API_KEY=synthetic-private\nMANAGER_MODEL=custom-model\nMIN_COMMENTS_PER_ARTICLE=75\nCATEGORY_AGENT_EXECUTION_MODE=parallel\nOPENAI_TOKENS_PER_MINUTE=120000\nOPENAI_REQUESTS_PER_MINUTE=20\n'
    env.write_text(original,encoding='utf-8')
    result = subprocess.run([sys.executable,str(script),'--runtime-only','--write','--env-file',str(env)],
                            text=True,capture_output=True,check=False)
    assert result.returncode == 0,result.stderr
    updated = env.read_text(encoding="utf-8")
    assert 'MANAGER_MODEL=custom-model' in updated and 'MIN_COMMENTS_PER_ARTICLE=75' in updated
    assert 'CATEGORY_AGENT_EXECUTION_MODE=rolling_two' in updated and 'MANAGER_CYCLE_HOURS=6' in updated
    assert 'synthetic-private' not in result.stdout
    assert env.with_name('private.env.before-category-agents').read_text(encoding="utf-8") == original
    settings = Settings(_env_file=env)
    assert settings.manager_cycle_hours == 6
    assert settings.openai_tokens_per_minute == 120000 and settings.openai_requests_per_minute == 20
    assert settings.openai_max_concurrent_requests == 2 and settings.openai_comment_request_batch_size == 10
    assert settings.category_agent_execution_mode == "rolling_two"
    assert settings.manager_model == "custom-model" and settings.min_comments_per_article == 75
