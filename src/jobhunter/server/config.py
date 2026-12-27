from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

DEFAULT_PRICING: dict[str, dict[str, float]] = {
    "deepseek-chat": {
        "input_per_million": 0.27,
        "cache_hit_per_million": 0.07,
        "output_per_million": 1.10,
    },
    "deepseek-reasoner": {
        "input_per_million": 0.55,
        "cache_hit_per_million": 0.14,
        "output_per_million": 2.19,
    },
}


@dataclass
class Settings:
    database_url: str = "sqlite:///./jobhunter.db"
    storage_dir: str = "./storage"
    azure_storage_connection_string: str = ""
    blob_container: str = "jobhunter-resumes"
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    default_model: str = "deepseek-chat"
    auth_mode: str = "dev"
    allowed_user: str = ""
    ui_token: str = ""
    cors_origins: list[str] = field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )
    pricing: dict[str, dict[str, float]] = field(default_factory=lambda: dict(DEFAULT_PRICING))
    max_steps: int = 200
    max_upload_bytes: int = 15 * 1024 * 1024

    @classmethod
    def from_env(cls) -> "Settings":
        pricing = dict(DEFAULT_PRICING)
        raw_pricing = os.getenv("JOBHUNTER_LLM_PRICING", "").strip()
        if raw_pricing:
            try:
                parsed = json.loads(raw_pricing)
                if isinstance(parsed, dict):
                    pricing = parsed
            except json.JSONDecodeError:
                pass
        origins = [
            o.strip()
            for o in os.getenv(
                "JOBHUNTER_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
            ).split(",")
            if o.strip()
        ]
        return cls(
            database_url=os.getenv("JOBHUNTER_DB_URL", "sqlite:///./jobhunter.db"),
            storage_dir=os.getenv("JOBHUNTER_STORAGE_DIR", "./storage"),
            azure_storage_connection_string=os.getenv("AZURE_STORAGE_CONNECTION_STRING", ""),
            blob_container=os.getenv("JOBHUNTER_BLOB_CONTAINER", "jobhunter-resumes"),
            deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", ""),
            deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            default_model=os.getenv("JOBHUNTER_MODEL", "deepseek-chat"),
            auth_mode=os.getenv("JOBHUNTER_AUTH_MODE", "dev"),
            allowed_user=os.getenv("JOBHUNTER_ALLOWED_USER", ""),
            ui_token=os.getenv("JOBHUNTER_UI_TOKEN", ""),
            cors_origins=origins,
            pricing=pricing,
            max_steps=max(20, int(os.getenv("JOBHUNTER_MAX_STEPS", "200") or "200")),
        )
