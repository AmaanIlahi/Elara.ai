from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Elara AI Backend"
    app_version: str = "0.1.0"
    debug: bool = False

    api_v1_prefix: str = "/api/v1"

    # v2 SQLite files and runtime clinic files. /data on Fly (a volume).
    data_dir: str = "./data"

    llm_provider: str = "gemini"
    llm_enabled: bool = False
    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-2.5-flash-lite"
    llm_timeout_seconds: int = 15

    vapi_api_key: Optional[str] = None
    vapi_phone_number_id: Optional[str] = None
    # Shared secret VAPI sends back in the X-Vapi-Secret header on every webhook call.
    vapi_webhook_secret: Optional[str] = None
    public_backend_base_url: str = "http://localhost:8000"
    vapi_assistant_name: str = "Elara Voice Scheduler"
    # v2: used by scripts/sync_assistant.py only.
    vapi_assistant_id: Optional[str] = None
    vapi_credential_id: Optional[str] = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


    def startup_summary(self) -> str:
        """One line saying which integrations are configured. Booleans only, never values."""
        llm = bool(self.llm_enabled and self.llm_provider == "gemini" and self.gemini_api_key)
        vapi = bool(self.vapi_api_key and self.vapi_phone_number_id and self.vapi_webhook_secret)
        return (
            f"[STARTUP] {self.app_name} v{self.app_version} "
            f"debug={self.debug} llm_configured={llm} vapi_configured={vapi}"
        )


settings = Settings()