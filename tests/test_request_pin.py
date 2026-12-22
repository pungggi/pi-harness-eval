"""Unit tests for the request pin the runner hands to the eval proxy."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import eval_runner

MODEL = "deepseek-v4.1-flash"
BASE_URL = "http://eval-proxy:8080/v1"
STOCK_PIN = {
    "model": MODEL,
    "reasoning_effort": "medium",
    "thinking": None,
    "temperature": None,
    "top_p": None,
    "max_tokens": 65536,
    "max_tokens_field": "max_tokens",
}


def _template(models: list, **provider_extra) -> Path:
    provider = {
        "baseUrl": "{{EVAL_BASE_URL}}",
        "api": "openai-completions",
        "apiKey": "{{EVAL_API_KEY}}",
        "models": models,
    }
    provider.update(provider_extra)
    path = Path(tempfile.mkdtemp(prefix="eval_pin_template_")) / "models.json"
    path.write_text(json.dumps({"providers": {"eval": provider}}), encoding="utf-8")
    return path


class BuildRequestPinTests(unittest.TestCase):
    def test_default_pin_is_the_stock_request(self) -> None:
        doc = eval_runner.generate_models_json(BASE_URL, MODEL)
        self.assertEqual(eval_runner.build_request_pin(doc, MODEL), STOCK_PIN)

    def test_thinking_level_follows_the_level_map(self) -> None:
        doc = eval_runner.generate_models_json(BASE_URL, MODEL)
        pin = eval_runner.build_request_pin
        self.assertEqual(pin(doc, MODEL, thinking="high")["reasoning_effort"], "high")
        self.assertEqual(pin(doc, MODEL, thinking="xhigh")["reasoning_effort"], "high")
        self.assertEqual(pin(doc, MODEL, thinking="minimal")["reasoning_effort"], "low")
        # off maps to null: the stock request carries no reasoning_effort.
        self.assertIsNone(pin(doc, MODEL, thinking="off")["reasoning_effort"])
        for level in ("high", "off"):
            rest = pin(doc, MODEL, thinking=level)
            self.assertEqual({k: v for k, v in rest.items() if k != "reasoning_effort"},
                             {k: v for k, v in STOCK_PIN.items() if k != "reasoning_effort"})

    def test_thinking_mode_pins_exactly_that_object(self) -> None:
        for mode in eval_runner.THINKING_MODES:
            with self.subTest(mode=mode):
                doc = eval_runner.generate_models_json(BASE_URL, MODEL, thinking_mode=mode)
                pin = eval_runner.build_request_pin(doc, MODEL)
                self.assertEqual(pin["thinking"], {"type": mode})
                self.assertEqual(pin["max_tokens"], 65536)

    def test_template_sampling_params_win_over_the_model_defaults(self) -> None:
        template = _template(
            [
                {
                    "id": "{{EVAL_MODEL}}",
                    "reasoning": True,
                    "maxTokens": 1000,
                    "samplingParams": {
                        "temperature": 0.5,
                        "max_tokens": 4096,
                        "thinking": {"type": "disabled"},
                    },
                }
            ],
            compat={"maxTokensField": "max_tokens", "supportsReasoningEffort": True},
        )
        pin = eval_runner.build_request_pin(
            eval_runner.generate_models_json(BASE_URL, MODEL, template_path=template), MODEL
        )
        self.assertEqual(pin["temperature"], 0.5)
        self.assertEqual(pin["max_tokens"], 4096)
        self.assertEqual(pin["thinking"], {"type": "disabled"})
        self.assertEqual(pin["max_tokens_field"], "max_tokens")
        # Without a thinkingLevelMap pi sends the level name itself.
        self.assertEqual(pin["reasoning_effort"], "medium")

    def test_template_without_reasoning_support_and_without_compat(self) -> None:
        template = _template([{"id": "{{EVAL_MODEL}}", "reasoning": True, "maxTokens": 1000}])
        pin = eval_runner.build_request_pin(
            eval_runner.generate_models_json(BASE_URL, MODEL, template_path=template), MODEL
        )
        self.assertIsNone(pin["reasoning_effort"])
        self.assertEqual(pin["max_tokens"], 1000)
        # pi's own default when compat.maxTokensField is not set.
        self.assertEqual(pin["max_tokens_field"], "max_completion_tokens")

    def test_level_missing_from_the_map_is_rejected(self) -> None:
        template = _template(
            [{"id": "{{EVAL_MODEL}}", "reasoning": True, "thinkingLevelMap": {"off": None, "medium": "medium"}}],
            compat={"supportsReasoningEffort": True},
        )
        doc = eval_runner.generate_models_json(BASE_URL, MODEL, template_path=template)
        self.assertEqual(eval_runner.build_request_pin(doc, MODEL)["reasoning_effort"], "medium")
        with self.assertRaises(eval_runner.ConfigError) as ctx:
            eval_runner.build_request_pin(doc, MODEL, thinking="high")
        self.assertIn("thinkingLevelMap", str(ctx.exception))

    def test_only_the_completions_api_is_supported(self) -> None:
        template = _template(
            [{"id": "{{EVAL_MODEL}}", "reasoning": True}], api="anthropic-messages"
        )
        with self.assertRaises(eval_runner.ConfigError) as ctx:
            eval_runner.build_request_pin(
                eval_runner.generate_models_json(BASE_URL, MODEL, template_path=template), MODEL
            )
        self.assertIn("openai-completions", str(ctx.exception))

    def test_missing_model_entry_is_rejected(self) -> None:
        with self.assertRaises(eval_runner.ConfigError):
            eval_runner.build_request_pin(eval_runner.generate_models_json(BASE_URL, MODEL), "other-model")

    def test_unsupported_output_limit_field_is_rejected(self) -> None:
        template = _template(
            [{"id": "{{EVAL_MODEL}}", "reasoning": True}],
            compat={"maxTokensField": "max_output_tokens"},
        )
        with self.assertRaises(eval_runner.ConfigError) as ctx:
            eval_runner.build_request_pin(
                eval_runner.generate_models_json(BASE_URL, MODEL, template_path=template), MODEL
            )
        self.assertIn("max_output_tokens", str(ctx.exception))


class SetupLabelHeaderTests(unittest.TestCase):
    def test_setup_name_adds_the_label_header(self) -> None:
        doc = eval_runner.generate_models_json(BASE_URL, MODEL, setup_name="my-setup")
        self.assertEqual(doc["providers"]["eval"]["headers"], {"X-Eval-Setup": "my-setup"})

    def test_without_setup_name_no_headers_are_added(self) -> None:
        self.assertNotIn("headers", eval_runner.generate_models_json(BASE_URL, MODEL)["providers"]["eval"])

    def test_template_headers_are_kept(self) -> None:
        template = _template([{"id": "{{EVAL_MODEL}}"}], headers={"x-a": "1"})
        doc = eval_runner.generate_models_json(BASE_URL, MODEL, template_path=template, setup_name="s")
        self.assertEqual(doc["providers"]["eval"]["headers"], {"x-a": "1", "X-Eval-Setup": "s"})


class SetupSamplingOverridesTests(unittest.TestCase):
    def test_setup_sampling_by_thinking_level_does_not_survive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setup_models = Path(tmp) / "models.json"
            setup_models.write_text(
                json.dumps(
                    {
                        "providers": {
                            "eval": {
                                "baseUrl": "http://setup-own-host:9000/v1",
                                "apiKey": "setup-own-key",
                                "models": [
                                    {
                                        "id": MODEL,
                                        "samplingParamsByThinkingLevel": {
                                            "medium": {"temperature": 0.9}
                                        },
                                        "samplingParams": {"top_p": 0.2},
                                    }
                                ],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            doc = eval_runner.generate_models_json(
                BASE_URL, MODEL, setup_models_path=setup_models, setup_name="s"
            )
        provider = doc["providers"]["eval"]
        self.assertEqual(provider["baseUrl"], BASE_URL)
        self.assertNotIn("samplingParamsByThinkingLevel", provider["models"][0])
        self.assertNotIn("samplingParams", provider["models"][0])
        pin = eval_runner.build_request_pin(doc, MODEL)
        self.assertIsNone(pin["temperature"])
        self.assertIsNone(pin["top_p"])


class ProxyCommandPinTests(unittest.TestCase):
    def test_pin_travels_as_one_env_argument(self) -> None:
        cmd = eval_runner.build_proxy_command(
            "p", "n", "img", upstream_url="http://up:9000/v1", pin=STOCK_PIN
        )
        value = next(arg for arg in cmd if arg.startswith("EVAL_PIN="))
        self.assertEqual(json.loads(value[len("EVAL_PIN=") :]), STOCK_PIN)
        self.assertEqual(cmd[cmd.index(value) - 1], "-e")

    def test_no_pin_env_without_pin_or_in_capture_mode(self) -> None:
        proxy = eval_runner.build_proxy_command("p", "n", "img", upstream_url="http://up:9000/v1")
        capture = eval_runner.build_proxy_command(
            "p", "n", "img", mode="capture", capture_dir=Path("capture-dir"), pin=STOCK_PIN
        )
        for cmd in (proxy, capture):
            self.assertFalse(any(arg.startswith("EVAL_PIN=") for arg in cmd), cmd)


if __name__ == "__main__":
    unittest.main()
