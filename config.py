"""Environment-backed configuration for Bug Eater."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or malformed."""


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(
            f"Missing required environment variable {name}. "
            "Copy .env.example to .env and fill it in."
        )
    return value


def _flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    telegram_webhook_url: str
    telegram_webhook_secret: str
    jira_server_url: str
    jira_user_email: str
    jira_api_token: str
    jira_project_key: str
    jira_issue_type: str
    jira_assignee_account_id: str
    delete_webhook_on_shutdown: bool

    @property
    def webhook_endpoint(self) -> str:
        """Full public URL Telegram should POST updates to."""
        return f"{self.telegram_webhook_url.rstrip('/')}/webhook"

    def browse_url(self, issue_key: str) -> str:
        return f"{self.jira_server_url.rstrip('/')}/browse/{issue_key}"


def load_settings() -> Settings:
    return Settings(
        telegram_bot_token=_required("TELEGRAM_BOT_TOKEN"),
        telegram_webhook_url=_required("TELEGRAM_WEBHOOK_URL"),
        telegram_webhook_secret=os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip(),
        jira_server_url=_required("JIRA_SERVER_URL"),
        jira_user_email=_required("JIRA_USER_EMAIL"),
        jira_api_token=_required("JIRA_API_TOKEN"),
        jira_project_key=_required("JIRA_PROJECT_KEY"),
        jira_issue_type=os.getenv("JIRA_ISSUE_TYPE", "Bug").strip() or "Bug",
        jira_assignee_account_id=os.getenv("JIRA_ASSIGNEE_ACCOUNT_ID", "").strip(),
        # Safe default for hosted deploys; local runs set it true (see .env.example).
        delete_webhook_on_shutdown=_flag("DELETE_WEBHOOK_ON_SHUTDOWN", default=False),
    )


settings = load_settings()
