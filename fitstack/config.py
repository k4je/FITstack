"""Configuration loaded from environment variables (and optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (does not overwrite existing environment vars)."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    timezone_name: str
    data_dir: Path
    db_path: Path
    backup_dir: Path
    api_token: str
    google_client_id: str
    google_client_secret: str
    tokens_path: Path
    client_id_path: Path
    scheduler_enabled: bool
    morning_check_time: str
    eod_wrapup_time: str
    backup_time: str
    backup_keep_days: int
    morning_webhook_url: str
    morning_webhook_secret: str
    eod_webhook_url: str
    eod_webhook_secret: str
    block_ui_on_funnel: bool

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    def resolve_client_id(self) -> str:
        if self.google_client_id:
            return self.google_client_id.strip()
        if self.client_id_path.exists():
            return self.client_id_path.read_text(encoding="utf-8").strip()
        return ""

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Settings":
        if env_file is not None:
            _load_dotenv(env_file)
        else:
            _load_dotenv(Path.cwd() / ".env")

        data_dir = Path(os.environ.get("FITSTACK_DATA_DIR", "./data")).resolve()
        db_path = Path(
            os.environ.get("FITSTACK_DB_PATH", str(data_dir / "fitstack.db"))
        ).resolve()
        backup_dir = Path(
            os.environ.get("FITSTACK_BACKUP_DIR", str(data_dir / "backups"))
        ).resolve()
        tokens_path = Path(
            os.environ.get("FITSTACK_TOKENS_PATH", str(data_dir / "tokens.json"))
        ).resolve()
        client_id_path = Path(
            os.environ.get("FITSTACK_CLIENT_ID_PATH", str(data_dir / "client_id.txt"))
        ).resolve()

        return cls(
            host=os.environ.get("FITSTACK_HOST", "0.0.0.0"),
            port=int(os.environ.get("FITSTACK_PORT", "8090")),
            timezone_name=os.environ.get("FITSTACK_TIMEZONE", "America/New_York"),
            data_dir=data_dir,
            db_path=db_path,
            backup_dir=backup_dir,
            api_token=os.environ.get("FITSTACK_API_TOKEN", "").strip(),
            google_client_id=os.environ.get("GOOGLE_HEALTH_CLIENT_ID", "").strip(),
            google_client_secret=os.environ.get("GOOGLE_HEALTH_CLIENT_SECRET", "").strip(),
            tokens_path=tokens_path,
            client_id_path=client_id_path,
            scheduler_enabled=_env_bool("FITSTACK_SCHEDULER_ENABLED", True),
            morning_check_time=os.environ.get("FITSTACK_MORNING_CHECK_TIME", "08:00").strip(),
            eod_wrapup_time=os.environ.get("FITSTACK_EOD_WRAPUP_TIME", "20:00").strip(),
            backup_time=os.environ.get("FITSTACK_BACKUP_TIME", "03:00").strip(),
            backup_keep_days=int(os.environ.get("FITSTACK_BACKUP_KEEP_DAYS", "30")),
            morning_webhook_url=os.environ.get("FITSTACK_MORNING_WEBHOOK_URL", "").strip(),
            morning_webhook_secret=os.environ.get("FITSTACK_MORNING_WEBHOOK_SECRET", "").strip(),
            eod_webhook_url=os.environ.get("FITSTACK_EOD_WEBHOOK_URL", "").strip(),
            eod_webhook_secret=os.environ.get("FITSTACK_EOD_WEBHOOK_SECRET", "").strip(),
            block_ui_on_funnel=_env_bool("FITSTACK_BLOCK_UI_ON_FUNNEL", True),
        )
