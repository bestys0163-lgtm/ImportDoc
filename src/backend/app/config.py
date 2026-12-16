from __future__ import annotations

import os
import logging
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.yml"

DEFAULT_PARALLEL_DOCUMENTS = 4
MAX_PARALLEL_LIMIT = 8


def parallel_limit() -> int:
    """Worker concurrency budget shared by document processing and model requests."""
    try:
        wanted = int(os.environ.get("MAX_PARALLEL_DOCUMENTS") or DEFAULT_PARALLEL_DOCUMENTS)
    except ValueError:
        logging.getLogger(__name__).warning("Invalid MAX_PARALLEL_DOCUMENTS; using %s", DEFAULT_PARALLEL_DOCUMENTS)
        return DEFAULT_PARALLEL_DOCUMENTS
    if wanted > MAX_PARALLEL_LIMIT:
        logging.getLogger(__name__).warning("MAX_PARALLEL_DOCUMENTS=%s clamped to %s", wanted, MAX_PARALLEL_LIMIT)
    return min(MAX_PARALLEL_LIMIT, max(1, wanted))


class LLMSettings(BaseModel):
    provider: Literal["gateway", "ollama", "offline"] = "gateway"
    api_key: str
    base_url: str
    text_model: str
    vision_model: str
    extract_model: str = "vision_sonya"
    max_tokens: int = 32000
    request_timeout_seconds: float = Field(default=300, gt=0, allow_inf_nan=False)
    classification_timeout_seconds: float = Field(default=45, gt=0, allow_inf_nan=False)


class Settings(BaseModel):
    llm: LLMSettings
    data_dir: Path
    database_url: str
    require_login: bool = False
    access_code: SecretStr = SecretStr("")
    secure_session_cookie: bool = False


def _load_provider_block(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        return {}
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    return ((raw.get("providers") or {}).get("bioturing") or {})


def _llm_settings(env: dict[str, str], path: Path) -> LLMSettings:
    provider = (env.get("IMPORTDOC_LLM_PROVIDER") or "gateway").strip().lower()
    if provider == "offline":
        return LLMSettings(provider="offline", api_key="", base_url="", text_model="text-layout",
                           vision_model="tesseract", extract_model="offline-layout-v1")
    if provider == "ollama":
        url = (env.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434/v1").rstrip("/")
        model = (env.get("OLLAMA_MODEL") or "qwen3.5:2b-q4_K_M").strip()
        if url not in {f"http://{host}:11434/v1" for host in ("localhost", "127.0.0.1", "ollama", "host.docker.internal")}:
            raise ValueError("OLLAMA_BASE_URL phải trỏ đến Ollama cục bộ trên cổng 11434.")
        if not model or "cloud" in model.lower():
            raise ValueError("OLLAMA_MODEL phải là mô hình cục bộ.")
        return LLMSettings(
            provider="ollama", api_key="ollama", base_url=url,
            text_model=model, vision_model=model, extract_model=model,
            max_tokens=3072,
            request_timeout_seconds=float(env.get("LLM_REQUEST_TIMEOUT_SECONDS") or 360),
            classification_timeout_seconds=float(env.get("LLM_CLASSIFICATION_TIMEOUT_SECONDS") or 360),
        )
    if provider != "gateway":
        raise ValueError("IMPORTDOC_LLM_PROVIDER must be offline, gateway or ollama.")
    block = _load_provider_block(path)

    models = block.get("availableModels") or {}
    default_model = block.get("defaultModel") or "vision_sonya"
    vision_model = env.get("BIOTURING_VISION_MODEL") or (
        default_model if "image" in (models.get(default_model, {}).get("input") or []) else "vision_sonya"
    )
    text_model = env.get("BIOTURING_TEXT_MODEL") or "sonya"

    api_key = env.get("BIOTURING_API_KEY") or block.get("apiKey") or ""
    if not api_key:
        raise ValueError(
            "Missing LLM API key: set BIOTURING_API_KEY or providers.bioturing.apiKey in config.yml "
            f"(looked at {path})."
        )
    base_url = env.get("BIOTURING_BASE_URL") or block.get("baseUrl") or ""
    if not base_url:
        raise ValueError("Missing BIOTURING_BASE_URL / providers.bioturing.baseUrl.")

    return LLMSettings(
        api_key=api_key,
        base_url=base_url,
        text_model=text_model,
        vision_model=vision_model,
        extract_model=env.get("BIOTURING_EXTRACT_MODEL") or vision_model,
        max_tokens=int(env.get("MAX_TOKENS") or 32000),
        request_timeout_seconds=float(env.get("LLM_REQUEST_TIMEOUT_SECONDS") or 300),
        classification_timeout_seconds=float(env.get("LLM_CLASSIFICATION_TIMEOUT_SECONDS") or 45),
    )


def load_settings(
    config_path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> Settings:
    """Load provider and application settings with environment overrides."""
    env = dict(os.environ if environ is None else environ)
    path = config_path or Path(env.get("IMPORTDOC_CONFIG") or DEFAULT_CONFIG_PATH)
    llm = _llm_settings(env, path)
    data_dir = Path(env.get("DATA_DIR") or "data/storage")
    if not data_dir.is_absolute():
        data_dir = REPO_ROOT / data_dir

    database_url = env.get("DATABASE_URL") or "sqlite+aiosqlite:///data/app.db"
    if database_url.startswith("sqlite") and "/" in database_url:
        db_path = database_url.split("///", 1)[-1]
        if not Path(db_path).is_absolute():
            (REPO_ROOT / db_path).parent.mkdir(parents=True, exist_ok=True)
            database_url = f"sqlite+aiosqlite:///{REPO_ROOT / db_path}"

    return Settings(
        llm=llm,
        data_dir=data_dir,
        database_url=database_url,
        require_login=env.get("RENDER") == "true" or env.get("IMPORTDOC_REQUIRE_LOGIN") == "true",
        access_code=SecretStr(env.get("IMPORTDOC_ACCESS_CODE") or ""),
        secure_session_cookie=env.get("RENDER") == "true",
    )
