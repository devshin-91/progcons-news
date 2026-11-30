"""Reports must not expose credentials from deployment inputs."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('rename_host_audit', ROOT / 'deploy/rename/host_audit.py')
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def test_environment_path_reference_does_not_export_values(tmp_path):
    path = tmp_path / '.env'
    path.write_text('OPENAI_API_KEY=private-secret\n'
                    'CACHE_PATH=/home/example/progcons-news-poc/cache\n'
                    'TOKEN="/home/example/progcons-news-poc/also-private"\n')
    rows = audit.path_references(path, Path('/home/example/progcons-news-poc'))
    assert rows == [{'line': 2, 'key': 'CACHE_PATH'}, {'line': 3, 'key': 'TOKEN'}]
    assert 'private' not in str(rows)


def test_container_inventory_omits_credentials_and_records_mount_identity():
    item = {'Name': '/site-nginx-1', 'Id': 'abc', 'State': {'Running': True},
            'Config': {'Env': ['DATABASE_URL=private-secret'], 'Labels': {
                'com.docker.compose.project': 'old-project',
                'com.docker.compose.service': 'nginx'}},
            'Mounts': [{'Type': 'bind', 'Source': '/old/frontend',
                        'Destination': '/usr/share/nginx/site', 'RW': False}]}
    row = audit.selected_container(item)
    assert row['project'] == 'old-project'
    assert row['mounts'][0]['Source'] == '/old/frontend'
    assert 'private-secret' not in str(row) and 'Env' not in row


def test_writer_report_contains_no_private_command_arguments(tmp_path):
    process = tmp_path / '123'
    process.mkdir()
    (process / 'cmdline').write_bytes(b'python\0-m\0progcons.cli\0schedule\0secret-token\0')
    rows = audit.processes(tmp_path)
    assert rows[0]['pid'] == 123 and rows[0]['kind'] == 'possible-cli-writer'
    assert 'secret-token' not in str(rows)
