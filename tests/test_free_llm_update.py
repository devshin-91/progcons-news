import importlib.util
from pathlib import Path
from zipfile import ZipFile

import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("archive_root", ["progcons-news/", "progcons-news-poc/"])
def test_free_router_upgrade_preserves_secrets_data_and_rolls_back(tmp_path, archive_root):
    spec = importlib.util.spec_from_file_location('free_llm_update', ROOT / 'scripts/apply_free_llm_update.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    archive = tmp_path / 'new.zip'
    with ZipFile(archive, 'w') as z:
        for name in module.FILES:
            z.write(ROOT / name, archive_root + name)
    target = tmp_path / 'existing'
    (target / 'src/progcons').mkdir(parents=True)
    (target / 'src/progcons/__init__.py').write_text('__version__ = "0.16.63"\n')
    (target / 'streamlit_app.py').write_text('# existing frontend\n')
    (target / '.env').write_text('DATABASE_URL=private\nOPENAI_API_KEY=secret\nGROQ_API_KEY=secret2\n')
    (target / 'data').mkdir()
    (target / 'data/sentinel').write_text('keep')
    result = module.apply(archive, target)
    env = dotenv_values(target / '.env')
    assert env['LLM_ROUTING_MODE'] == 'free_first_batch'
    assert env['OPENAI_API_KEY'] == 'secret' and env['GROQ_API_KEY'] == 'secret2'
    assert env['DATABASE_URL'] == 'private'
    assert (target / 'data/sentinel').read_text() == 'keep'
    assert (target / 'src/progcons/llm_batch.py').exists()
    assert module.apply(archive, target)['status'] == 'already-current'
    module.rollback(Path(result['backup']))
    assert 'LLM_ROUTING_MODE' not in dotenv_values(target / '.env')
    assert (target / 'src/progcons/__init__.py').read_text() == '__version__ = "0.16.63"\n'
    assert not (target / 'src/progcons/llm_batch.py').exists()
