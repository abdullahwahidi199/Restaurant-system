"""Explicitly opted-in real DeepSeek turns against isolated synthetic Menu data."""
import json
import os
from datetime import date
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.test import override_settings
from ai_assistant.audit_payloads import read_blob
from business_analyst.models import TurnAudit
from business_analyst.service import ConversationService
from .test_menu_tools import MenuFixture

QUESTIONS = [
    "List all our currently available dishes.",
    "Give me the complete profile of Chicken Burger.",
    "What ingredients does Qabuli require?",
    "Which dishes use rice?",
    "Which platters contain French fries?",
    "Why is Oil dish unavailable?",
    "How many prepared portions do we currently have?",
    "Which dishes have the highest estimated profit per unit?",
    "Show dishes without recipes.",
    "Which products belong to the Grill station?",
    "What are customers saying about Chicken Burger?",
    "How many reviews did we receive during October 2026?",
    "What were our top-selling dishes in September 2026?",
    "Compare dish and platter sales during October 2026.",
    "Which category generated the most revenue?",
    "Explain why our current estimated menu profit differs from actual financial profit.",
]
ARTIFACTS = Path(__file__).resolve().parents[4] / "artifacts/business_analyst_menu"


@skipUnless(os.environ.get("BUSINESS_ANALYST_LIVE_MENU") == "1", "Explicit opt-in required for real DeepSeek Menu checks")
class MenuLiveTests(MenuFixture):
    def test_sixteen_representative_questions(self):
        key = os.environ.get("DEEPSEEK_API_KEY", "")
        self.assertTrue(key, "A configured live credential is required")
        selected = {int(n) for n in os.environ.get("BUSINESS_ANALYST_MENU_LIVE_CASES", "").split(",") if n}
        self.assertTrue(selected.issubset(set(range(1, len(QUESTIONS) + 1))))
        target = Path(os.environ.get("BUSINESS_ANALYST_MENU_LIVE_OUTPUT", str(ARTIFACTS / "live.json")))
        rows = []
        for number, question in enumerate(QUESTIONS, 1):
            if selected and number not in selected:
                continue
            with self.subTest(case=number), override_settings(DEEPSEEK_API_KEY=key,
                    BUSINESS_ANALYST_LIMITS={"provider_timeout": 60, "turn_seconds": 180}), \
                    patch("business_analyst.engine.timezone.localdate", return_value=date(2026, 11, 1)):
                row = {"case": number, "question": question, "mode": "live_deepseek_synthetic_database", "validation": "failed"}
                rows.append(row)
                try:
                    result = ConversationService().reply(user=self.admin, question=question)
                    turn = TurnAudit.objects.get(pk=result["request_id"])
                    selections, operations, evidence = [], [], []
                    for event in turn.events.select_related("payload").order_by("sequence"):
                        payload = read_blob(event.payload)
                        if event.event_type == "model_response":
                            for choice in payload.get("response", {}).get("choices", []):
                                for call in choice.get("message", {}).get("tool_calls", []):
                                    selections.append({"function": call["function"]["name"], "arguments": json.loads(call["function"]["arguments"])})
                        elif event.event_type == "operation_finished":
                            operations.append(payload)
                        elif event.event_type == "tool_result":
                            for item in payload.get("result", {}).get("results", []):
                                if item["ok"] and item["kind"] == "tool":
                                    evidence.append(item)
                    row.update(answer=result["message"]["content"], kind=result["message"]["kind"],
                        sources=result["message"]["sources"], status=turn.status, model=turn.model,
                        configuration=turn.model_configuration, model_calls=turn.model_calls, batches=turn.batches,
                        duration_ms=turn.duration_ms, usage=turn.usage, selections=selections, operations=operations,
                        tool_evidence=evidence)
                    self.assertEqual(turn.status, "completed")
                    self.assertEqual(row["kind"], "answer")
                    self.assertTrue(row["sources"])
                    successful = {op["evidence_id"] for op in operations if op["ok"]}
                    self.assertTrue({s["evidence_id"] for s in row["sources"]} <= successful)
                    self.assertTrue(all(s["function"] == "retrieve_business_context" for s in selections))
                    self.assertTrue(all(op["ok"] for op in operations), [op for op in operations if not op["ok"]])
                    text = row["answer"].lower().replace(",", "")
                    if number == 1:
                        for name in ("chicken burger", "french fries", "qabuli", "tea"):
                            self.assertIn(name, text)
                        self.assertNotIn("family platter", text)
                        self.assertNotIn("empty platter", text)
                        self.assertNotRegex(text, r"\bno platters are(?: available| sellable)?[.!]")
                        self.assertNotRegex(text, r"\bno platters (?:are|have been) (?:set up|configured|available|sellable)\b")
                        self.assertNotRegex(text, r"\bno (?:available|sellable) platters\b")
                    elif number == 2:
                        self.assertIn("chicken burger", text)
                        self.assertRegex(text, r"\b120(?:\.00)?\b")
                    elif number == 3:
                        self.assertIn("rice", text)
                        self.assertTrue("0.3" in text or "300" in text)
                    elif number == 4:
                        self.assertIn("chicken burger", text)
                        self.assertIn("qabuli", text)
                    elif number == 5:
                        self.assertIn("family platter", text)
                    elif number == 6:
                        self.assertTrue("oil" in text or "stock" in text)
                    elif number == 7:
                        self.assertRegex(text, r"\b7(?:\.00)?\b")
                    elif number == 8:
                        self.assertIn("qabuli", text)
                        self.assertRegex(text, r"\b144(?:\.00)?\b")
                        self.assertNotIn("family platter", text)
                        self.assertNotIn("rupee", text)
                    elif number == 9:
                        self.assertIn("recipe missing", text)
                        self.assertIn("uncategorized", text)
                    elif number == 10:
                        self.assertIn("chicken burger", text)
                    elif number == 11:
                        self.assertTrue("fresh" in text or "cold" in text)
                    elif number == 12:
                        self.assertRegex(text, r"\b(?:4|four)\b")
                        self.assertNotIn("utc", text)
                    elif number == 13:
                        self.assertIn("tea", text)
                        self.assertIn("chicken burger", text)
                    elif number == 14:
                        for amount in ("370", "225"):
                            self.assertRegex(text, rf"\b{amount}(?:\.00)?\b")
                    elif number == 15:
                        self.assertIn("meals", text)
                        self.assertRegex(text, r"\b815(?:\.00)?\b")
                    elif number == 16:
                        self.assertTrue(any(word in text for word in ("overhead", "wage", "payroll", "rent")))
                    row["validation"] = "passed"
                except Exception as error:
                    row["error"] = getattr(error, "code", type(error).__name__)
                    raise
                finally:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
