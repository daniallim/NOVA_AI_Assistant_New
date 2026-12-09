"""
n8n runtime settings for NOVA (v3.2.0).

Holds n8n connection configuration in memory only.  API keys and webhook
secrets are never persisted to disk or written to execution logs.
"""

from __future__ import annotations

from dataclasses import dataclass

import config


@dataclass
class N8nSettings:
    """Runtime n8n configuration (credentials in memory only)."""

    base_url: str = config.N8N_BASE_URL
    webhook_path: str = config.N8N_WEBHOOK_PATH
    timeout: int = config.N8N_TIMEOUT

    # In-memory credentials - never written to disk.
    api_key: str = ""
    webhook_secret: str = ""

    def is_configured(self) -> bool:
        return bool(self.base_url)

    def clear_credentials(self) -> None:
        self.api_key = ""
        self.webhook_secret = ""

    def to_safe_dict(self) -> dict:
        """Return a representation safe for display/logs (no secrets)."""
        return {
            "base_url": self.base_url,
            "webhook_path": self.webhook_path,
            "timeout": self.timeout,
            "has_api_key": bool(self.api_key),
            "has_webhook_secret": bool(self.webhook_secret),
        }
