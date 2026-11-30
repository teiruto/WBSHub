import os
import sys
from pathlib import Path


def _base_dir() -> Path:
    override = os.environ.get("WBSHUB_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _base_dir()
DATA_DIR = Path(os.environ.get("WBSHUB_DATA_DIR", BASE_DIR / "data")).expanduser().resolve()
DB_PATH = Path(os.environ.get("WBSHUB_DB", DATA_DIR / "wbshub.db")).expanduser().resolve()
SETTINGS_PATH = Path(os.environ.get("WBSHUB_SETTINGS", DATA_DIR / "settings.json")).expanduser().resolve()
OUTBOX_DIR = Path(os.environ.get("WBSHUB_OUTBOX", DATA_DIR / "outbox")).expanduser().resolve()
REPORTS_DIR = Path(os.environ.get("WBSHUB_REPORTS", DATA_DIR / "reports")).expanduser().resolve()
BACKUP_DIR = Path(os.environ.get("WBSHUB_BACKUPS", DATA_DIR / "backups")).expanduser().resolve()
REPOSITORY_DIR = Path(os.environ.get("WBSHUB_REPOSITORY", DATA_DIR / "repository")).expanduser().resolve()



def ensure_dirs() -> None:
    for path in (DATA_DIR, OUTBOX_DIR, REPORTS_DIR, BACKUP_DIR, REPOSITORY_DIR, DB_PATH.parent, SETTINGS_PATH.parent):
        path.mkdir(parents=True, exist_ok=True)
