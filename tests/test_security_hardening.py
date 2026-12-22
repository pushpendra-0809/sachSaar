"""Security hardening regression tests (Phase 4B).

All external calls are mocked; no real evidence or network requests occur.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from modules.extraction.providers import (
    ExternalEvidenceBlockedError,
    GeminiProvider,
    OfflineModeError,
    OllamaProvider,
)
from ui.demo import lock_down_settings


class TestDemoLockdown(unittest.TestCase):
    def test_lock_down_clears_credentials_enables_offline_and_disables_asr(self) -> None:
        seeded = {
            "GEMINI_API_KEY": "placeholder-not-real",
            "GEMINI_MODEL": "gemini-test",
            "SACHSAAR_LLM_API_KEY": "placeholder-not-real",
            "SACHSAAR_LLM_BASE_URL": "https://example.invalid",
            "SACHSAAR_LLM_MODEL": "some-model",
            "SACHSAAR_LLM_PROVIDER": "gemini",
            "SACHSAAR_OLLAMA_URL": "https://remote.invalid",
            "SACHSAAR_OLLAMA_MODEL": "llama3.2:3b",
            "SACHSAAR_OFFLINE": "false",
            "SACHSAAR_ASR_LIVE": "true",
        }
        with mock.patch.dict(os.environ, seeded, clear=False):
            lock_down_settings()
            for key in (
                "GEMINI_API_KEY",
                "GEMINI_MODEL",
                "SACHSAAR_LLM_API_KEY",
                "SACHSAAR_LLM_BASE_URL",
                "SACHSAAR_LLM_MODEL",
                "SACHSAAR_LLM_PROVIDER",
                "SACHSAAR_OLLAMA_URL",
                "SACHSAAR_OLLAMA_MODEL",
            ):
                self.assertNotIn(key, os.environ, f"{key} must be removed by lock_down_settings()")
            self.assertEqual(os.environ["SACHSAAR_OFFLINE"], "true")
            self.assertEqual(os.environ["SACHSAAR_ASR_LIVE"], "false")


class TestOllamaUrlSecurity(unittest.TestCase):
    def test_offline_ollama_accepts_loopback_urls(self) -> None:
        with mock.patch.dict(os.environ, {"SACHSAAR_OFFLINE": "true"}, clear=False):
            for url in (
                "http://localhost:11434",
                "http://127.0.0.1:11434",
                "http://[::1]:11434",
            ):
                with self.subTest(url=url):
                    provider = OllamaProvider(model_name="llama3.2:3b", base_url=url)
                    self.assertEqual(provider.base_url, url)

    def test_offline_ollama_rejects_external_urls(self) -> None:
        with mock.patch.dict(os.environ, {"SACHSAAR_OFFLINE": "true"}, clear=False):
            for url in (
                "https://example.com:11434",
                "http://10.0.0.5:11434",
                "http://ollama.remote.internal:11434",
            ):
                with self.subTest(url=url):
                    with self.assertRaises(OfflineModeError):
                        OllamaProvider(model_name="llama3.2:3b", base_url=url)

        # Also verify generate() rejects if offline mode turns on after __init__
        with mock.patch.dict(os.environ, {"SACHSAAR_OFFLINE": "false"}, clear=False):
            provider = OllamaProvider(model_name="llama3.2:3b", base_url="https://example.com:11434")
        with mock.patch.dict(os.environ, {"SACHSAAR_OFFLINE": "true"}, clear=False):
            with mock.patch("urllib.request.urlopen") as mocked:
                with self.assertRaises(OfflineModeError):
                    provider.generate("test prompt")
                mocked.assert_not_called()

    def test_invalid_url_schemes_rejected(self) -> None:
        for bad_url in (
            "file:///etc/passwd",
            "ftp://localhost:11434",
            "localhost:11434",
            "",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    OllamaProvider(model_name="llama3.2:3b", base_url=bad_url)


class TestGeminiSyntheticGuard(unittest.TestCase):
    def test_gemini_refuses_unauthorized_evidence_before_network(self) -> None:
        provider = GeminiProvider(model_name="gemini-test-model")
        with mock.patch.dict(
            os.environ,
            {"SACHSAAR_OFFLINE": "false", "GEMINI_MODEL": "gemini-test-model"},
            clear=False,
        ):
            with mock.patch("modules.extraction.providers.gemini_generate") as mocked:
                with self.assertRaises(ExternalEvidenceBlockedError):
                    provider.generate("unverified case payload")
                mocked.assert_not_called()

    def test_gemini_permits_explicitly_authorized_synthetic_evidence(self) -> None:
        provider = GeminiProvider(
            model_name="gemini-test-model",
            allow_external_synthetic=True,
        )
        with mock.patch.dict(
            os.environ,
            {"SACHSAAR_OFFLINE": "false", "GEMINI_MODEL": "gemini-test-model"},
            clear=False,
        ):
            with mock.patch(
                "modules.extraction.providers.gemini_generate",
                return_value='{"schema_version": "1.0", "events": []}',
            ) as mocked:
                output = provider.generate("synthetic case payload")
                mocked.assert_called_once()
        self.assertIn("events", output)


if __name__ == "__main__":
    unittest.main()
