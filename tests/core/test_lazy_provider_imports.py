"""Guard import costs in a fresh interpreter, independent of pytest collection."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_entry_and_factories_do_not_load_optional_backends(tmp_path: Path):
    probe = """
import sys
from sonicinput import main
from sonicinput.ai import AIClientFactory
from sonicinput.speech import SpeechServiceFactory
from sonicinput.speech.sherpa_runtime import configure_sherpa_dll_search_path

configure_sherpa_dll_search_path()
unexpected = {
    "onnxruntime",
    "sherpa_onnx",
    "sonicinput.speech.groq_speech_service",
    "sonicinput.speech.sherpa_engine",
    "sonicinput.ai.groq",
    "sonicinput.ai.nvidia",
    "sonicinput.ai.openai_compatible",
    "sonicinput.ai.openrouter",
}.intersection(sys.modules)
assert not unexpected, unexpected
"""
    result = subprocess.run(
        [sys.executable, "-c", probe],
        env={**os.environ, "APPDATA": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("package_name", ["speech", "ai"])
def test_lazy_provider_exports_preserve_class_identity(package_name: str):
    from importlib import import_module

    package = import_module(f"sonicinput.{package_name}")
    for name in package.__all__:
        cls = getattr(package, name)
        assert cls is getattr(import_module(cls.__module__), name)
        assert vars(package)[name] is cls
    with pytest.raises(AttributeError):
        getattr(package, "UnknownProvider")
