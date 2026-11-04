from dataclasses import replace

from django.test import SimpleTestCase, override_settings

from ai_assistant.errors import AssistantError
from ai_assistant.model_configuration import ModelConfiguration
from business_analyst.config import Limits
from business_analyst.context_budget import assess_context, estimate_tokens
from business_analyst.executor import BATCH_DEFINITION


class ContextBudgetTests(SimpleTestCase):
    def test_estimator_uses_lexical_floor_instead_of_assuming_four_characters_per_token(self):
        value = {"content": "a " * 1000}
        self.assertGreaterEqual(estimate_tokens(value), 1000)

    @override_settings(DEEPSEEK_MODEL_CONTEXT_TOKENS={
        "deepseek-flash": 12000,
        "deepseek-v4-pro": 24000,
    })
    def test_model_specific_window_and_reserved_output_control_preflight(self):
        messages = [{"role": "user", "content": "analysis " * 4500}]
        limits = replace(Limits(), output_tokens=2400, context_safety_tokens=1000,
                         context_bytes=200000)
        flash = assess_context(messages=messages, tools=[BATCH_DEFINITION], tool_choice="auto",
                               configuration=ModelConfiguration("deepseek-flash"), limits=limits)
        pro = assess_context(messages=messages, tools=[BATCH_DEFINITION], tool_choice="auto",
                             configuration=ModelConfiguration("deepseek-v4-pro"), limits=limits)
        self.assertFalse(flash.fits)
        self.assertTrue(pro.fits)
        self.assertEqual(flash.reserved_output_tokens, 2400)
        self.assertEqual(flash.safety_margin_tokens, 1000)
        self.assertEqual((flash.context_window_tokens, pro.context_window_tokens), (12000, 24000))
        self.assertEqual(flash.audit()["estimation_method"], "max(utf8_bytes_div_3,lexical_floor)")

    @override_settings(DEEPSEEK_MODEL_CONTEXT_TOKENS={"deepseek-flash": 128000})
    def test_missing_model_budget_fails_configuration_safely(self):
        with self.assertRaises(AssistantError) as caught:
            ModelConfiguration("deepseek-v4-pro").context_window_tokens
        self.assertEqual(caught.exception.code, "configuration_invalid")

    @override_settings(DEEPSEEK_MODEL_CONTEXT_TOKENS={"deepseek-flash": 128000})
    def test_application_byte_limit_covers_complete_provider_payload(self):
        messages = [{"role": "user", "content": "small"}]
        limits = replace(Limits(), context_bytes=500)
        assessment = assess_context(
            messages=messages, tools=[BATCH_DEFINITION], tool_choice="auto",
            configuration=ModelConfiguration("deepseek-flash"), limits=limits,
        )
        self.assertLess(assessment.message_bytes, limits.context_bytes)
        self.assertGreater(assessment.payload_bytes, limits.context_bytes)
        self.assertFalse(assessment.fits)
