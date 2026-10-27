"""Private stdout is captured by the root migrator; no secret log files."""
import json
import os
from pathlib import Path
import sys
import stat

if os.environ.get('PROGCONS_SECRET_PROBE_PRIVATE')!='1' or not stat.S_ISFIFO(os.fstat(1).st_mode):
    raise SystemExit('private_migration_pipe_required')

root=Path(sys.argv[1]);role=sys.argv[2]
sys.path[:0]=[str(root/'src'),str(root/'deploy/diagnostics')]
os.chdir(root);os.environ['PROGCONS_PROJECT_ROOT']=str(root)
if role=='worker':
    from batchcheck.common import load_environment
    settings=load_environment(root,require_openai=False)
else:
    os.environ['API_WRITE_TOKEN']=''
    from progcons.config import Settings
    settings=Settings()
from sqlalchemy import create_engine,text
values={name:getattr(settings,name) for name in (
    'database_url','postgres_database_url','migration_source_url','redis_url','naver_client_id','naver_client_secret',
    'kakao_rest_api_key','openai_api_key','anthropic_api_key','gemini_paid_api_key','openrouter_api_key',
    'groq_api_key','gemini_api_key','admin_password','api_write_token') if hasattr(settings,name)}
if role=='api':
    keep={'database_url','redis_url','admin_password','api_write_token'}
    values={k:v for k,v in values.items() if k in keep}
values['admin_password_file']=None
engine=create_engine(settings.database_url,pool_pre_ping=False,connect_args={'connect_timeout':5})
try:
    with engine.connect() as db:
        identity=list(db.execute(text("SELECT current_user,current_database(),rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user")).one())
finally:engine.dispose()
if any(identity[2:]):raise SystemExit('privileged_application_role_not_supported')
packet={'version':1,'profile':'operations.'+role,'values':values,'identity':identity}
admin_file=getattr(settings,'admin_password_file',None)
packet['previous_admin_file']=str(admin_file) if admin_file is not None else None
print(json.dumps(packet,ensure_ascii=False))
