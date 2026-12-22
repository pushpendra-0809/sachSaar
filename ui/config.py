"""Settings read from environment variables (and an optional .env file).

Nothing secret is hard-coded. Every path the app writes to sits under SACHSAAR_HOME,
so tests can point the whole app at a temporary folder.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    home: Path
    database_url: str
    max_upload_mb: int
    asr_engine: str
    asr_model: str
    asr_language: str | None
    asr_live: bool
    llm_base_url: str | None
    llm_api_key: str | None
    llm_model: str | None
    llm_timeout_s: int
    llm_on_device: bool
    default_reviewer: str
    synthetic_dir: Path = field(default=PROJECT_ROOT / "data" / "synthetic_cases")
    cache_dir: Path = field(default=PROJECT_ROOT / "data" / "processed" / "cache")
    asr_dir: Path = field(default=PROJECT_ROOT / "data" / "synthetic_cases" / "transcripts")

    @property
    def cases_dir(self) -> Path:
        return self.home / "cases"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)

    @property
    def llm_is_local(self) -> bool:
        if not self.llm_base_url:
            return False
        host = (urlparse(self.llm_base_url).hostname or "").lower()
        return host in {"localhost", "127.0.0.1", "::1"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    _load_dotenv(PROJECT_ROOT / ".env")
    home = Path(os.getenv("SACHSAAR_HOME", PROJECT_ROOT / "data" / "processed" / "app")).resolve()
    home.mkdir(parents=True, exist_ok=True)
    db_url = os.getenv("SACHSAAR_DATABASE_URL") or f"sqlite:///{home / 'sachsaar.db'}"
    language = os.getenv("SACHSAAR_ASR_LANGUAGE", "auto").strip()
    return Settings(
        home=home,
        database_url=db_url,
        max_upload_mb=int(os.getenv("SACHSAAR_MAX_UPLOAD_MB", "50")),
        asr_engine=os.getenv("SACHSAAR_ASR_ENGINE", "faster-whisper"),
        asr_model=os.getenv("SACHSAAR_ASR_MODEL", "small"),
        asr_language=None if language in {"", "auto"} else language,
        asr_live=_bool("SACHSAAR_ASR_LIVE", False),
        llm_base_url=os.getenv("SACHSAAR_LLM_BASE_URL") or None,
        llm_api_key=os.getenv("SACHSAAR_LLM_API_KEY") or None,
        llm_model=os.getenv("SACHSAAR_LLM_MODEL") or None,
        llm_timeout_s=int(os.getenv("SACHSAAR_LLM_TIMEOUT_S", "60")),
        llm_on_device=_bool("SACHSAAR_LLM_ON_DEVICE", False),
        default_reviewer=os.getenv("SACHSAAR_REVIEWER", "Reviewer 1"),
        cache_dir=Path(os.getenv("SACHSAAR_CACHE_DIR", PROJECT_ROOT / "data" / "processed" / "cache")).resolve(),
    )


def reset_settings_cache() -> None:
    get_settings.cache_clear()
