from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import AliasChoices, Field

DEMO_EMAIL = "demo@example.com"
DEMO_PASSWORD = "DemoPass123!"
MIN_PASSWORD_LENGTH = 6

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    postgres_uri: str = "postgresql://postgres:postgres@localhost:5432/job_automation"
    upload_dir: str = "uploads"
    max_upload_mb: int = 10
    api_token: str = "change-me"
    session_ttl_hours: int = 12
    google_oauth_client_id: str = Field(
        default="",
        validation_alias=AliasChoices("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_CLIENT_ID"),
    )
    google_oauth_client_secret: str = Field(
        default="",
        validation_alias=AliasChoices("GOOGLE_OAUTH_CLIENT_SECRET", "GOOGLE_CLIENT_SECRET"),
    )
    google_mailbox_redirect_uri: str = Field(
        default="http://localhost:8001/api/oauth/google/mailbox/callback",
        validation_alias=AliasChoices("GOOGLE_MAILBOX_REDIRECT_URI", "GOOGLE_REDIRECT_URI"),
    )
    google_gmail_scopes: str = Field(
        default="",
        validation_alias=AliasChoices("GOOGLE_GMAIL_SCOPES", "GOOGLE_GMAIL_SCOPE"),
    )
    otp_wait_seconds: int = Field(default=90, ge=10, le=300)
    otp_poll_interval_seconds: int = Field(default=5, ge=1, le=30)
    google_sender_redirect_uri: str = Field(
        default="http://localhost:8001/api/oauth/google/sender/callback",
        validation_alias=AliasChoices(
            "GOOGLE_SENDER_REDIRECT_URI",
            "GOOGLE_SENDER_REDIRECT_URL",
        ),
    )
    microsoft_oauth_client_id: str = ""
    microsoft_oauth_client_secret: str = ""
    microsoft_oauth_tenant: str = "common"
    microsoft_mailbox_redirect_uri: str = "http://localhost:8001/api/oauth/microsoft/mailbox/callback"
    frontend_base_url: str = "http://localhost:5173"
    oauth_state_ttl_minutes: int = 10
    bootstrap_super_admin_email: str = ""
    bootstrap_super_admin_password: str = ""
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_vision_model: str = "gpt-4o-mini"
    openai_timeout_seconds: int = 60
    redis_url: str = "redis://localhost:6379/0"
    credentials_encryption_key: str = ""
    allowed_domains: str = ""
    external_auth_hosts: str = "accounts.google.com"
    playwright_headless: bool = False
    @property
    def domain_allowlist(self): return {x.strip().lower() for x in self.allowed_domains.split(",") if x.strip()}

    @property
    def external_auth_host_allowlist(self) -> set[str]:
        return {
            host.strip().casefold().rstrip(".")
            for host in self.external_auth_hosts.split(",")
            if host.strip()
        }

settings = Settings()
