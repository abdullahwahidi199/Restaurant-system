"""Opt-in before/after writing evaluation through the unchanged real service.

Only synthetic fixtures are sent to the configured provider. The baseline prompt
is supplied as a file so the production code needs no alternate prompt or mode.
"""
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.test import override_settings
from ai_assistant.audit_payloads import read_blob
from business_analyst.models import TurnAudit
from business_analyst.prompts import SYSTEM_PROMPT
from business_analyst.service import ConversationService
from expenses.models import Expenses
from users.models import Staff
from .contractor_data import create_data
from .expense_data import create_expense_data
from .helpers import DatabaseFixture


ARTIFACTS = Path(__file__).resolve().parents[4] / "artifacts/business_analyst_response_style"
QUESTIONS = [
    "Why might contractor outstanding balances differ from unpaid service invoice balances?",
    "Explain contracts, invoices, payments, and outstanding balances.",
    "Give me a contractor financial overview.",
    "How much did we spend during September?",
    "Compare contractor costs with ordinary expenses.",
    "How many contractors do we have?",
    "Explain in technical detail, with formulas, why total contractor outstanding balances can differ from the sum of unpaid invoice balances. Use a hypothetical corrected invoice of AFN 100 with AFN 120 in retained payments, and a second unpaid invoice of AFN 80. Clearly mark this as an illustration, not our data.",
]


@skipUnless(os.environ.get("BUSINESS_ANALYST_LIVE_RESPONSE_STYLE") == "1", "Explicit opt-in required for live writing comparison")
class ResponseStyleLiveComparisonTests(DatabaseFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        create_data(cls.restaurant, cls.branch, Staff.objects.get(user=cls.admin))
        create_expense_data(cls.restaurant, cls.branch)
        # Reuse existing monetary edge cases in the requested September period.
        # QuerySet.update avoids the known date-change history serialization bug.
        for expense in Expenses.objects.filter(restaurant=cls.restaurant, branch=cls.branch, date__year=2026, date__month=1):
            Expenses.objects.filter(pk=expense.pk).update(date=date(2026, 9, min(expense.date.day, 30)))

    def test_before_after_operator_questions(self):
        key = os.environ.get("DEEPSEEK_API_KEY", "")
        self.assertTrue(key, "A configured live provider credential is required")
        baseline = Path(os.environ.get("BUSINESS_ANALYST_RESPONSE_STYLE_BASELINE", str(ARTIFACTS / "before.prompt.txt"))).read_text(encoding="utf-8")
        self.assertNotEqual(baseline, SYSTEM_PROMPT)
        rows = []
        after_only = os.environ.get("BUSINESS_ANALYST_RESPONSE_STYLE_AFTER_ONLY") == "1"
        variants = (("after", SYSTEM_PROMPT),) if after_only else (("before", baseline), ("after", SYSTEM_PROMPT))
        selected = os.environ.get("BUSINESS_ANALYST_RESPONSE_STYLE_CASES", "").split(",")
        target = Path(os.environ.get("BUSINESS_ANALYST_RESPONSE_STYLE_OUTPUT", str(ARTIFACTS / ("after.comparison.json" if after_only else "comparison.json"))))
        for number, question in enumerate(QUESTIONS, 1):
            if selected != [""] and str(number) not in selected:
                continue
            for label, prompt in variants:
                # Allow a slow remote evaluation without changing production limits.
                with self.subTest(case=number, prompt=label), override_settings(DEEPSEEK_API_KEY=key,
                        BUSINESS_ANALYST_LIMITS={"provider_timeout": 60, "turn_seconds": 180}), \
                        patch("business_analyst.engine.system_prompt_for", return_value=prompt), \
                        patch("business_analyst.engine.timezone.localdate", return_value=date(2026, 11, 1)):
                    row = {"case": number, "prompt": label, "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                        "question": question, "validation": "failed"}
                    rows.append(row)
                    try:
                        response = ConversationService().reply(user=self.admin, question=question)
                        turn = TurnAudit.objects.get(pk=response["request_id"])
                        selections, operations, rejected = [], [], 0
                        for event in turn.events.select_related("payload").order_by("sequence"):
                            payload = read_blob(event.payload)
                            if event.event_type == "model_response":
                                for choice in payload.get("response", {}).get("choices", []):
                                    for call in choice.get("message", {}).get("tool_calls", []):
                                        selections.append({"function": call["function"]["name"], "arguments": json.loads(call["function"]["arguments"])})
                            elif event.event_type == "operation_finished":
                                operations.append(payload)
                            elif event.event_type == "answer_rejected":
                                rejected += 1
                        row.update(answer=response["message"]["content"], kind=response["message"]["kind"],
                            sources=response["message"]["sources"], selections=selections, operations=operations,
                            model=turn.model, configuration=turn.model_configuration, status=turn.status,
                            model_calls=turn.model_calls, batches=turn.batches, answer_rejections=rejected,
                            usage=turn.usage, duration_ms=turn.duration_ms)
                        row["words"] = len(re.findall(r"\b[\w'-]+\b", row["answer"]))
                        self.assertEqual(turn.status, "completed")
                        self.assertEqual(row["kind"], "answer")
                        self.assertTrue(row["sources"])
                        successful = {op["evidence_id"] for op in operations if op["ok"]}
                        self.assertTrue({source["evidence_id"] for source in row["sources"]} <= successful)
                        self.assertTrue(all(op["ok"] for op in operations), operations)
                        self.assertTrue(all(s["function"] == "retrieve_business_context" for s in selections))
                        text = row["answer"].lower().replace(",", "")
                        if number == 2:
                            self.assertTrue(all(word in text for word in ("contract", "invoice", "payment", "balance")))
                        elif number == 3:
                            for amount in ("425", "150", "275"):
                                self.assertRegex(text, rf"\b{amount}(?:\.00)?\b")
                        elif number == 4:
                            self.assertRegex(text, r"\b1810(?:\.00)?\b")
                            expense_calls = [t for s in selections for t in s["arguments"].get("tools", []) if t["tool_id"] == "get_expense_summary"]
                            self.assertTrue(any(t["parameters"].get("date_from") == "2026-09-01" and t["parameters"].get("date_to") == "2026-09-30" for t in expense_calls))
                        elif number == 5:
                            for amount in ("425", "1850"):
                                self.assertRegex(text, rf"\b{amount}(?:\.00)?\b")
                        elif number == 6:
                            self.assertRegex(text, r"\b(?:3|three)\b")
                        elif number == 7:
                            for amount in ("60", "80"):
                                self.assertRegex(text, rf"\b{amount}(?:\.00)?\b")
                            self.assertTrue("illustrat" in text or "hypothetical" in text)
                        row["validation"] = "passed"
                    except Exception as error:
                        row["error"] = getattr(error, "code", type(error).__name__)
                        raise
                    finally:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
