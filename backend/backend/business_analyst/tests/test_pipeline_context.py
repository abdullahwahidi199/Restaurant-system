"""Request-boundary regressions; no paid provider calls."""
import json
from dataclasses import replace

import httpx
from django.test import override_settings

from ai_assistant.audit_payloads import read_blob
from ai_assistant.models import TurnAudit
from ai_assistant.provider import DeepSeekProvider
from ai_assistant.testing import ScriptedProvider
from business_analyst.config import Limits
from business_analyst.context import principal_for
from business_analyst.engine import Engine
from business_analyst.prompts import SYSTEM_PROMPT
from business_analyst.registry import production_registry
from business_analyst.service import ConversationService
from .helpers import DOC, OTHER_DOC, DatabaseFixture, batch, definition, final, invocation
from .schema_helpers import expand_input_schemas


MAP_PREFIX = "Business Capability Map (selection metadata):\n"


def maps(request):
    return [m for m in request["messages"] if isinstance(m.get("content"), str)
            and m["content"].startswith(MAP_PREFIX)]


class PipelineContextTests(DatabaseFixture):
    def run_engine(self, responses, *, history=(), registry=None, limits=None):
        provider = ScriptedProvider(responses)
        registry = registry or production_registry(self.documents)
        answer = Engine(provider, self.documents, registry, limits or Limits()).run(
            user=self.admin, question="Explain sales and current figures.", principal=principal_for(self.admin),
            request_id="context-regression", history=history)
        return answer, provider.requests

    def test_combined_oversized_selection_runs_priority_tool_and_reports_omissions(self):
        registry = self.registry(definition())

        def answer(request):
            result = json.loads(request["messages"][-1]["content"])
            self.assertTrue(result["partial"])
            self.assertEqual(result["limit"], {
                "code": "LIMIT_EXCEEDED",
                "message": "Priority evidence ran within the existing operation budget; the listed operations were omitted.",
                "requested_operations": 3,
                "executed_operations": 1,
                "operation_limit": 1,
                "limit_scope": "batch",
            })
            self.assertEqual(result["omitted_operations"], [
                {"kind": "document", "id": DOC},
                {"kind": "document", "id": OTHER_DOC},
            ])
            self.assertEqual(result["results"][0]["data"]["output"]["value"], 3)
            return final("The priority report completed. Two supporting documents were omitted because the batch limit is one.",
                         citations=["b1:0"])

        response, requests = self.run_engine(
            [batch([DOC, OTHER_DOC], [invocation(amount=3)]), answer],
            registry=registry, limits=replace(Limits(), batch_operations=1),
        )
        self.assertEqual(len(requests), 2)
        self.assertEqual(response.sources[0]["tool_id"], "test.echo")
        self.assertIn("If a batch result is marked partial", requests[1]["messages"][0]["content"])
        # Omitted documentation can still justify a bounded continuation, so the
        # catalogue remains available while the same second call may synthesize.
        self.assertEqual(len(maps(requests[1])), 1)

    def test_partial_batch_audit_counts_only_executed_operations(self):
        provider = ScriptedProvider([
            batch([DOC, OTHER_DOC], [invocation(amount=3)]),
            final("The priority report completed; two documents were omitted by the batch limit.", citations=["b1:0"]),
        ])
        response = ConversationService(
            provider=provider,
            documents=self.documents,
            registry=self.registry(definition()),
            limits=replace(Limits(), batch_operations=1),
        ).reply(user=self.admin, question="Run the priority report and identify omitted work.")
        turn = TurnAudit.objects.get(pk=response["request_id"])
        self.assertEqual((turn.model_calls, turn.batches, turn.operations), (2, 1, 1))
        truncated = read_blob(turn.events.get(event_type="batch_truncated").payload)
        self.assertEqual((truncated["requested_operations"], truncated["executed_operations"],
                          truncated["operation_limit"]), (3, 1, 1))
        retrieval = read_blob(turn.events.get(event_type="retrieval_finished").payload)
        self.assertEqual(retrieval["error_code"], "LIMIT_EXCEEDED")
        self.assertEqual(response["message"]["sources"][0]["tool_id"], "test.echo")

    def test_synthesis_removes_only_server_map_and_preserves_history_rules_and_evidence(self):
        # A user's text resembling the map must never be deleted by content matching.
        history = [{"role": "user", "content": MAP_PREFIX + "my earlier question"},
                   {"role": "assistant", "content": "Earlier documented explanation"}]
        registry = self.registry(definition())
        answer, requests = self.run_engine(
            [batch([DOC, OTHER_DOC], [invocation(amount=3)]), final(citations=["b1:0", "b1:1", "b1:2"])],
            history=history, registry=registry)
        initial, synthesis = requests
        supplied = json.loads(initial["messages"][1]["content"].split("\n", 1)[1])
        supplied = expand_input_schemas(supplied)
        self.assertEqual(supplied, self.documents.capability_map(principal_for(self.admin), registry))
        retained = json.loads(synthesis["messages"][1]["content"].split("\n", 1)[1])
        expected_tools = [tool for domain in supplied["domains"] for tool in domain["tools"]]
        self.assertEqual(retained, expected_tools)
        self.assertEqual(synthesis["messages"][:1] + synthesis["messages"][2:5],
                         [initial["messages"][0], *history, initial["messages"][-1]])
        self.assertTrue(synthesis["messages"][0]["content"].startswith(SYSTEM_PROMPT))
        self.assertIn("Trusted server date context:", synthesis["messages"][0]["content"])
        self.assertEqual([m["role"] for m in synthesis["messages"][-2:]], ["assistant", "tool"])
        results = json.loads(synthesis["messages"][-1]["content"])["results"]
        self.assertEqual([r["evidence_id"] for r in results], ["b1:0", "b1:1", "b1:2"])
        self.assertEqual(results[0]["data"], self.documents.fetch(DOC, principal_for(self.admin)))
        self.assertEqual(results[2]["data"]["output"]["value"], 3)
        self.assertEqual(len(answer.sources), 3)
        self.assertEqual(synthesis["tools"], initial["tools"])
        self.assertEqual(synthesis["tool_choice"], "auto")

    def test_selection_errors_restore_catalog_then_success_moves_to_synthesis(self):
        for first in (batch(["invalid_id"]), batch([DOC, "invalid_id"])):
            with self.subTest(first=first):
                _, requests = self.run_engine([first, batch([OTHER_DOC], call_id="retry"), final(citations=["b2:0"])])
                self.assertEqual([len(maps(r)) for r in requests], [1, 1, 0])
                self.assertEqual(maps(requests[1]), maps(requests[0]))

    def test_additional_retrieval_remains_available_and_restores_map_without_extra_call(self):
        _, requests = self.run_engine([batch(), batch([OTHER_DOC], call_id="additional"),
                                      final(citations=["b1:0", "b2:0"])])
        self.assertEqual([len(maps(r)) for r in requests], [1, 0, 1])
        self.assertEqual(maps(requests[0]), maps(requests[2]))
        self.assertEqual(sum(m["role"] == "tool" for m in requests[2]["messages"]), 2)

    def test_citation_repair_restores_catalog_and_successful_evidence_ids(self):
        _, requests = self.run_engine([batch(), final(citations=["forged"]), final()])
        self.assertEqual([len(maps(r)) for r in requests], [1, 0, 1])
        self.assertIn('The only permitted citation IDs are: ["b1:0"]', requests[2]["messages"][-1]["content"])
        self.assertEqual([m for m in requests[1]["messages"] if m["role"] == "tool"],
                         [m for m in requests[2]["messages"] if m["role"] == "tool"])

    def test_selected_tool_can_be_called_again_with_its_complete_parameter_contract(self):
        registry = self.registry(definition())
        def continue_tool(request):
            metadata = json.loads(request["messages"][1]["content"].split("\n", 1)[1])
            self.assertEqual(metadata, registry.capabilities("dashboard"))
            # Optional defaults, enums and limits remain available to continuation.
            self.assertEqual(metadata[0]["parameters"]["properties"]["label"]["default"], "test")
            return batch([], [invocation(invocation_id="echo_next", amount=4)], call_id="next_page")
        answer, requests = self.run_engine([
            batch([], [invocation(amount=3)]), continue_tool, final(citations=["b1:0", "b2:0"])], registry=registry)
        self.assertEqual([len(maps(r)) for r in requests], [1, 0, 1])
        self.assertEqual(len(answer.sources), 2)

    def test_paginated_record_selection_keeps_catalog_for_a_different_tool(self):
        def select_summary(request):
            catalog = json.loads(maps(request)[0]["content"].split("\n", 1)[1])
            catalog = expand_input_schemas(catalog)
            tools = {t["id"]: t for domain in catalog["domains"] for t in domain["tools"]}
            self.assertIn("get_contractor_summary", tools)
            self.assertIn("date_from", tools["get_contractor_summary"]["parameters"]["properties"])
            result = json.loads(request["messages"][-1]["content"])["results"][0]
            self.assertIn("pagination", result["data"]["output"])
            return batch([], [invocation("get_contractor_summary", "summary")], call_id="summary_call")
        _, requests = self.run_engine([batch([], [invocation("list_contractors", "resolve")]), select_summary,
                                       final(citations=["b2:0"])])
        # The map is retained for the different-tool selection, then omitted
        # once that complete summary succeeds and synthesis can begin.
        self.assertEqual([len(maps(r)) for r in requests], [1, 1, 0])

    def test_followup_has_fresh_complete_selection_and_preserves_history_in_synthesis(self):
        provider = ScriptedProvider([batch(), final(), batch([OTHER_DOC], call_id="followup"), final()])
        service = ConversationService(provider=provider)
        first = service.reply(user=self.admin, question="First question")
        second = service.reply(user=self.admin, question="Follow-up question", conversation_id=first["conversation_id"])
        self.assertEqual(second["conversation_id"], first["conversation_id"])
        self.assertEqual([len(maps(r)) for r in provider.requests], [1, 0, 1, 0])
        self.assertEqual(provider.requests[3]["messages"][1:4], [
            {"role": "user", "content": "First question"},
            {"role": "assistant", "content": first["message"]["content"]},
            {"role": "user", "content": "Follow-up question"}])

    @override_settings(DEEPSEEK_API_KEY="stage1-synthetic-key", DEEPSEEK_MODEL="deepseek-flash", DEEPSEEK_REASONING_EFFORT="none")
    def test_wire_and_central_audit_capture_same_compacted_request(self):
        sent = []
        def handle(request):
            sent.append(json.loads(request.content))
            completion = batch() if len(sent) == 1 else final()
            return httpx.Response(200, json={"choices": [{"message": completion.message(), "finish_reason": completion.finish_reason}]})
        provider = DeepSeekProvider(transport=httpx.MockTransport(handle))
        response = ConversationService(provider=provider).reply(user=self.admin, question="Explain sales.")
        turn = TurnAudit.objects.get(pk=response["request_id"])
        captured = [read_blob(e.payload)["payload"] for e in turn.events.filter(event_type="model_request").select_related("payload")]
        self.assertEqual(captured, sent)
        self.assertEqual([len(maps(r)) for r in captured], [1, 0])
        self.assertEqual((turn.model_calls, turn.batches), (2, 1))
