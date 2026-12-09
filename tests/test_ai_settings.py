"""
Tests for the AI provider/model registry (ai_settings.py).

Fully unit-tested; no OpenCode binary or network access required.
"""

import json
from pathlib import Path

import opencode_client as oc
from ai_settings import ModelRegistry


def _tmp_settings(tmp_path):
    return str(tmp_path / "nova_settings.json")


def test_detect_models_groups_by_provider():
    registry = ModelRegistry(settings_file=_tmp_settings(Path("/tmp")))
    names = [
        "opencode/beam-free",
        "openai/gpt-5.6-sol",
        "google/gemini-2.5-flash-lite",
        "anthropic/claude-3",
    ]
    models = registry.detect_models(names)
    ids = {m.model for m in models}
    assert ids == set(names)

    opencode_models = registry.get_models_for_provider("opencode")
    assert [m.model for m in opencode_models] == ["opencode/beam-free"]

    openai_models = registry.get_models_for_provider("openai")
    assert [m.model for m in openai_models] == ["openai/gpt-5.6-sol"]

    # Provider auto-created for unknown prefix.
    assert "anthropic" in registry.providers


def test_free_vs_paid_classification():
    registry = ModelRegistry(settings_file=_tmp_settings(Path("/tmp")))
    registry.detect_models(
        ["opencode/beam-free", "openai/gpt-5.6-sol", "ollama/llama3"]
    )
    assert registry.get_model("opencode/beam-free").is_free is True
    assert registry.get_model("ollama/llama3").is_free is True
    assert registry.get_model("openai/gpt-5.6-sol").is_free is False


def test_auto_select_free_never_picks_paid():
    registry = ModelRegistry(settings_file=_tmp_settings(Path("/tmp")))
    registry.detect_models(
        ["openai/gpt-5.6-sol", "anthropic/claude-3", "opencode/beam-free"]
    )
    chosen = registry.auto_select_free()
    assert chosen == "opencode/beam-free", f"Expected free model, got {chosen}"


def test_auto_select_free_honours_saved_selection():
    settings_file = _tmp_settings(Path("/tmp"))
    registry = ModelRegistry(settings_file=settings_file)
    # Save a paid preference explicitly.
    registry.set_selection("openai", "openai/gpt-5.6-sol")
    registry.detect_models(["opencode/beam-free", "openai/gpt-5.6-sol"])
    chosen = registry.auto_select_free()
    # Saved preference is honoured even though it is paid.
    assert chosen == "openai/gpt-5.6-sol"


def test_auto_select_free_no_models():
    registry = ModelRegistry(settings_file=_tmp_settings(Path("/tmp")))
    assert registry.auto_select_free() is None


def test_selection_properties_and_save(tmp_path):
    settings_file = str(tmp_path / "nova_settings.json")
    registry = ModelRegistry(settings_file=settings_file)
    registry.detect_models(["opencode/beam-free", "openai/gpt-5.6-sol"])
    registry.set_selection("openai", "openai/gpt-5.6-sol")
    assert registry.selected_provider == "openai"
    assert registry.selected_model == "openai/gpt-5.6-sol"
    assert registry.is_selection_paid() is True

    # Persisted to disk.
    with open(settings_file, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    assert data["ai_provider"] == "openai"
    assert data["ai_model"] == "openai/gpt-5.6-sol"


def test_load_saved_selection(tmp_path):
    settings_file = str(tmp_path / "nova_settings.json")
    with open(settings_file, "w", encoding="utf-8") as fh:
        json.dump(
            {"ai_provider": "google", "ai_model": "google/gemini-2.5-flash-lite"},
            fh,
        )
    registry = ModelRegistry(settings_file=settings_file)
    assert registry.selected_provider == "google"
    assert registry.selected_model == "google/gemini-2.5-flash-lite"
    # Saved model is registered even if not yet detected.
    assert registry.get_model("google/gemini-2.5-flash-lite") is not None


def test_is_rate_limit():
    assert oc.OpenCodeClient.is_rate_limit("Free usage limit reached") is True
    assert oc.OpenCodeClient.is_rate_limit("rate limit exceeded") is True
    assert oc.OpenCodeClient.is_rate_limit("HTTP 429") is True
    assert oc.OpenCodeClient.is_rate_limit("quota exhausted") is True
    assert oc.OpenCodeClient.is_rate_limit("connection refused") is False
    assert oc.OpenCodeClient.is_rate_limit("") is False


def test_provider_for_model():
    registry = ModelRegistry(settings_file=_tmp_settings(Path("/tmp")))
    assert registry.provider_for_model("openai/gpt-5.6-sol") == "openai"
    assert registry.provider_for_model("opencode/beam-free") == "opencode"
    assert registry.provider_for_model("noprefixmodel") == "opencode"


def test_runtime_sanity(monkeypatch):
    """Imports used by ui at runtime resolve without OpenCode."""
    registry = ModelRegistry(settings_file=_tmp_settings(Path("/tmp")))
    assert isinstance(registry.providers, dict)
    assert registry.get_providers_with_models() == []
