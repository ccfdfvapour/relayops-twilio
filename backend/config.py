import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass
class Settings:
    database_path: str = "data/relayops.sqlite3"
    public_base_url: str = "https://localhost:8000"
    twilio_auth_token: str = ""
    transfer_number: str = ""
    ops_token: str = ""
    engine: str = "demo"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    demo_token_delay: float = 0.025

    @classmethod
    def from_env(cls):
        values = {name: os.environ.get(name.upper(), field.default)
                  for name, field in cls.__dataclass_fields__.items()}
        values["demo_token_delay"] = float(values["demo_token_delay"])
        result = cls(**values)
        if result.engine not in {"demo", "openai"}:
            raise ValueError("ENGINE must be demo or openai")
        if not result.public_base_url.startswith("https://"):
            raise ValueError("PUBLIC_BASE_URL must use https:// for Twilio")
        return result
