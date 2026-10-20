"""Load private worker credentials, then execute the ProgCons CLI."""
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

root = Path(__file__).resolve().parents[2]
os.chdir(root)
os.environ["PROGCONS_PROJECT_ROOT"] = str(root)
os.environ["PYTHONUNBUFFERED"] = "1"

credentials = root / ".env.worker"
if not credentials.is_file():
    raise SystemExit("Missing .env.worker")
if credentials.stat().st_mode & 0o077:
    raise SystemExit(".env.worker must have permission 600")

load_dotenv(credentials, override=True)

from progcons.config import Settings
from sqlalchemy.engine import make_url

settings = Settings()
url = make_url(settings.database_url)
if not (
    url.drivername == "postgresql+psycopg"
    and url.host == "127.0.0.1"
    and url.port == 5432
    and url.database == "progcons"
    and url.username == "progcons"
):
    raise SystemExit("Unexpected worker database configuration")
if not settings.openai_api_key:
    raise SystemExit("OPENAI_API_KEY is empty")

if not sys.argv[1:]:
    raise SystemExit("Specify a ProgCons CLI command")

os.execv(sys.executable, [
    sys.executable, "-u", "-m", "progcons.cli", *sys.argv[1:]
])
