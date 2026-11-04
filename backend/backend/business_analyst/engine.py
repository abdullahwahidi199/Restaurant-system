import json
import time
from dataclasses import dataclass
from django.utils import timezone
from ai_assistant.auditing import current

from ai_assistant.errors import AssistantError
from ai_assistant.model_configuration import ModelConfiguration

from .context import principal_for
from .context_budget import assess_context
from .evidence import compact_batch_result, essential_tool_projection, evidence_metrics
from .errors import OperationError
from .executor import BATCH_DEFINITION, BatchExecutor
from .input_schemas import DEFAULT_FORMAT, FORMATS, present_input_schemas
from .prompts import system_prompt_for
from .registry import json_bytes


@dataclass(frozen=True)
class Answer:
    kind: str
    content: str
    sources: list


class Engine:
    def __init__(self, provider, documents, registry, limits, *, audit=None,
                 capability_format=DEFAULT_FORMAT):
        if capability_format not in FORMATS:
            raise ValueError(f"Unsupported capability map representation: {capability_format}")
        self.provider, self.documents, self.registry, self.limits = provider, documents, registry, limits
        self.audit = audit or (lambda event, metadata: None)
        # Python-only development switch for controlled benchmarks/rollback. All
        # formats are generated from the same expanded authoritative registry map.
        self.capability_format = capability_format

    def run(self, *, user, question, principal, history=(), request_id, configuration=None):
        configuration = configuration or ModelConfiguration.resolve()
        deadline = time.monotonic() + self.limits.turn_seconds
        executor = BatchExecutor(self.documents, self.registry, self.limits, audit=self.audit)
        capability_map = self.documents.capability_map(principal, self.registry)
        presented_map = present_input_schemas(capability_map, self.capability_format)
        system_prompt = system_prompt_for(self.capability_format)
        date_context = {"today": timezone.localdate().isoformat(), "timezone": timezone.get_current_timezone_name()}
        system_message = {
            "role": "system",
            "content": system_prompt + "\nTrusted server date context: " + json_bytes(date_context).decode("utf-8"),
        }
        conversation_messages = [*history, {"role": "user", "content": question}]
        messages = [
            system_message,
            {"role": "user", "content": "Business Capability Map (selection metadata):\n" + json_bytes(presented_map).decode("utf-8")},
            *conversation_messages,
        ]
        evidence, retrieval_rounds, repair_count = {}, 0, 0
        batch_records = []
        selection_required = True
        force_synthesis = False
        synthesis_reason = None
        seen_call_ids = set()
        for number in range(1, self.limits.model_requests + 1):
            if principal_for(user).binding != principal.binding:
                raise AssistantError("context_changed", "Your authorized context changed. Start a new conversation.", 409)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssistantError("turn_timeout", "The Business Analyst turn timed out.", 504)
            remaining_operations = max(0, self.limits.turn_operations - executor.operation_count)
            if evidence and remaining_operations <= self.limits.synthesis_operation_reserve:
                force_synthesis = True
                synthesis_reason = ("turn_operation_budget_exhausted" if remaining_operations == 0
                                    else "remaining_operation_budget_reserved_for_synthesis")
            request_messages, request_tools, tool_choice, full_map, context_mode = self._request_context(
                messages=messages, system_message=system_message,
                conversation_messages=conversation_messages, capability_map=capability_map,
                evidence=evidence, batch_records=batch_records,
                selection_required=selection_required, force_synthesis=force_synthesis,
                minimal=False,
            )
            assessment = assess_context(messages=request_messages, tools=request_tools, tool_choice=tool_choice,
                                        configuration=configuration, limits=self.limits)
            if not assessment.fits and evidence:
                force_synthesis = True
                synthesis_reason = synthesis_reason or "normal_context_did_not_fit"
                request_messages, request_tools, tool_choice, full_map, context_mode = self._request_context(
                    messages=messages, system_message=system_message,
                    conversation_messages=conversation_messages, capability_map=capability_map,
                    evidence=evidence, batch_records=batch_records,
                    selection_required=False, force_synthesis=True, minimal=False,
                )
                assessment = assess_context(messages=request_messages, tools=request_tools, tool_choice=tool_choice,
                                            configuration=configuration, limits=self.limits)
            if not assessment.fits and evidence:
                synthesis_reason = "minimal_evidence_compaction"
                request_messages, request_tools, tool_choice, full_map, context_mode = self._request_context(
                    messages=messages, system_message=system_message,
                    conversation_messages=conversation_messages[-1:], capability_map=capability_map,
                    evidence=evidence, batch_records=batch_records,
                    selection_required=False, force_synthesis=True, minimal=True,
                )
                assessment = assess_context(messages=request_messages, tools=request_tools, tool_choice=tool_choice,
                                            configuration=configuration, limits=self.limits)
            self.audit("context_budget", {
                "model_request_number": number,
                "model": configuration.model,
                "stage": "final_synthesis" if force_synthesis else "selection_or_continuation",
                "full_capability_map_included": full_map,
                "context_mode": context_mode,
                "compaction_reason": synthesis_reason,
                "evidence_references": len(evidence),
                "retrieval_rounds": retrieval_rounds,
                "executed_operations": executor.operation_count,
                "remaining_operations": max(0, self.limits.turn_operations - executor.operation_count),
                **assessment.audit(),
            })
            if not assessment.fits:
                if evidence:
                    self.audit("partial_completion", {
                        "reason": "compact_synthesis_context_did_not_fit",
                        "successful_evidence_count": len(evidence),
                        "model_request_skipped": True,
                    })
                    return self._deterministic_partial(batch_records, evidence)
                raise AssistantError("context_limit", "The question and evidence exceed the configured model context budget.", 422)
            self.audit("model_started", {"number": number, "configuration": configuration.public()})
            trace = current()
            contract = {"messages": request_messages, "tools": request_tools, "tool_choice": tool_choice,
                        "model": configuration.model, **configuration.public()}
            if trace:
                trace.begin_model(number, contract)
            model_started = time.perf_counter()
            try:
                completion = self.provider.complete(messages=request_messages, tools=request_tools,
                                                    tool_choice=tool_choice, limits=self.limits,
                                                    timeout=min(remaining, self.limits.provider_timeout),
                                                    request_id=request_id, configuration=configuration)
            except BaseException as exc:
                if trace:
                    trace.finish_model(error=exc)
                self.audit("model_failed", {"number": number,
                           "phase": "first_deepseek_request" if number == 1 else "deepseek_request",
                           "duration_ms": round((time.perf_counter() - model_started) * 1000, 3),
                           "error_code": getattr(exc, "code", "provider_failure"),
                           "exception_category": type(exc).__name__})
                raise
            else:
                if trace:
                    trace.finish_model(completion)
            model_duration = round((time.perf_counter() - model_started) * 1000, 3)
            final_synthesis = not completion.tool_calls
            self.audit("model_finished", {"number": number, "usage": completion.usage,
                       "tool_calls": len(completion.tool_calls),
                       "phase": "first_deepseek_request" if number == 1 else (
                           "final_deepseek_synthesis" if final_synthesis else "deepseek_retrieval_selection"),
                       "final_synthesis": final_synthesis, "duration_ms": model_duration})
            if time.monotonic() >= deadline:
                raise AssistantError("turn_timeout", "The Business Analyst turn timed out.", 504)
            if completion.tool_calls:
                if force_synthesis or tool_choice == "none":
                    raise AssistantError("provider_invalid_response", "The provider requested retrieval during final synthesis.", 502)
                if retrieval_rounds >= self.limits.retrieval_rounds or len(completion.tool_calls) > 4:
                    raise AssistantError("retrieval_limit", "The retrieval limit was reached. Narrow the question.", 422)
                # A complete retry after an actual failed/partial batch should
                # proceed to synthesis. A model-initiated extra retrieval after
                # a successful synthesis request still restores the full map,
                # preserving genuine discovery based on new evidence.
                recovery_round = selection_required and retrieval_rounds > 0
                retrieval_rounds += 1
                selection_required = (retrieval_rounds > 1 and not recovery_round) or bool(repair_count)
                messages.append(completion.message(include_reasoning=configuration.thinking))
                for call in completion.tool_calls:
                    if call.id in seen_call_ids:
                        raise AssistantError("provider_invalid_response", "The provider reused a tool call identifier.", 502)
                    seen_call_ids.add(call.id)
                    tool_started = time.perf_counter()
                    if trace:
                        trace.turn.tool_calls += 1
                        trace.event("tool_call", {"arguments": call.arguments}, status="started",
                                    model_ordinal=number, tool_call_id=call.id, tool_name=call.name)
                    payload = {}
                    try:
                        if call.name != BATCH_DEFINITION["name"]:
                            raise OperationError("TOOL_NOT_REGISTERED")
                        if len(call.arguments.encode("utf-8")) > self.limits.argument_bytes:
                            raise OperationError("LIMIT_EXCEEDED")
                        payload = json.loads(call.arguments)
                        # Reject nonfinite values even for injected test providers.
                        json_bytes(payload)
                        result = executor.execute(
                            payload, user=user, binding=principal.binding, deadline=deadline,
                            operation_reserve=(self.limits.synthesis_operation_reserve if evidence else 0),
                        )
                    except OperationError as exc:
                        result = {"error": exc.as_dict(), "results": []}
                    except (ValueError, TypeError, UnicodeError, RecursionError):
                        result = {"error": OperationError("INVALID_PARAMETERS").as_dict(), "results": []}
                    parameters_by_invocation = {
                        item.get("invocation_id"): item.get("parameters", {})
                        for item in payload.get("tools", []) if isinstance(item, dict)
                    } if isinstance(payload, dict) else {}
                    for item in result["results"]:
                        if item["ok"]:
                            evidence[item["evidence_id"]] = self._source(item)
                    compact_result = compact_batch_result(
                        result, parameters_by_invocation,
                        detail_rows=self.limits.evidence_detail_rows,
                    )
                    batch_records.append({"result": result, "parameters": parameters_by_invocation})
                    compact_metrics = evidence_metrics(result, compact_result)
                    self.audit("evidence_compacted", {
                        "call_id": call.id,
                        "minimal": False,
                        **compact_metrics,
                    })
                    failed_or_partial = (result.get("error") or result.get("partial")
                                         or any(not item["ok"] for item in result["results"]))
                    if failed_or_partial:
                        selection_required = True
                    # A record list may be resolving a name/ID before a different
                    # detail or summary tool is selected. Keep all contracts for
                    # that continuation, even when the listing itself succeeded.
                    if any(item["ok"] and item["kind"] == "tool"
                           and (self._has_more(item["data"]["output"])
                                or (item["data"]["tool_id"].startswith("list_")
                                    and isinstance(item["data"]["output"], dict)
                                    and "pagination" in item["data"]["output"]))
                           for item in result["results"]):
                        selection_required = True
                    complete_reporting_evidence = any(
                        item["ok"] and item["kind"] == "tool"
                        and isinstance(item["data"]["output"], dict)
                        and "report_type" in item["data"]["output"]
                        for item in result["results"])
                    if complete_reporting_evidence and not failed_or_partial and not selection_required:
                        force_synthesis, synthesis_reason = True, "complete_reporting_evidence"
                    if executor.operation_count >= self.limits.turn_operations:
                        force_synthesis, synthesis_reason = True, "turn_operation_budget_exhausted"
                    additional_retrieval = (
                        not force_synthesis
                        and retrieval_rounds < self.limits.retrieval_rounds
                        and self.limits.turn_operations - executor.operation_count
                        > self.limits.synthesis_operation_reserve
                    )
                    self.audit("retrieval_finished", {"call_id": call.id, "results": len(result["results"]),
                               "error_code": (result.get("error", {}).get("code")
                                              or result.get("limit", {}).get("code")),
                               "additional_retrieval_permitted": additional_retrieval,
                               "executed_operations": executor.operation_count,
                               "remaining_operations": max(0, self.limits.turn_operations - executor.operation_count),
                               "deduplicated_operations": len(result.get("deduplicated_operations", [])),
                               **compact_metrics})
                    if trace:
                        if not result.get("error"):
                            trace.turn.completed_tool_calls += 1
                        trace.event("tool_result", {"result": result}, status="failed" if result.get("error") else "completed",
                                    duration_ms=round((time.perf_counter() - tool_started) * 1000, 3),
                                    model_ordinal=number, tool_call_id=call.id, tool_name=call.name)
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "content": json_bytes(compact_result).decode("utf-8")})
                continue
            try:
                answer = self._final(completion.text, evidence)
            except (ValueError, TypeError, KeyError, RecursionError):
                self.audit("answer_rejected", {"code": "INVALID_EVIDENCE_OR_FORMAT"})
                repair_count += 1
                selection_required = True
                if repair_count > 1:
                    raise AssistantError("unsupported_answer", "The model could not produce a supported answer.", 422) from None
                # Do not replay unsupported prose as accepted assistant context.
                permitted = json_bytes(sorted(evidence)).decode("utf-8")
                repair_message = {"role": "user", "content": (
                    "Your final JSON or citations were invalid. Return exactly kind, content and citations. "
                    "The only permitted citation IDs are: " + permitted + ". "
                    "Never cite failed or permission-denied operations; describe their limitations in prose. "
                    "Tool IDs and invocation IDs are not citation IDs. Retrieve more evidence if needed. "
                    "Without successful evidence, use limitation or clarification with an empty citations array.")}
                messages.append(repair_message)
                conversation_messages.append(repair_message)
                continue
            return answer
        raise AssistantError("model_limit", "The model request limit was reached. Narrow the question.", 422)

    def _request_context(self, *, messages, system_message, conversation_messages, capability_map,
                         evidence, batch_records, selection_required, force_synthesis, minimal):
        if force_synthesis:
            selected_ids = {source["tool_id"] for source in evidence.values() if source["kind"] == "tool"}
            selected = []
            for domain in capability_map["domains"]:
                for tool in domain["tools"]:
                    if tool["id"] in selected_ids:
                        selected.append({key: tool[key] for key in ("id", "description", "returns", "knowledge_ids")
                                         if key in tool})
            compact_batches = [compact_batch_result(
                record["result"], record["parameters"],
                detail_rows=(self.limits.minimal_evidence_detail_rows if minimal
                             else self.limits.evidence_detail_rows), minimal=minimal,
            ) for record in batch_records]
            request = [system_message]
            if selected:
                request.append({
                    "role": "user",
                    "content": "Selected Business Tool Metadata (interpretation only; no further retrieval):\n"
                               + json_bytes(selected).decode("utf-8"),
                })
            request.extend(conversation_messages)
            request.append({
                "role": "user",
                "content": (
                    "Final synthesis only. Do not call tools. The following JSON contains verified, authorized "
                    "evidence from this turn. Preserve exact numeric strings, date bases, coverage warnings and "
                    "evidence IDs. Use successful results only. Explicitly list failed, omitted and deduplicated "
                    "work; never treat it as zero. Return the required final JSON answer.\nVerified evidence:\n"
                    + json_bytes(compact_batches).decode("utf-8")
                ),
            })
            return request, [], "none", False, "minimal_final_synthesis" if minimal else "compact_final_synthesis"
        if selection_required:
            return messages, [BATCH_DEFINITION], "auto", True, "full_selection"
        selected_ids = {source["tool_id"] for source in evidence.values() if source["kind"] == "tool"}
        selected_tools = [tool for domain in capability_map["domains"] for tool in domain["tools"]
                          if tool["id"] in selected_ids]
        request = [messages[0]]
        if selected_tools:
            request.append({"role": "user", "content": "Selected Business Tool Metadata (selection metadata):\n"
                            + json_bytes(selected_tools).decode("utf-8")})
        request.extend(messages[2:])
        return request, [BATCH_DEFINITION], "auto", False, "selected_tool_continuation"

    @staticmethod
    def _has_more(value):
        if isinstance(value, dict):
            pagination = value.get("pagination")
            if isinstance(pagination, dict) and pagination.get("has_more") is True:
                return True
            return any(Engine._has_more(child) for child in value.values())
        if isinstance(value, list):
            return any(Engine._has_more(child) for child in value)
        return False

    def _deterministic_partial(self, batch_records, evidence):
        lines = [
            "Partial verified report. The values below come directly from validated business-tool results; "
            "omitted or failed work is not treated as zero. No narrative conclusions were generated.",
        ]
        cited = []
        missing = []
        for record in batch_records:
            result = record["result"]
            for item in result.get("results", []):
                if not item.get("ok"):
                    missing.append(f"{item.get('id', 'operation')} ({item.get('error', {}).get('code', 'failed')})")
                    continue
                if item.get("kind") != "tool":
                    continue
                projection = essential_tool_projection(item["data"]["output"])
                if not projection:
                    projection = item["data"]["output"]
                candidate = (f"\n- Evidence {item['evidence_id']} — {item['id']}: "
                             + json_bytes(projection).decode("utf-8"))
                if len("\n".join(lines)) + len(candidate) > self.limits.output_characters - 1000:
                    missing.append(f"{item['id']} (not shown in compact fallback)")
                    continue
                lines.append(candidate)
                cited.append(item["evidence_id"])
            for omitted in result.get("omitted_operations", []):
                missing.append(f"{omitted.get('id', 'operation')} (operation limit)")
        if missing:
            lines.append("\nNot completed or not shown: " + ", ".join(missing[:24]) + ".")
        sources = [evidence[identity] for identity in cited if identity in evidence]
        kind = "answer" if sources else "limitation"
        return Answer(kind, "\n".join(lines)[:self.limits.output_characters], sources)

    def _source(self, result):
        data = result["data"]
        if result["kind"] == "document":
            return {"evidence_id": result["evidence_id"], "kind": "document", "document_id": data["document_id"],
                    "title": data["title"], "provenance": data["provenance"]}
        return {"evidence_id": result["evidence_id"], "kind": "tool", "tool_id": data["tool_id"],
                "invocation_id": data["invocation_id"], "knowledge_ids": data["knowledge_ids"],
                "executed_at": data["executed_at"]}

    def _final(self, text, evidence):
        final = json.loads(text)
        if (not isinstance(final, dict) or set(final) != {"kind", "content", "citations"}
                or not isinstance(final["kind"], str) or final["kind"] not in {"answer", "clarification", "limitation"}
                or not isinstance(final["content"], str) or not final["content"].strip()
                or len(final["content"]) > self.limits.output_characters
                or not isinstance(final["citations"], list) or len(final["citations"]) > self.limits.turn_operations
                or any(not isinstance(citation, str) or citation not in evidence for citation in final["citations"])
                or len(set(final["citations"])) != len(final["citations"])
                or (final["kind"] == "answer" and not final["citations"])):
            raise ValueError
        return Answer(final["kind"], final["content"], [evidence[identity] for identity in final["citations"]])
