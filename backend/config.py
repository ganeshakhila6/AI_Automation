from pydantic_settings import BaseSettings, SettingsConfigDict

DEMO_EMAIL = "demo@example.com"
DEMO_PASSWORD = "DemoPass123!"

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    postgres_uri: str = "postgresql://postgres:postgres@localhost:5432/job_automation"
    upload_dir: str = "uploads"
    max_upload_mb: int = 10
    api_token: str = "change-me"
    openai_api_key: str = ""
    redis_url: str = "redis://localhost:6379/0"
    credentials_encryption_key: str = ""
    allowed_domains: str = ""
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_vision_model: str = ""
    ollama_timeout_seconds: int = 45
    ollama_num_ctx: int = 32768
    @property
    def domain_allowlist(self): return {x.strip().lower() for x in self.allowed_domains.split(",") if x.strip()}
settings = Settings()
