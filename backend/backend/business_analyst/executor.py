"""One bounded retrieval phase; each operation succeeds or fails independently."""
import re
import time
from contextlib import ExitStack

from django.db import DatabaseError, connections, transaction
from django.utils import timezone
from ai_assistant.errors import AssistantError

from .context import ToolContext, principal_for
from .errors import OperationError
from .registry import json_bytes

INVOCATION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
MAX_BATCH_LIST_ITEMS = 16

# Deterministic admission priority only; handlers remain authoritative. Broad
# reports and coverage diagnostics outrank narrower source summaries when a model
# proposes more operations than the existing budget can execute.
TOOL_PRIORITY = {
    "get_financial_performance_report": 120,
    "get_profit_trend_report": 118,
    "compare_reporting_periods": 116,
    "get_financial_obligations_report": 114,
    "get_financial_cash_activity_report": 112,
    "get_reporting_data_quality": 110,
    "get_menu_profitability_estimates": 108,
    "get_inventory_cost_analysis_report": 106,
    "get_purchase_cost_intelligence_report": 104,
    "get_order_peak_hours_report": 102,
    "get_staff_performance_report": 100,
    "get_staff_compensation_report": 100,
    "get_business_reconciliation_report": 96,
}
DOCUMENT_PRIORITY = {
    "admin_reports_shared_period_rules": 120,
    "admin_reports_finance_profit_cost": 116,
    "admin_reports_finance_purchase_contractor_payroll": 114,
    "admin_reports_finance_profit_flow_cash": 112,
    "admin_reports_finance_detail_coverage": 110,
}

BATCH_DEFINITION = {
    "name": "retrieve_business_context",
    "description": "Fetch known Admin documents and invoke registered read-only business tools together in one batch. No search is needed.",
    "parameters": {"type": "object", "additionalProperties": False,
                   "required": ["document_ids", "tools"],
                   "properties": {
                       "document_ids": {"type": "array", "maxItems": MAX_BATCH_LIST_ITEMS, "items": {"type": "string", "maxLength": 96}},
                       "tools": {"type": "array", "maxItems": MAX_BATCH_LIST_ITEMS, "items": {
                           "type": "object", "additionalProperties": False,
                           "required": ["invocation_id", "tool_id", "parameters"],
                           "properties": {"invocation_id": {"type": "string", "maxLength": 64},
                                          "tool_id": {"type": "string", "maxLength": 96},
                                          "parameters": {"type": "object"}}}}}},
}


def _read_only(execute, sql, params, many, context):
    # Defense in depth for registered code. No model SQL or ORM interface exists.
    # SELECT functions are still trusted code: this is not a Python sandbox.
    statement = sql.strip().rstrip(";")
    # Django wraps UNION querysets in parentheses on PostgreSQL. They remain
    # read-only SELECTs, so permit only grouping parentheses before the first
    # SELECT while retaining the mutation and locking checks below.
    if (not re.match(r"\A(?:\(\s*)*SELECT\b", statement, re.IGNORECASE) or ";" in statement
            or re.search(r"\b(INTO|FOR\s+(UPDATE|SHARE))\b", statement, re.IGNORECASE)):
        raise OperationError("READ_ONLY_VIOLATION")
    return execute(sql, params, many, context)


class BatchExecutor:
    def __init__(self, documents, registry, limits, *, audit=None):
        self.documents, self.registry, self.limits = documents, registry, limits
        self.audit = audit or (lambda event, metadata: None)
        self.operation_count = 0
        self.batch_count = 0
        self.total_bytes = 0
        self.invocation_ids = set()
        self.successful_operations = {}

    def execute(self, request, *, user, binding, deadline, operation_reserve=0):
        if (not isinstance(request, dict) or set(request) != {"document_ids", "tools"}
                or not isinstance(request["document_ids"], list) or not isinstance(request["tools"], list)):
            return {"error": OperationError("INVALID_PARAMETERS").as_dict(), "results": []}
        document_operations = [("document", value) for value in request["document_ids"]]
        tool_operations = [("tool", value) for value in request["tools"]]
        requested_operations = document_operations + tool_operations
        # The provider contract bounds each list independently. Preserve that
        # validation even when the configured combined batch limit is smaller.
        if (not requested_operations or len(document_operations) > MAX_BATCH_LIST_ITEMS
                or len(tool_operations) > MAX_BATCH_LIST_ITEMS):
            return {"error": OperationError("LIMIT_EXCEEDED").as_dict(), "results": []}
        try:
            if principal_for(user).binding != binding:
                raise AssistantError("context_changed", "Authorized context changed.")
        except AssistantError:
            return {"error": OperationError("PERMISSION_DENIED").as_dict(), "results": []}
        deduplicated_operations, candidates, seen = [], [], {}
        for index, (kind, value) in enumerate(requested_operations):
            key = self._operation_key(kind, value)
            if key is not None and key in self.successful_operations:
                deduplicated_operations.append({
                    **self._omission(kind, value),
                    "reason": "already_succeeded_in_this_authorized_turn",
                    "reused_evidence_id": self.successful_operations[key],
                })
                continue
            if key is not None and key in seen:
                deduplicated_operations.append({
                    **self._omission(kind, value),
                    "reason": "exact_duplicate_in_batch",
                })
                continue
            if key is not None:
                seen[key] = index
            candidates.append((kind, value, key, index))

        if type(operation_reserve) is not int or operation_reserve < 0:
            operation_reserve = 0
        remaining_turn_operations = max(
            0, self.limits.turn_operations - self.operation_count - operation_reserve
        )
        capacity = min(self.limits.batch_operations, remaining_turn_operations)
        operations, omitted = self._prioritize(candidates, capacity)
        omitted_operations = [self._omission(kind, value) for kind, value, _, _ in omitted]
        if omitted_operations:
            limit_scope = "turn" if remaining_turn_operations < self.limits.batch_operations else "batch"
            self.audit("batch_truncated", {
                "code": "LIMIT_EXCEEDED",
                "requested_operations": len(requested_operations),
                "executed_operations": len(operations),
                "operation_limit": capacity,
                "limit_scope": limit_scope,
                "reserved_operations": operation_reserve,
                "omitted_operations": omitted_operations,
                "deduplicated_operations": len(deduplicated_operations),
            })
        if not operations:
            response = {"results": [], "deduplicated_operations": deduplicated_operations}
            if omitted_operations:
                response.update(self._partial_limit(len(requested_operations), 0, capacity,
                                                    omitted_operations, limit_scope))
            return response
        self.batch_count += 1
        batch_id = f"b{self.batch_count}"
        batch_started = time.monotonic()
        self.audit("batch_started", {"batch_id": batch_id, "operations": len(operations),
                   "requested_operations": len(requested_operations),
                   "omitted_operations": len(omitted_operations),
                   "deduplicated_operations": len(deduplicated_operations),
                   "reserved_operations": operation_reserve})
        results = []
        # Reserve room for error envelopes so large results cannot suppress peers.
        used = len(operations) * 800
        for index, (kind, value, key, _) in enumerate(operations):
            started = time.monotonic()
            evidence_id = f"{batch_id}:{index}"
            identity = value if kind == "document" else value.get("tool_id") if isinstance(value, dict) else None
            identity = identity if isinstance(identity, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", identity) else "invalid"
            result = {"evidence_id": evidence_id, "kind": kind, "id": identity, "ok": False}
            exception_category = None
            self.operation_count += 1
            try:
                if time.monotonic() >= deadline:
                    raise OperationError("TIMEOUT")
                try:
                    principal = principal_for(user)
                except AssistantError:
                    raise OperationError("PERMISSION_DENIED") from None
                if principal.binding != binding:
                    raise OperationError("PERMISSION_DENIED")
                operation_deadline = min(deadline, started + self.limits.operation_seconds)
                if kind == "document":
                    data = self.documents.fetch(value, principal, max_bytes=self.limits.document_bytes)
                else:
                    data = self._tool(value, principal, operation_deadline)
                if time.monotonic() >= operation_deadline:
                    raise OperationError("TIMEOUT")
                size = len(json_bytes(data))
                if (size > self.limits.operation_bytes or used + size > self.limits.batch_bytes
                        or self.total_bytes + size > self.limits.evidence_bytes):
                    raise OperationError("OUTPUT_TOO_LARGE")
                result.update(ok=True, data=data)
                if key is not None:
                    self.successful_operations[key] = evidence_id
                used += size
                self.total_bytes += size
            except OperationError as exc:
                result["error"] = exc.as_dict()
            except Exception as exc:
                # Unexpected handler/filesystem/database details are private.
                exception_category = type(exc).__name__
                result["error"] = OperationError("EXECUTION_FAILED").as_dict()
            results.append(result)
            self.audit("operation_finished", {"evidence_id": evidence_id, "kind": kind, "id": identity,
                       "ok": result["ok"], "code": result.get("error", {}).get("code"),
                       "duration_ms": round((time.monotonic() - started) * 1000),
                       "bytes": len(json_bytes(result)),
                       **({"exception_category": exception_category} if exception_category else {}),
                       **({"provenance": result["data"]["provenance"]} if result["ok"] and kind == "document" else {})})
        self.audit("batch_finished", {"batch_id": batch_id, "succeeded": sum(item["ok"] for item in results),
                   "operations": len(results), "requested_operations": len(requested_operations),
                   "omitted_operations": len(omitted_operations),
                   "deduplicated_operations": len(deduplicated_operations),
                   "reserved_operations": operation_reserve,
                   "result_bytes": len(json_bytes(results)),
                   "duration_ms": round((time.monotonic() - batch_started) * 1000, 3)})
        response = {"batch_id": batch_id, "results": results,
                    "deduplicated_operations": deduplicated_operations}
        if omitted_operations:
            response.update(self._partial_limit(len(requested_operations), len(operations), capacity,
                                                omitted_operations, limit_scope))
        return response

    @staticmethod
    def _operation_key(kind, value):
        try:
            if kind == "document" and isinstance(value, str):
                return (kind, value)
            if (kind == "tool" and isinstance(value, dict)
                    and isinstance(value.get("tool_id"), str) and isinstance(value.get("parameters"), dict)):
                return (kind, value["tool_id"], json_bytes(value["parameters"]))
        except (TypeError, ValueError, RecursionError):
            pass
        return None

    @staticmethod
    def _priority(operation):
        kind, value, _, index = operation
        if kind == "tool":
            identity = value.get("tool_id") if isinstance(value, dict) else None
            return TOOL_PRIORITY.get(identity, 70), -index
        return DOCUMENT_PRIORITY.get(value, 70), -index

    @classmethod
    def _prioritize(cls, operations, capacity):
        if len(operations) <= capacity:
            return operations, []
        tools = sorted((item for item in operations if item[0] == "tool"), key=cls._priority, reverse=True)
        documents = sorted((item for item in operations if item[0] == "document"), key=cls._priority, reverse=True)
        document_reserve = min(len(documents), 2 if capacity >= 8 else 1 if capacity >= 4 else 0)
        tool_slots = min(len(tools), max(0, capacity - document_reserve))
        document_slots = min(len(documents), capacity - tool_slots)
        if tool_slots + document_slots < capacity:
            tool_slots = min(len(tools), capacity - document_slots)
        selected = tools[:tool_slots] + documents[:document_slots]
        selected_ids = {id(item) for item in selected}
        omitted = sorted((item for item in operations if id(item) not in selected_ids), key=lambda item: item[3])
        return selected, omitted

    @staticmethod
    def _partial_limit(requested, executed, limit, omitted, scope):
        return {
            "partial": True,
            "limit": {
                "code": "LIMIT_EXCEEDED",
                "message": "Priority evidence ran within the existing operation budget; the listed operations were omitted.",
                "requested_operations": requested,
                "executed_operations": executed,
                "operation_limit": limit,
                "limit_scope": scope,
            },
            "omitted_operations": omitted,
        }

    @staticmethod
    def _operation_identity(kind, value):
        identity = value if kind == "document" else value.get("tool_id") if isinstance(value, dict) else None
        return identity if isinstance(identity, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", identity) else "invalid"

    @classmethod
    def _omission(cls, kind, value):
        omission = {"kind": kind, "id": cls._operation_identity(kind, value)}
        if kind == "tool" and isinstance(value, dict):
            invocation_id = value.get("invocation_id")
            if isinstance(invocation_id, str) and INVOCATION_ID.fullmatch(invocation_id):
                omission["invocation_id"] = invocation_id
        return omission

    def _tool(self, invocation, principal, deadline):
        if (not isinstance(invocation, dict) or set(invocation) != {"invocation_id", "tool_id", "parameters"}
                or not isinstance(invocation["invocation_id"], str)
                or not INVOCATION_ID.fullmatch(invocation["invocation_id"])
                or invocation["invocation_id"] in self.invocation_ids):
            raise OperationError("INVALID_PARAMETERS")
        self.invocation_ids.add(invocation["invocation_id"])
        tool = self.registry.get(invocation["tool_id"])
        parameters = self.registry.validate_parameters(tool, invocation["parameters"])
        context = ToolContext(principal, min(deadline, time.monotonic() + tool.timeout_seconds))
        context.check_deadline()

        def guarded_read(execute, sql, params, many, db_context):
            context.check_deadline()
            result = _read_only(execute, sql, params, many, db_context)
            context.check_deadline()
            return result

        # Authorizers and handlers are both restricted to read-only SQL.
        try:
            with ExitStack() as stack:
                # A handler's database failure must not poison subsequent operations
                # when the caller already has an outer transaction (e.g. ATOMIC_REQUESTS).
                for connection in connections.all():
                    stack.enter_context(transaction.atomic(using=connection.alias))
                # Deadline checks around ORM calls cannot interrupt a query already
                # running inside PostgreSQL.  A transaction-local statement timeout
                # makes the existing operation deadline enforceable without changing
                # the configured budget or affecting other requests/connections.
                for connection in connections.all():
                    if connection.vendor == "postgresql":
                        context.check_deadline()
                        remaining_ms = max(1, int((context.deadline - time.monotonic()) * 1000))
                        with connection.cursor() as cursor:
                            cursor.execute("SELECT set_config('statement_timeout', %s, true)", [f"{remaining_ms}ms"])
                for connection in connections.all():
                    stack.enter_context(connection.execute_wrapper(guarded_read))
                if tool.authorize(context, parameters) is not True:
                    raise OperationError("PERMISSION_DENIED")
                context.check_deadline()
                output = tool.handler(context, parameters)
                context.check_deadline()
                self.registry.validate_output(tool, output)
        except DatabaseError as exc:
            cause = getattr(exc, "__cause__", None)
            sqlstate = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
            if sqlstate == "57014" or time.monotonic() >= context.deadline:
                selector_diagnostic = context.diagnostics.get("selector_finished")
                if selector_diagnostic:
                    selector_diagnostic.update(
                        ok=False, error_code="TIMEOUT", exception_category=type(exc).__name__
                    )
                raise OperationError("TIMEOUT") from None
            raise
        finally:
            selector_diagnostic = context.diagnostics.get("selector_finished")
            if selector_diagnostic:
                # Persist after the read-only execute wrapper and operation
                # savepoint have exited; audit writes must not be mistaken for
                # mutations attempted by the business selector.
                self.audit("selector_finished", selector_diagnostic)
        return {"tool_id": tool.id, "invocation_id": invocation["invocation_id"],
                "knowledge_ids": list(tool.knowledge_ids), "executed_at": timezone.now().isoformat(), "output": output}
