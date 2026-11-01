import json
import time
from dataclasses import dataclass
from django.utils import timezone
from ai_assistant.auditing import current

from ai_assistant.errors import AssistantError
from ai_assistant.model_configuration import ModelConfiguration

from .context import principal_for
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
        messages = [
            {"role": "system", "content": system_prompt + "\nTrusted server date context: " + json_bytes(date_context).decode("utf-8")},
            {"role": "user", "content": "Business Capability Map (selection metadata):\n" + json_bytes(presented_map).decode("utf-8")},
            *history,
            {"role": "user", "content": question},
        ]
        evidence, retrieval_rounds, repair_count = {}, 0, 0
        selection_required = True
        seen_call_ids = set()
        for number in range(1, self.limits.model_requests + 1):
            if principal_for(user).binding != principal.binding:
                raise AssistantError("context_changed", "Your authorized context changed. Start a new conversation.", 409)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssistantError("turn_timeout", "The Business Analyst turn timed out.", 504)
            # Keep the complete selection transcript locally. A successful first
            # batch normally needs synthesis next, not another copy of the map.
            # Slice by position, never by user-controlled message contents.
            if selection_required:
                request_messages = messages
            else:
                selected_ids = {source["tool_id"] for source in evidence.values() if source["kind"] == "tool"}
                selected_tools = [tool for domain in capability_map["domains"] for tool in domain["tools"]
                                  if tool["id"] in selected_ids]
                request_messages = [messages[0]]
                if selected_tools:
                    # Return/date/scope semantics may live in tool metadata.
                    # Preserve selected contracts verbatim, including parameters
                    # needed to paginate or repeat a selected tool safely.
                    request_messages.append({"role": "user", "content": "Selected Business Tool Metadata (selection metadata):\n"
                                             + json_bytes(selected_tools).decode("utf-8")})
                request_messages.extend(messages[2:])
            if len(json_bytes(request_messages)) > self.limits.context_bytes:
                raise AssistantError("context_limit", "The question and evidence exceed the context limit. Request fewer documents.", 422)
            self.audit("model_started", {"number": number, "configuration": configuration.public()})
            trace = current()
            contract = {"messages": request_messages, "tools": [BATCH_DEFINITION], "tool_choice": "auto",
                        "model": configuration.model, **configuration.public()}
            if trace:
                trace.begin_model(number, contract)
            try:
                completion = self.provider.complete(messages=request_messages, tools=[BATCH_DEFINITION],
                                                    tool_choice="auto", limits=self.limits,
                                                    timeout=min(remaining, self.limits.provider_timeout),
                                                    request_id=request_id, configuration=configuration)
            except BaseException as exc:
                if trace:
                    trace.finish_model(error=exc)
                raise
            else:
                if trace:
                    trace.finish_model(completion)
            self.audit("model_finished", {"number": number, "usage": completion.usage, "tool_calls": len(completion.tool_calls)})
            if time.monotonic() >= deadline:
                raise AssistantError("turn_timeout", "The Business Analyst turn timed out.", 504)
            if completion.tool_calls:
                if retrieval_rounds >= self.limits.retrieval_rounds or len(completion.tool_calls) > 4:
                    raise AssistantError("retrieval_limit", "The retrieval limit was reached. Narrow the question.", 422)
                retrieval_rounds += 1
                selection_required = retrieval_rounds > 1 or bool(repair_count)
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
                    try:
                        if call.name != BATCH_DEFINITION["name"]:
                            raise OperationError("TOOL_NOT_REGISTERED")
                        if len(call.arguments.encode("utf-8")) > self.limits.argument_bytes:
                            raise OperationError("LIMIT_EXCEEDED")
                        payload = json.loads(call.arguments)
                        # Reject nonfinite values even for injected test providers.
                        json_bytes(payload)
                        result = executor.execute(payload, user=user, binding=principal.binding, deadline=deadline)
                    except OperationError as exc:
                        result = {"error": exc.as_dict(), "results": []}
                    except (ValueError, TypeError, UnicodeError, RecursionError):
                        result = {"error": OperationError("INVALID_PARAMETERS").as_dict(), "results": []}
                    for item in result["results"]:
                        if item["ok"]:
                            evidence[item["evidence_id"]] = self._source(item)
                    if result.get("error") or any(not item["ok"] for item in result["results"]):
                        selection_required = True
                    # A record list may be resolving a name/ID before a different
                    # detail or summary tool is selected. Keep all contracts for
                    # that continuation, even when the listing itself succeeded.
                    if any(item["ok"] and item["kind"] == "tool" and isinstance(item["data"]["output"], dict)
                           and "pagination" in item["data"]["output"]
                           for item in result["results"]):
                        selection_required = True
                    self.audit("retrieval_finished", {"call_id": call.id, "results": len(result["results"]),
                               "error_code": result.get("error", {}).get("code")})
                    if trace:
                        if not result.get("error"):
                            trace.turn.completed_tool_calls += 1
                        trace.event("tool_result", {"result": result}, status="failed" if result.get("error") else "completed",
                                    duration_ms=round((time.perf_counter() - tool_started) * 1000, 3),
                                    model_ordinal=number, tool_call_id=call.id, tool_name=call.name)
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": json_bytes(result).decode("utf-8")})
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
                messages.append({"role": "user", "content": (
                    "Your final JSON or citations were invalid. Return exactly kind, content and citations. "
                    "The only permitted citation IDs are: " + permitted + ". "
                    "Never cite failed or permission-denied operations; describe their limitations in prose. "
                    "Tool IDs and invocation IDs are not citation IDs. Retrieve more evidence if needed. "
                    "Without successful evidence, use limitation or clarification with an empty citations array.")})
                continue
            return answer
        raise AssistantError("model_limit", "The model request limit was reached. Narrow the question.", 422)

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
