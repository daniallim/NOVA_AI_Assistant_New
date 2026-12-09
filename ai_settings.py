"""
AI provider and model selection for NOVA (v3.1.0).

Handles:
* Discovering available models from the OpenCode CLI (`opencode models`).
* Grouping models by provider (openai, google, anthropic, opencode, ollama, ...).
* Persisting the user's chosen provider + model to a local JSON file
  (``nova_settings.json``).  No passwords or auth tokens are ever stored -
  authentication is delegated entirely to OpenCode's own auth system
  (`opencode auth`).
* Auto-selecting a free model at startup while never automatically switching
  to a paid API model.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

import config


@dataclass
class AIModel:
    """A single model advertised by a provider."""

    provider: str          # e.g. "opencode", "openai", "google", "ollama"
    model: str             # full model id, e.g. "opencode/beam-free"
    display_name: str      # human friendly label for the dropdown
    is_free: bool          # hint only; auth/billing is OpenCode's concern
    source: str = "opencode-cli"  # "opencode-cli" or "saved"


@dataclass
class AIProvider:
    id: str
    name: str
    description: str
    paid: bool = False


class ModelRegistry:
    """Registry of AI providers/models and the user's current selection."""

    def __init__(self, settings_file: Optional[str] = None):
        self.settings_file = settings_file or getattr(
            config, "AI_SETTINGS_FILE", "nova_settings.json"
        )
        self.free_providers = set(
            getattr(config, "FREE_MODEL_PROVIDERS", {"opencode", "ollama", "local"})
        )
        self.known_free_models = set(
            getattr(config, "KNOWN_FREE_MODELS", {"opencode/beam-free"})
        )
        self.paid_prefixes = tuple(
            getattr(config, "PAID_MODEL_PREFIXES", ())
        )
        self.auto_select = bool(
            getattr(config, "AUTO_SELECT_FREE_MODEL", True)
        )

        # Providers discovered so far (id -> AIProvider).
        self.providers: Dict[str, AIProvider] = {}
        for pid, info in getattr(config, "AI_PROVIDERS", {}).items():
            self.providers[pid] = AIProvider(
                id=info.get("id", pid),
                name=info.get("name", pid),
                description=info.get("description", ""),
                paid=bool(info.get("paid", False)),
            )

        # All discovered models (full id -> AIModel).
        self.models: Dict[str, AIModel] = {}

        # Current selection.
        self._selected_provider: Optional[str] = None
        self._selected_model: Optional[str] = None

        # Load any previously saved selection.
        self._load()

    # ------------------------------------------------------------------
    # Persistence (provider + model only - never secrets)
    # ------------------------------------------------------------------

    def _load(self) -> None:
        """Load the saved provider/model selection from disk."""
        try:
            with open(self.settings_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return
        provider = data.get("ai_provider")
        model = data.get("ai_model")
        if provider and model:
            self._selected_provider = provider
            self._selected_model = model
            # Mark the saved model as a user choice so it is honoured even
            # if it no longer appears in the detected model list.
            self.models[model] = AIModel(
                provider=provider,
                model=model,
                display_name=model,
                is_free=self._is_free(provider, model),
                source="saved",
            )

    def save(self) -> None:
        """Persist the current provider/model selection to disk."""
        data = {
            "ai_provider": self._selected_provider,
            "ai_model": self._selected_model,
            "updated_at": datetime.now().isoformat(),
        }
        try:
            with open(self.settings_file, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except OSError:
            # Persistence must never crash the application.
            pass

    # ------------------------------------------------------------------
    # Model discovery from OpenCode CLI
    # ------------------------------------------------------------------

    def detect_models(self, model_names: List[str]) -> List[AIModel]:
        """
        Convert a list of model ids (as returned by ``opencode models``)
        into :class:`AIModel` entries, grouped by provider.

        The provider is the segment before the first ``/`` (e.g.
        ``openai`` from ``openai/gpt-5.6-sol``).  Models without a ``/``
        are attributed to the "opencode" provider.
        """
        discovered: Dict[str, AIModel] = {}
        for name in model_names:
            name = name.strip()
            if not name:
                continue
            if "/" in name:
                provider, _, model_part = name.partition("/")
            else:
                provider, model_part = "opencode", name
            provider = provider.strip().lower() or "opencode"
            display = model_part or name
            entry = AIModel(
                provider=provider,
                model=name,
                display_name=display,
                is_free=self._is_free(provider, name),
                source="opencode-cli",
            )
            discovered[name] = entry
            # Ensure the provider exists in the registry.
            if provider not in self.providers:
                self.providers[provider] = AIProvider(
                    id=provider,
                    name=provider,
                    description=f"Models from {provider}",
                    paid=provider not in self.free_providers,
                )
        self.models.update(discovered)
        return list(discovered.values())

    def get_providers_with_models(self) -> List[AIProvider]:
        """Return providers that have at least one discovered model."""
        available = {m.provider for m in self.models.values()}
        return [p for p in self.providers.values() if p.id in available]

    def get_models_for_provider(self, provider_id: str) -> List[AIModel]:
        """Return all discovered models for a given provider."""
        return [
            m for m in self.models.values() if m.provider == provider_id
        ]

    def get_model(self, model_id: str) -> Optional[AIModel]:
        return self.models.get(model_id)

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    @property
    def selected_provider(self) -> Optional[str]:
        return self._selected_provider

    @property
    def selected_model(self) -> Optional[str]:
        return self._selected_model

    @property
    def selected_model_obj(self) -> Optional[AIModel]:
        if self._selected_model:
            return self.models.get(self._selected_model)
        return None

    def set_selection(self, provider_id: str, model_id: str) -> None:
        """Record a user choice and persist it."""
        self._selected_provider = provider_id
        self._selected_model = model_id
        self.save()

    def clear_selection(self) -> None:
        self._selected_provider = None
        self._selected_model = None
        self.save()

    def auto_select_free(self) -> Optional[str]:
        """
        Automatically pick a free model if the user has no saved preference.

        Returns the chosen model id or None.  Never selects a paid provider
        automatically - only models from free providers or the known-free
        list are eligible.
        """
        if self._selected_model:
            # User already has a saved preference; honour it.
            return self._selected_model

        if not self.auto_select:
            return None

        # Prefer known-free models first, then any free-provider model.
        candidates: List[AIModel] = []
        for m in self.models.values():
            if m.is_free:
                candidates.append(m)
        # Sort so known-free models (e.g. beam-free) come first.
        candidates.sort(key=lambda m: (m.model not in self.known_free_models, m.model))
        if candidates:
            chosen = candidates[0]
            self._selected_provider = chosen.provider
            self._selected_model = chosen.model
            self.save()
            return chosen.model
        return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _is_free(self, provider: str, model: str) -> bool:
        if model in self.known_free_models:
            return True
        if provider in self.free_providers:
            return True
        for prefix in self.paid_prefixes:
            if model.startswith(prefix):
                return False
        # Unknown provider/model: err on the side of caution and treat as
        # potentially paid so it is never auto-selected.
        return provider in self.free_providers

    def provider_for_model(self, model_id: str) -> str:
        if "/" in model_id:
            return model_id.split("/", 1)[0].strip().lower() or "opencode"
        return "opencode"

    def is_selection_paid(self) -> bool:
        """True if the currently selected model is from a paid provider."""
        if not self._selected_provider:
            return False
        provider = self.providers.get(self._selected_provider)
        if provider is not None:
            return provider.paid
        return self._selected_provider not in self.free_providers
