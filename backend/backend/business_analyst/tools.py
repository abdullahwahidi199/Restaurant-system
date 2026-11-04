"""Business tool contracts, operation permissions, handlers and registration.

Database queries live in their owning Django applications.
"""
import time
from functools import partial, wraps
from types import SimpleNamespace
from django.contrib.auth import get_user_model
from ai_assistant.errors import AssistantError
from contractors.selectors import ContractorQueries, ContractorQueryError, money
from expenses.selectors import ExpenseQueries, ExpenseQueryError
from inventory.selectors import (
    InventoryQueries, InventoryQueryError, authorize_inventory, inventory_operation_views,
    json_values,
)
from menu.selectors import MenuQueries, MenuQueryError, menu_operation_views, menu_json_values
from reports.selectors import MenuSalesQueries
from orders.selectors import OrdersQueries, OrdersQueryError, orders_operation_views
from users.selectors import HRPayrollQueries, HRQueryError, hr_operation_views
from .context import principal_for
from .errors import OperationError
from .registry import ToolDefinition


def operation_views(tool_id):
    """Use the actual API policies for every source read by this operation."""
    from contractors import views as c
    from expenses import views as e
    from audit.views import AuditLogListView
    return {
        "list_contractors": (c.ContractorListCreateView, c.contractor_invoice_list_create.cls, c.contractor_payment_list_create.cls),
        "get_contractor_details": (c.ContractorRetrieveUpdateView, c.contractor_invoice_list_create.cls, c.contractor_payment_list_create.cls, c.ServiceContractListCreateView),
        "list_service_contracts": (c.ServiceContractListCreateView, c.contractor_invoice_list_create.cls),
        "get_service_contract_details": (c.ServiceContractRetrieveUpdateView, c.contractor_invoice_list_create.cls, c.contractor_payment_list_create.cls),
        "list_service_invoices": (c.contractor_invoice_list_create.cls,),
        "get_service_invoice_details": (c.contractor_invoice_detail.cls, c.contractor_payment_list_create.cls, c.contractor_invoice_attachment_list_create.cls, AuditLogListView),
        "list_service_invoice_lines": (c.contractor_invoice_list_create.cls,),
        "list_contractor_payments": (c.contractor_payment_list_create.cls,),
        "get_contractor_ledger": (c.contractor_ledger_view.cls, c.contractor_invoice_list_create.cls, c.contractor_payment_list_create.cls),
        "get_contractor_summary": (c.contractor_summary.cls, c.ServiceContractListCreateView, c.contractor_invoice_list_create.cls, c.contractor_payment_list_create.cls),
        "get_service_contracts_summary": (c.ServiceContractListCreateView, c.contractor_invoice_list_create.cls, c.contractor_payment_list_create.cls),
        "get_service_invoices_summary": (c.contractor_invoice_list_create.cls, c.contractor_payment_list_create.cls),
        "get_contractor_payments_summary": (c.contractor_payment_list_create.cls, c.contractor_invoice_list_create.cls),
        "list_expenses": (e.expensesApi.cls,),
        "get_expense_details": (e.ExpenseDetailsView,),
        "list_expense_history": (e.ExpenseHistoryApiView,),
        "get_expense_summary": (e.expensesApi.cls,),
        "get_expense_history_summary": (e.ExpenseHistoryApiView,),
    }.get(tool_id, ()) or inventory_operation_views(tool_id) or menu_operation_views(tool_id) or orders_operation_views(tool_id) or hr_operation_views(tool_id)


def authorize_tool(tool_id, context, parameters):
    context.check_deadline()
    principal = context.principal
    # Cross-domain reports fail closed: every source retains its own existing
    # API permission policy.  The dependency list is server-owned and cannot be
    # widened or replaced by model arguments.
    from .reporting_tools import reporting_source_tools
    reporting_sources = reporting_source_tools(tool_id, parameters)
    if reporting_sources is not None:
        return bool(reporting_sources) and all(
            authorize_tool(source, context, {}) for source in reporting_sources
        )
    if inventory_operation_views(tool_id):
        try:
            authorize_inventory(principal, tool_id)
            return True
        except InventoryQueryError:
            return False
    if not principal.restaurant_id or not principal.branch_id or not principal.staff_id:
        return False
    User = get_user_model()
    try:
        user = User.objects.select_related("staff_profile__restaurant__subscription", "staff_profile__active_branch").get(pk=principal.user_id)
        # Reject stale/forged role, tenant, branch and assignment bindings even
        # when a handler is called outside the batch executor.
        if principal_for(user).binding != principal.binding:
            return False
    except (User.DoesNotExist, AssistantError):
        return False
    request = SimpleNamespace(user=user, method="GET", query_params={})
    views = operation_views(tool_id)
    if not views:
        return False
    for view_class in views:
        view = view_class()
        view.request, view.args, view.kwargs = request, (), {}
        if not all(permission.has_permission(request, view) for permission in view.get_permissions()):
            return False
    return True


def business_tool(handler):
    @wraps(handler)
    def checked(context, parameters):
        if not authorize_tool(handler.__name__, context, parameters):
            raise OperationError("PERMISSION_DENIED")
        started = time.perf_counter()
        error_code = None
        exception_category = None
        try:
            return handler(context, parameters)
        except (ContractorQueryError, ExpenseQueryError, InventoryQueryError, MenuQueryError, OrdersQueryError, HRQueryError) as exc:
            error_code, exception_category = exc.code, type(exc).__name__
            raise OperationError(exc.code) from None
        except Exception as exc:
            error_code, exception_category = getattr(exc, "code", "EXECUTION_FAILED"), type(exc).__name__
            raise
        finally:
            duration = round((time.perf_counter() - started) * 1000, 3)
            context.diagnostics["selector_finished"] = {
                "tool_id": handler.__name__,
                "selector": getattr(handler, "selector_name", handler.__module__),
                "duration_ms": duration, "ok": error_code is None,
                **({"error_code": error_code, "exception_category": exception_category} if error_code else {}),
            }
    return checked


def can_read_business_document(principal, document_id):
    # Documentation visibility follows the corresponding operation policy;
    # reading a guide still does not authorize a tool or its individual records.
    from .context import ToolContext
    import time
    policy = {
        "admin_contractors_shared_financial_meaning": "get_contractor_summary",
        "admin_contractors_dashboard": "get_contractor_summary",
        "admin_contractors_profiles": "list_contractors",
        "admin_contractors_service_contracts": "list_service_contracts",
        "admin_contractors_service_invoices": "list_service_invoices",
        "admin_contractors_create_invoice": "list_service_invoices",
        "admin_contractors_payments": "list_contractor_payments",
        "admin_contractors_payables": "get_service_invoices_summary",
        "admin_finance_expenses": "list_expenses",
        "admin_finance_expense_detail_history": "list_expense_history",
        "admin_restaurant_menu": "list_menu_items",
        "admin_restaurant_kitchen_stations": "list_kitchen_stations",
        "admin_operations_daily_productions": "list_production_batches",
        "admin_operations_production_movements": "list_production_batches",
        "admin_administration_feedbacks": "list_customer_reviews",
        "admin_reports_menu_scope_cards": "get_menu_sales_summary",
        "admin_reports_menu_tables_charts_export": "get_menu_sales_summary",
        "admin_operations_shared_interpretation": "list_orders",
        "admin_operations_orders": "list_orders",
        "admin_operations_tables": "list_tables",
        "admin_operations_reservations": "list_reservations",
        "admin_operations_discount_requests": "list_discount_requests",
        "admin_operations_discount_cards": "list_discount_cards",
        "admin_reports_orders_cards": "get_order_sales_summary",
        "admin_reports_orders_charts_tables": "get_orders_summary",
        "admin_hr_staff": "list_staff",
        "admin_hr_attendance": "list_attendance_records",
        "admin_hr_shifts": "list_shifts",
        "admin_payroll_shared_scope_dates": "list_payroll_records",
        "admin_payroll_dashboard": "get_payroll_dashboard_summary",
        "admin_payroll_wizard": "get_payroll_eligibility_summary",
        "admin_payroll_records": "list_payroll_records",
        "admin_payroll_salary_advances": "list_salary_advances",
        "admin_payroll_payments": "list_payroll_payments",
        "admin_reports_shared_period_rules": "get_financial_performance_report",
        "admin_reports_finance_profit_cost": "get_financial_performance_report",
        "admin_reports_finance_purchase_contractor_payroll": "get_financial_performance_report",
        "admin_reports_finance_profit_flow_cash": "get_financial_cash_activity_report",
        "admin_reports_finance_detail_coverage": "get_financial_cost_breakdown",
    }
    tool_id = policy.get(document_id)
    if document_id.startswith("admin_inventory_"):
        tool_id = {
            "admin_inventory_ingredients": "list_ingredients",
            "admin_inventory_low_stock_alerts": "list_low_stock_ingredients",
            "admin_inventory_stock_movements": "list_stock_movements",
            "admin_inventory_stock_adjustments": "list_stock_movements",
            "admin_inventory_stock_transfers": "list_stock_transfers",
        }.get(document_id, "get_inventory_summary")
    elif document_id.startswith("admin_procurement_"):
        tool_id = "get_procurement_summary"
    return bool(tool_id) and authorize_tool(tool_id, ToolContext(principal, time.monotonic() + 5), {})


def obj(properties, required=None):
    return {"type": "object", "additionalProperties": False,
            "properties": properties, "required": list(properties) if required is None else required}


TEXT = {"type": "string"}
INTEGER = {"type": "integer"}
BOOLEAN = {"type": "boolean"}
AMOUNT = {"type": "string", "pattern": r"^-?\d+\.\d{2}$"}
OPTIONAL_TEXT = {"type": ["string", "null"]}
OPTIONAL_ID = {"type": ["integer", "null"]}
PAGINATION = obj({"page": INTEGER, "page_size": INTEGER, "total": INTEGER, "has_more": BOOLEAN})


def array(item):
    return {"type": "array", "items": item}


COMMON_RECORD = {"id": INTEGER, "created_at": TEXT, "updated_at": TEXT}
CONTRACTOR_RECORD = obj({**COMMON_RECORD, "name": TEXT, "contact_person": TEXT, "phone": TEXT, "email": TEXT,
    "address": TEXT, "notes": TEXT, "is_active": BOOLEAN, "total_invoiced": AMOUNT, "total_paid": AMOUNT, "outstanding_balance": AMOUNT})
CONTRACT_RECORD = obj({**COMMON_RECORD, "contractor_id": INTEGER, "contractor_name": TEXT, "title": TEXT,
    "start_date": TEXT, "end_date": OPTIONAL_TEXT, "agreement_value": AMOUNT, "status": TEXT, "notes": TEXT,
    "created_by_id": OPTIONAL_ID, "created_by_name": OPTIONAL_TEXT, "current_linked_invoiced": AMOUNT})
INVOICE_RECORD = obj({**COMMON_RECORD, "contractor_id": INTEGER, "contractor_name": TEXT,
    "contract_id": OPTIONAL_ID, "contract_title": OPTIONAL_TEXT, "stored_invoice_number": TEXT, "reference": TEXT,
    "invoice_date": TEXT, "due_date": OPTIONAL_TEXT, "description": TEXT, "status": TEXT, "recognized": BOOLEAN,
    "total_amount": AMOUNT, "amount_paid": AMOUNT, "remaining_balance": AMOUNT,
    "created_by_id": OPTIONAL_ID, "created_by_name": OPTIONAL_TEXT})
PAYMENT_RECORD = obj({**COMMON_RECORD, "contractor_id": INTEGER, "contractor_name": TEXT, "invoice_id": INTEGER,
    "invoice_reference": TEXT, "date": TEXT, "amount": AMOUNT, "payment_method": TEXT, "reference_number": TEXT,
    "notes": TEXT, "created_by_id": OPTIONAL_ID, "created_by_name": OPTIONAL_TEXT})
LINE_RECORD = obj({"id": INTEGER, "invoice_id": INTEGER, "invoice_reference": TEXT, "invoice_date": TEXT,
    "contractor_id": INTEGER, "contractor_name": TEXT, "invoice_status": TEXT, "recognized": BOOLEAN,
    "service_type": TEXT, "description": TEXT, "quantity": AMOUNT, "unit_price": AMOUNT, "total_price": AMOUNT})
ATTACHMENT_RECORD = obj({"id": INTEGER, "original_filename": TEXT, "content_type": TEXT, "file_size": INTEGER,
    "file_type": TEXT, "uploaded_at": TEXT, "uploaded_by_id": OPTIONAL_ID, "uploaded_by_name": OPTIONAL_TEXT,
    "authenticated_download_path": TEXT})
# Audit JSON is historical context with arbitrary application-defined change fields.
AUDIT_RECORD = obj({"id": INTEGER, "action": TEXT, "created_at": TEXT, "description": TEXT,
                    "old_values": {"type": "object"}, "new_values": {"type": "object"}})
INVOICE_TOTALS = obj({"count": INTEGER, "face_value_including_drafts": AMOUNT, "draft_count": INTEGER,
    "draft_face_value": AMOUNT, "recognized_count": INTEGER, "recognized_charges": AMOUNT,
    "current_capped_paid": AMOUNT, "current_remaining": AMOUNT, "open_count": INTEGER, "all_date_linked_payments": AMOUNT})
INVOICE_STATUSES = array(obj({"status": TEXT, "count": INTEGER, "face_value": AMOUNT}))
CONTRACT_STATUSES = array(obj({"status": TEXT, "count": INTEGER, "agreement_value": AMOUNT}))
PAYMENT_METHODS = array(obj({"payment_method": TEXT, "count": INTEGER, "amount": AMOUNT}))
CURRENT_ACCOUNT = obj({"total_invoiced": AMOUNT, "total_paid": AMOUNT, "outstanding_balance": AMOUNT})


def paged(record):
    return obj({"results": array(record), "pagination": PAGINATION})


def envelope(fields):
    return obj({"scope": {"const": "trusted_active_branch"}, "currency": {"const": "AFN"}, "date_basis": TEXT, "period": obj({"from": OPTIONAL_TEXT, "to": OPTIONAL_TEXT}),
                "balance_basis": TEXT, **fields})


def metadata(p, date_basis, balance_basis="Current stored records, including all recorded payment dates; not a historical snapshot."):
    return {"scope": "trusted_active_branch", "currency": "AFN", "date_basis": date_basis, "period": {"from": p.get("date_from"), "to": p.get("date_to")},
            "balance_basis": balance_basis}


def page(qs, p, serialize, default_order, sort_map=None, page_key="page"):
    page_number, page_size = p.get(page_key, 1), p.get("page_size", 15)
    order = (sort_map or {}).get(p.get("sort"), default_order)
    count = qs.count()
    rows = qs.order_by(*order)[(page_number - 1) * page_size:page_number * page_size]
    return {"results": [serialize(row) for row in rows],
            "pagination": {"page": page_number, "page_size": page_size, "total": count, "has_more": page_number * page_size < count}}


def record_common(row):
    return {"id": row.pk, "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat()}


def actor(row):
    # Malformed legacy actor links must not reveal another tenant's staff name.
    person = row.created_by
    return {"created_by_id": person.pk if person and person.restaurant_id == row.restaurant_id else None,
            "created_by_name": person.name if person and person.restaurant_id == row.restaurant_id else None}


def contractor_record(row):
    return {**record_common(row), **{key: getattr(row, key) for key in
            ("name", "contact_person", "phone", "email", "address", "notes", "is_active")},
            "total_invoiced": money(row.invoiced), "total_paid": money(row.paid), "outstanding_balance": money(row.balance)}


def contract_record(row):
    return {**record_common(row), **actor(row), "contractor_id": row.contractor_id, "contractor_name": row.contractor.name,
            "title": row.title, "start_date": row.start_date.isoformat(), "end_date": row.end_date.isoformat() if row.end_date else None,
            "agreement_value": money(row.contract_value), "status": row.status, "notes": row.notes,
            "current_linked_invoiced": money(row.invoiced)}


def reference(invoice):
    return invoice.invoice_number or f"CINV-{invoice.pk}"


def invoice_record(row):
    return {**record_common(row), **actor(row), "contractor_id": row.contractor_id, "contractor_name": row.contractor.name,
            "contract_id": row.contract_id, "contract_title": row.contract.title if row.contract_id else None,
            "stored_invoice_number": row.invoice_number, "reference": reference(row), "invoice_date": row.invoice_date.isoformat(),
            "due_date": row.due_date.isoformat() if row.due_date else None, "description": row.description,
            "status": row.status, "recognized": row.status != "draft", "total_amount": money(row.total_amount),
            "amount_paid": money(row.amount_paid), "remaining_balance": money(row.remaining_balance)}


def payment_record(row):
    return {**record_common(row), **actor(row), "contractor_id": row.contractor_id, "contractor_name": row.contractor.name,
            "invoice_id": row.invoice_id, "invoice_reference": reference(row.invoice), "date": row.date.isoformat(),
            "amount": money(row.amount), "payment_method": row.payment_method, "reference_number": row.reference_number, "notes": row.notes}


def line_record(row):
    return {"id": row.pk, "invoice_id": row.invoice_id, "invoice_reference": reference(row.invoice),
            "invoice_date": row.invoice.invoice_date.isoformat(), "contractor_id": row.invoice.contractor_id,
            "contractor_name": row.invoice.contractor.name, "invoice_status": row.invoice.status, "recognized": row.invoice.status != "draft",
            "service_type": row.service_type, "description": row.description, "quantity": money(row.quantity),
            "unit_price": money(row.unit_price), "total_price": money(row.total_price)}


CONTRACTOR_SORTS = {"name": ("name", "pk"), "-name": ("-name", "-pk"), "created_at": ("created_at", "pk"),
                    "-created_at": ("-created_at", "-pk"), "balance": ("balance", "pk"), "-balance": ("-balance", "-pk")}
CONTRACT_SORTS = {key: (key, "pk") for key in ("start_date", "-start_date", "end_date", "-end_date", "title", "-title", "contract_value", "-contract_value")}
INVOICE_SORTS = {key: (key, "pk") for key in ("invoice_date", "-invoice_date", "due_date", "-due_date", "total_amount", "-total_amount", "invoice_number", "-invoice_number")}
PAYMENT_SORTS = {key: (key, "pk") for key in ("date", "-date", "amount", "-amount", "created_at", "-created_at")}
LINE_SORTS = {key: (key, "pk") for key in ("id", "-id", "service_type", "-service_type", "quantity", "-quantity", "total_price", "-total_price")}
LINE_SORTS.update({"invoice_date": ("invoice__invoice_date", "pk"), "-invoice_date": ("-invoice__invoice_date", "-pk")})


@business_tool
def list_contractors(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    qs = q.financial_contractors(q.filter_contractors())
    return {**metadata(p, "No directory date filter; account totals are all-time."),
            **page(qs, p, contractor_record, ("name", "pk"), CONTRACTOR_SORTS)}


@business_tool
def get_contractor_details(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    row, details = q.profile_detail(p["contractor_id"])
    return {**metadata(p, "All-time contractor account."), "contractor": contractor_record(row),
            **details}


@business_tool
def list_service_contracts(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    qs = q.financial_contracts(q.filter_contracts()).select_related("contractor", "created_by")
    return {**metadata(p, "Inclusive service contract start_date; linked invoiced amounts use all invoice dates."),
            **page(qs, p, contract_record, ("-start_date", "-created_at", "-pk"), CONTRACT_SORTS)}


@business_tool
def get_service_contract_details(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    row, totals = q.agreement_detail(p["contract_id"])
    return {**metadata(p, "Agreement dates are configuration; all-time current linked invoices."),
            "contract": contract_record(row), "linked_invoice_totals": totals}


@business_tool
def list_service_invoices(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    qs = q.filter_invoices().select_related("contractor", "contract", "created_by")
    return {**metadata(p, "Inclusive invoice_date; due_from/due_to additionally filter due_date."),
            **page(qs, p, invoice_record, ("-invoice_date", "-created_at", "-pk"), INVOICE_SORTS)}


@business_tool
def list_service_invoice_lines(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    qs = q.filter_lines().select_related("invoice", "invoice__contractor")
    return {**metadata(p, "Inclusive parent invoice_date; status filters parent invoice status."),
            **page(qs, p, line_record, ("pk",), LINE_SORTS)}


@business_tool
def list_contractor_payments(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    qs = q.filter_payments().select_related("contractor", "invoice", "created_by")
    return {**metadata(p, "Inclusive payment date; amounts are individual recorded disbursements, not invoice charges."),
            **page(qs, p, payment_record, ("-date", "-created_at", "-pk"), PAYMENT_SORTS)}


@business_tool
def get_service_invoice_details(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    row, related = q.invoice_detail(p["invoice_id"])
    def attachment(item):
        actor = item.uploaded_by
        allowed = actor and actor.restaurant_id == row.restaurant_id
        return {"id": item.pk, "original_filename": item.original_filename, "content_type": item.content_type,
                "file_size": item.file_size, "file_type": item.file_type, "uploaded_at": item.uploaded_at.isoformat(),
                "uploaded_by_id": actor.pk if allowed else None, "uploaded_by_name": actor.name if allowed else None,
                "authenticated_download_path": f"/api/contractors/invoices/{row.pk}/attachments/{item.pk}/download/"}
    def audit(item):
        return {"id": item.pk, "action": item.action, "created_at": item.created_at.isoformat(), "description": item.description,
                "old_values": item.old_values, "new_values": item.new_values}
    return {**metadata(p, "Current invoice with all-date related histories; each history is independently paginated."),
            "invoice": invoice_record(row),
            "lines": page(related["lines"], p, line_record, ("pk",), page_key="lines_page"),
            "payments": page(related["payments"], p, payment_record, ("-date", "-created_at", "-pk"), page_key="payments_page"),
            "attachments": page(related["attachments"], p, attachment, ("-uploaded_at", "-pk"), page_key="attachments_page"),
            "audit_changes": page(related["audit_changes"], p, audit, ("-created_at", "-pk"), page_key="audit_page")}


@business_tool
def get_contractor_ledger(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    return {**metadata(p, "Invoices on invoice_date, payments on date, invoices before payments on equal dates.",
                      "Signed balances reconstructed from current non-draft invoices and current payment records, not historical snapshots; current outstanding is separately floored at zero."),
            "contractor_id": p["contractor_id"], **q.ledger(p["contractor_id"])}


@business_tool
def get_contractor_summary(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    return {**metadata(p, "Period: contract start_date, invoice invoice_date, payment date; directory and current balances ignore date bounds."), **q.summary()}


@business_tool
def get_service_contracts_summary(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    return {**metadata(p, "Inclusive contract start_date; linked invoice totals ignore invoice date and include current settlement."), **q.contracts_summary()}


@business_tool
def get_service_invoices_summary(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    return {**metadata(p, "Inclusive invoice_date cohort; current_capped_paid/current_remaining use all payment dates, not period cash or past balances."), **q.invoices_summary()}


@business_tool
def get_contractor_payments_summary(context, p):
    q = ContractorQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)
    return {**metadata(p, "Inclusive payment date; recorded transactions do not independently prove bank or cash reconciliation."), **q.payments_summary()}


def identifier(description):
    return {"type": "integer", "minimum": 1, "description": description}


def choice(values, description):
    return {"type": "string", "enum": list(values), "description": description}


def date_filter(description):
    return {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$", "description": description + "; YYYY-MM-DD, inclusive, omitted means unbounded."}


CONTRACTOR_ID = identifier("One authorized contractor; omit for all contractors in the trusted active branch.")
SEARCH = {"type": "string", "minLength": 1, "maxLength": 120}
PAGING = {"page": {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1},
          "page_size": {"type": "integer", "minimum": 1, "maximum": 50, "default": 15}}
CONTRACTOR_FILTERS = {"contractor_id": CONTRACTOR_ID, "is_active": {"type": "boolean"},
                      "search": {**SEARCH, "description": "Name, contact person, phone or email substring."}}
CONTRACT_FILTERS = {"contractor_id": CONTRACTOR_ID,
    "status": choice(["draft", "active", "completed", "cancelled", "expired"], "Stored contract state; end dates do not automatically expire agreements."),
    "open_ended": {"type": "boolean", "description": "True: no end date; false: an end date is stored."},
    "search": {**SEARCH, "description": "Title, contractor name or notes substring."},
    "date_from": date_filter("Contract start_date lower bound"), "date_to": date_filter("Contract start_date upper bound")}
INVOICE_STATUS = choice(["draft", "approved", "partially_paid", "paid"], "Current invoice settlement state; drafts are excluded from recognized charges/payables.")
INVOICE_FILTERS = {"contractor_id": CONTRACTOR_ID, "contract_id": identifier("One authorized service contract."),
    "status": INVOICE_STATUS, "search": {**SEARCH, "description": "Stored invoice number, contractor, contract title, description or service-line text. Generated CINV labels are display references."},
    "date_from": date_filter("Invoice invoice_date lower bound"), "date_to": date_filter("Invoice invoice_date upper bound"),
    "due_from": date_filter("Additional due_date lower bound; invoices without due dates are excluded"),
    "due_to": date_filter("Additional due_date upper bound; invoices without due dates are excluded")}
PAYMENT_FILTERS = {"contractor_id": CONTRACTOR_ID, "invoice_id": identifier("One authorized invoice."),
    "contract_id": identifier("Payments linked through invoices to one authorized contract."),
    "invoice_status": INVOICE_STATUS,
    "payment_method": choice(["cash", "card", "bank_transfer", "mobile_money", "cheque", "other"], "Recorded payment method, not independently verified bank settlement."),
    "search": {**SEARCH, "description": "Contractor name, stored invoice number, reference or notes substring."},
    "date_from": date_filter("Payment date lower bound"), "date_to": date_filter("Payment date upper bound")}
LINE_FILTERS = {key: value for key, value in INVOICE_FILTERS.items() if key not in {"due_from", "due_to", "search"}}
LINE_FILTERS.update({"invoice_id": identifier("One authorized invoice; omit to list across matching invoices."),
    "service_type": {"type": "string", "minLength": 1, "maxLength": 100, "description": "Case-insensitive exact service type."},
    "search": {**SEARCH, "description": "Line service type or description substring."}})


def listing(filters, sorts):
    return obj({**filters, **PAGING, "sort": choice(sorts, "Whitelisted ordering; a stable ID resolves ties.")}, required=[])


def contractor_definitions():
    shared = "admin_contractors_shared_financial_meaning"
    profiles = "admin_contractors_profiles"
    agreements = "admin_contractors_service_contracts"
    invoices = "admin_contractors_service_invoices"
    payments = "admin_contractors_payments"
    current_summary = obj({**CURRENT_ACCOUNT["properties"], "sum_contractor_balances": AMOUNT,
                           "positive_balance_contractors": INTEGER, "recognized_invoice_balances": AMOUNT})
    detail_pages = {key: {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1}
                    for key in ("lines_page", "payments_page", "attachments_page", "audit_page")}
    specs = [
        (list_contractors, "List contractor contacts and current all-time balances, including inactive providers; no directory date filter.",
         listing(CONTRACTOR_FILTERS, CONTRACTOR_SORTS), envelope(paged(CONTRACTOR_RECORD)["properties"]), (profiles, shared),
         "Paginated contractor contacts/status and complete all-history invoiced, paid and floored outstanding balances for each provider; pagination does not limit account totals."),
        (get_contractor_details, "Get full contractor profile, all-time account totals and related record counts; agreement value is not debt.",
         obj({"contractor_id": CONTRACTOR_ID}), envelope({"contractor": CONTRACTOR_RECORD, "contract_count": INTEGER,
             "invoice_totals": INVOICE_TOTALS, "payment_count": INTEGER}), (profiles, shared),
         "One contractor profile, current all-history recognized invoice charges/payments/balance, contract count, invoice totals including separate drafts and unpaid counts, and payment count."),
        (list_service_contracts, "List agreements using optional start-date bounds; agreement values differ from all-time linked invoice charges.",
         listing(CONTRACT_FILTERS, CONTRACT_SORTS), envelope(paged(CONTRACT_RECORD)["properties"]), (agreements, shared),
         "Paginated agreements with dates, status and contractual value, plus current all-history linked invoiced charges; agreement value is not recognized expense or debt."),
        (get_service_contract_details, "Get full agreement and current all-time linked invoice financial totals, regardless of agreement status or dates.",
         obj({"contract_id": identifier("Authorized service contract ID.")}),
         envelope({"contract": CONTRACT_RECORD, "linked_invoice_totals": INVOICE_TOTALS}), (agreements, invoices),
         "One agreement and current all-history linked invoice counts, recognized/draft amounts, capped paid, remaining balances and payment totals, independent of agreement dates."),
        (list_service_invoices, "List individual invoices by invoice-date cohort, including drafts; Paid/Remaining are current all-date settlement amounts.",
         listing(INVOICE_FILTERS, INVOICE_SORTS), envelope(paged(INVOICE_RECORD)["properties"]), (invoices, shared),
         "Paginated invoices with contractor/contract references, invoice/due dates, status, recognized flag, totals and current cumulative paid/remaining; dates select an invoice cohort."),
        (get_service_invoice_details, "Get full invoice fields and independently paginated lines, all-date payments, attachment metadata and authorized audit changes. No file content.",
         obj({"invoice_id": identifier("Authorized invoice ID."), **detail_pages,
              "page_size": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5}}, required=["invoice_id"]),
         envelope({"invoice": INVOICE_RECORD, "lines": paged(LINE_RECORD), "payments": paged(PAYMENT_RECORD),
                   "attachments": paged(ATTACHMENT_RECORD), "audit_changes": paged(AUDIT_RECORD)}), (invoices, payments),
         "Full invoice and independently paginated service lines, all-date payment rows, attachment metadata/authenticated paths and authorized audit changes; no attachment content."),
        (list_service_invoice_lines, "List rounded service-line records across matching invoices or one invoice; dates/status belong to the parent invoice.",
         listing(LINE_FILTERS, LINE_SORTS), envelope(paged(LINE_RECORD)["properties"]), (invoices, shared),
         "Paginated individual service lines with parent invoice/provider, dates/status, recognized flag, service type, description, quantity, original unit price and rounded line total."),
        (list_contractor_payments, "List individual recorded disbursements by payment date, independent of invoice dates; no implicit month restriction.",
         listing(PAYMENT_FILTERS, PAYMENT_SORTS), envelope(paged(PAYMENT_RECORD)["properties"]), (payments, shared),
         "Paginated individual recorded payments, provider/invoice/contract references, payment dates/methods, amounts and notes; disbursements are not additional invoice expense."),
        (get_contractor_ledger, "Get a paginated contractor ledger: non-draft invoice debits and payment credits, signed running balances; reconstructed from current records, not historical snapshots.",
         obj({"contractor_id": CONTRACTOR_ID, "date_from": date_filter("Transaction date lower bound"),
              "date_to": date_filter("Transaction date upper bound"), **PAGING,
              "order": {"type": "string", "enum": ["ascending", "descending"], "default": "ascending"}}, required=["contractor_id"]),
         envelope({"contractor_id": INTEGER, **paged(obj({"date": TEXT, "type": TEXT, "id": INTEGER, "label": TEXT,
              "status": TEXT, "debit": AMOUNT, "credit": AMOUNT, "running_balance": AMOUNT}))["properties"],
              "range": obj({"invoice_count": INTEGER, "payment_count": INTEGER, "opening_reconstructed": AMOUNT, "invoice_debits": AMOUNT, "payment_credits": AMOUNT, "closing_reconstructed": AMOUNT}),
              "current": CURRENT_ACCOUNT}), (profiles, payments, invoices),
         "Paginated chronological invoice debits/payment credits with signed running balances; range opening, activity and closing reconstruction, counts, and separate current floored account totals."),
        (get_contractor_summary, "Summarize matching contractor accounts: directory counts; period agreement values/start dates, non-draft invoice charges/invoice dates, payments/payment dates; separate all-time current balances. Aggregate net debt can differ from summed provider or invoice balances.",
         obj({**CONTRACTOR_FILTERS, "date_from": date_filter("Activity lower bound on each model's own business date"),
              "date_to": date_filter("Activity upper bound on each model's own business date")}, required=[]),
         envelope({"contractors": obj({"count": INTEGER, "active": INTEGER, "inactive": INTEGER}),
                   "activity": obj({"contract_count": INTEGER, "agreement_value": AMOUNT,
                       "invoice_count_including_drafts": INTEGER, "recognized_invoice_count": INTEGER,
                       "draft_invoice_count": INTEGER, "draft_face_value": AMOUNT,
                       "recognized_charges": AMOUNT, "payment_count": INTEGER, "recorded_payments": AMOUNT, "net_activity": AMOUNT,
                       "invoice_statuses": INVOICE_STATUSES, "contract_statuses": CONTRACT_STATUSES, "payment_methods": PAYMENT_METHODS}),
                   "current": current_summary}),
         (shared, "admin_contractors_dashboard", profiles, "admin_contractors_payables"),
         "Directory counts; period agreement values, recognized invoice charges, separate draft values, payment totals and status/method breakdowns; current all-history net-first debt, summed contractor balances and summed invoice balances for reconciliation."),
        (get_service_contracts_summary, "Aggregate filtered agreements by start_date and stored status; sum agreement values separately from all-time current linked invoice charges and settlement.",
         obj(CONTRACT_FILTERS, required=[]), envelope({"count": INTEGER, "agreement_value": AMOUNT,
              "open_ended_count": INTEGER, "by_status": CONTRACT_STATUSES, "current_linked_invoices": INVOICE_TOTALS}), (agreements, shared),
         "Complete filtered agreement count/value, open-ended count and status breakdown, plus all-history current linked invoice charges, drafts, capped paid and remaining; agreement values stay separate."),
        (get_service_invoices_summary, "Aggregate invoice-date cohorts: counts/statuses, draft face value, recognized charges, current all-date Paid/Remaining and top ten service types. No historical or cash snapshot.",
         obj(INVOICE_FILTERS, required=[]), envelope({"totals": INVOICE_TOTALS, "by_status": INVOICE_STATUSES,
              "service_types": obj({"groups": array(obj({"service_type": TEXT, "line_count": INTEGER, "recognized_charges": AMOUNT})),
                                    "total_groups": INTEGER, "other_charges": AMOUNT})}), (invoices, "admin_contractors_payables", shared),
         "Complete invoice-cohort counts/status amounts, draft face values, recognized charges, current all-date capped paid/remaining, linked payment totals, and top service types with remainder charges."),
        (get_contractor_payments_summary, "Aggregate payment-date disbursements, distinct providers/invoices, payment methods and current invoice states; not service expense or reconciled cash.",
         obj(PAYMENT_FILTERS, required=[]), envelope({"count": INTEGER, "recorded_payments": AMOUNT,
              "contractor_count": INTEGER, "invoice_count": INTEGER, "by_method": PAYMENT_METHODS,
              "by_current_invoice_status": array(obj({"status": TEXT, "count": INTEGER, "amount": AMOUNT}))}), (payments, shared),
         "Complete payment-row count/amount, distinct provider/invoice counts, payment-method and current invoice-status breakdowns; period uses payment dates, not invoice dates."),
    ]
    return tuple(ToolDefinition(id=handler.__name__, description=description, domain="contractors", parameters=parameters,
                                output=output, knowledge_ids=knowledge_ids, authorize=partial(authorize_tool, handler.__name__), handler=handler, returns=returns)
                 for handler, description, parameters, output, knowledge_ids, returns in specs)


EXPENSE_RECORD = obj({"id": INTEGER, "name": TEXT, "amount": AMOUNT, "currency": TEXT,
    "exchange_rate": AMOUNT, "amount_afn": AMOUNT, "date": TEXT, "description": TEXT})
EXPENSE_HISTORY_RECORD = obj({"id": INTEGER, "name": TEXT, "amount": AMOUNT, "currency": TEXT,
    "exchange_rate": AMOUNT, "amount_afn": AMOUNT, "date_time": TEXT, "description": TEXT,
    "action": TEXT, "changed_fields": {"type": ["object", "null"]}})
EXPENSE_SORTS = {key: (key, "pk") for key in
    ("date", "-date", "name", "-name", "amount", "-amount", "amount_afn", "-amount_afn", "id", "-id")}
HISTORY_SORTS = {key: (key, "pk") for key in
    ("date_time", "-date_time", "name", "-name", "amount", "-amount", "amount_afn", "-amount_afn", "action", "-action", "id", "-id")}
EXPENSE_FILTERS = {
    "currency": choice(["AFN", "USD"], "Original recorded currency; all AFN totals include saved conversions."),
    "name": {"type": "string", "minLength": 1, "maxLength": 200, "description": "Case-insensitive exact expense name; not a category or unique record identifier."},
    "search": {**SEARCH, "description": "Expense name or description substring."},
    "date_from": date_filter("Expense date lower bound"), "date_to": date_filter("Expense date upper bound")}
HISTORY_FILTERS = {**EXPENSE_FILTERS,
    "action": choice(["created", "updated", "deleted"], "Recorded audit event action, not an expense status."),
    "date_from": date_filter("Event date_time lower calendar-day bound in the server business timezone"),
    "date_to": date_filter("Event date_time upper calendar-day bound in the server business timezone")}


def expense_envelope(fields):
    return obj({"scope": {"const": "trusted_active_branch"}, "reporting_currency": {"const": "AFN"},
        "date_basis": TEXT, "timezone": TEXT, "period": obj({"from": OPTIONAL_TEXT, "to": OPTIONAL_TEXT}),
        "financial_basis": TEXT, **fields})


def expense_metadata(p, *, history=False, detail=False):
    from django.utils import timezone
    return {"scope": "trusted_active_branch", "reporting_currency": "AFN",
        "date_basis": "Recorded event date_time; inclusive local calendar days." if history else
                      "Current expense record date; inclusive dates." if not detail else "Current expense record date; no history inferred.",
        "timezone": timezone.get_current_timezone_name(), "period": {"from": p.get("date_from"), "to": p.get("date_to")},
        "financial_basis": "Audit snapshots/events only; never additional expense transactions. No expense ID link is recorded." if history else
                           "Saved AFN equivalents of matching current records; omitted dates mean all-time. Original USD amounts are already included in AFN totals; do not add them again. Not a historical snapshot or independently verified cash movement."}


def expense_record(row):
    return {"id": row.pk, "name": row.name, "amount": money(row.amount), "currency": row.currency,
        "exchange_rate": money(row.exchange_rate), "amount_afn": money(row.amount_afn),
        "date": row.date.isoformat(), "description": row.description}


def expense_history_record(row):
    from django.utils import timezone
    return {"id": row.pk, "name": row.name, "amount": money(row.amount), "currency": row.currency,
        "exchange_rate": money(row.exchange_rate), "amount_afn": money(row.amount_afn),
        "date_time": timezone.localtime(row.date_time).isoformat(), "description": row.description,
        "action": row.action, "changed_fields": row.changed_fields}


def expense_queries(context, p):
    return ExpenseQueries(restaurant_id=context.principal.restaurant_id, branch_id=context.principal.branch_id, parameters=p)


@business_tool
def list_expenses(context, p):
    return {**expense_metadata(p), **page(expense_queries(context, p).filtered(), p,
        expense_record, ("-date", "-pk"), EXPENSE_SORTS)}


@business_tool
def get_expense_details(context, p):
    return {**expense_metadata(p, detail=True), "expense": expense_record(expense_queries(context, p).detail(p["expense_id"]))}


@business_tool
def list_expense_history(context, p):
    return {**expense_metadata(p, history=True), **page(expense_queries(context, p).filtered(history=True), p,
        expense_history_record, ("-date_time", "-pk"), HISTORY_SORTS)}


@business_tool
def get_expense_summary(context, p):
    return {**expense_metadata(p), **expense_queries(context, p).summary()}


@business_tool
def get_expense_history_summary(context, p):
    return {**expense_metadata(p, history=True), **expense_queries(context, p).history_summary()}


def expense_definitions():
    expenses = "admin_finance_expenses"
    history = "admin_finance_expense_detail_history"
    def groups(key):
        return obj({"groups": array(obj({key: TEXT, "count": INTEGER, "total_afn": AMOUNT})),
                    "total_groups": INTEGER, "other_count": INTEGER, "other_total_afn": AMOUNT})
    specs = [
        (list_expenses, "List current expense records by expense date, original currency and name/search; saved AFN equivalents, bounded pagination; omitted dates mean all-time.",
         listing(EXPENSE_FILTERS, EXPENSE_SORTS), expense_envelope(paged(EXPENSE_RECORD)["properties"]), (expenses,),
         "Paginated current expense records with original currency/amount, saved exchange rate and AFN equivalent, business date and description; saved conversions are not recomputed."),
        (get_expense_details, "Get one authorized current expense: original amount/currency, saved exchange rate, AFN equivalent, expense date and description. No reliable history-record link exists.",
         obj({"expense_id": identifier("Authorized current expense record ID; obtain from list_expenses or the user.")}),
         expense_envelope({"expense": EXPENSE_RECORD}), (expenses, history),
         "One current expense record with original amount/currency, saved exchange rate, AFN equivalent, date and description; no reliable link to expense-history events."),
        (list_expense_history, "List expense creation/update/deletion snapshots and changed fields by recorded event timestamp in business timezone; audit events are not additional spending and have no expense ID link.",
         listing(HISTORY_FILTERS, HISTORY_SORTS), expense_envelope(paged(EXPENSE_HISTORY_RECORD)["properties"]), (history,),
         "Paginated created/updated/deleted audit snapshots with original and AFN amounts, event timestamps and changed fields; events are not additional spending or reliably linked expense IDs."),
        (get_expense_summary, "Aggregate matching current expenses by expense date: counts, saved AFN totals/statistics, original currency totals, top ten names and latest twelve months with remainder totals. No history sums; USD is included in AFN.",
         obj(EXPENSE_FILTERS, required=[]), expense_envelope({
             "totals": obj({"count": INTEGER, "total_afn": AMOUNT, "average_afn": AMOUNT, "minimum_afn": AMOUNT,
                 "maximum_afn": AMOUNT, "first_expense_date": OPTIONAL_TEXT, "last_expense_date": OPTIONAL_TEXT,
                 "negative_amount_count": INTEGER, "zero_amount_count": INTEGER, "negative_rate_count": INTEGER}),
             "by_currency": array(obj({"currency": TEXT, "count": INTEGER, "original_amount": AMOUNT, "total_afn": AMOUNT})),
             "by_name": groups("name"), "by_month": groups("month")}), (expenses,),
         "Complete current-record counts, AFN total/average/min/max and date bounds; original-currency totals, top names and latest months with remainders. USD is already included in AFN; no audit-snapshot sums."),
        (get_expense_history_summary, "Count audit events by action, original currency and latest twelve event months in business timezone, including first/last timestamps and remaining event counts. Never sum snapshots as expenses.",
         obj(HISTORY_FILTERS, required=[]), expense_envelope({"event_count": INTEGER, "first_event_at": OPTIONAL_TEXT,
             "last_event_at": OPTIONAL_TEXT, "by_action": array(obj({"action": TEXT, "event_count": INTEGER})),
             "by_currency": array(obj({"currency": TEXT, "event_count": INTEGER})),
             "by_month": obj({"groups": array(obj({"month": TEXT, "event_count": INTEGER})),
                              "total_groups": INTEGER, "other_event_count": INTEGER})}), (history,),
         "Event counts and first/last timestamps, action/currency breakdowns and latest event months with remainder counts; audit snapshots are never summed as expenses."),
    ]
    return tuple(ToolDefinition(id=handler.__name__, description=description, domain="finance", parameters=parameters,
        output=output, knowledge_ids=knowledge_ids, authorize=partial(authorize_tool, handler.__name__), handler=handler, returns=returns)
        for handler, description, parameters, output, knowledge_ids, returns in specs)


# Inventory and Procurement contracts and thin handlers stay in this unified file.
# Queries, financial semantics and scope enforcement live in inventory.selectors.
DECIMAL = {"type": "string", "pattern": r"^-?\d+(?:\.\d+)?$"}
NULL_DECIMAL = {"type": ["string", "null"], "pattern": r"^-?\d+(?:\.\d+)?$"}
IP_DATES = {"date": date_filter("One business date; mutually exclusive with range bounds"),
    "date_from": date_filter("Activity lower bound"), "date_to": date_filter("Activity upper bound")}
IP_INGREDIENT = {"ingredient_id": identifier("Ingredient ID in the authorized population."),
    "ingredient_name": {**SEARCH, "description": "Ingredient name substring; detail/profile requires an unambiguous match."}}
IP_SUPPLIER = {"supplier_id": identifier("Supplier ID in the active branch."),
    "supplier_name": {**SEARCH, "description": "Supplier name substring; detail/profile requires an unambiguous match."}}
IP_INVOICE = {"invoice_id": identifier("Purchase invoice ID."),
    "invoice_number": {**SEARCH, "description": "Stored invoice number substring; details require an unambiguous match."}}
IP_STATUS = choice(["draft", "unpaid", "partially_paid", "paid"], "Stored invoice status; draft values are not recognized charges.")
IP_MOVEMENT = choice(["purchase", "order", "adjustment", "waste", "production", "production_adjustment", "transfer_out", "transfer_in"], "Actual recorded stock movement category.")
IP_STOCK_FILTERS = {**IP_INGREDIENT, "is_active": BOOLEAN,
    "unit": choice(["kg", "g", "l", "ml", "pcs"], "Original physical stock unit."),
    "stock_status": choice(["normal", "low_stock", "out_of_stock", "negative", "unknown"], "Current stock status; missing shared branch stock is unknown."),
    "low_stock": BOOLEAN, "out_of_stock": BOOLEAN}
IP_PURCHASE_FILTERS = {**IP_INGREDIENT, **IP_SUPPLIER, **IP_INVOICE, **IP_DATES,
    "status": IP_STATUS, "is_inventory_posted": BOOLEAN}
IP_PAYMENT_FILTERS = {**IP_SUPPLIER, **IP_INVOICE, **IP_DATES,
    "payment_method": choice(["cash", "card", "bank_transfer", "mobile_money", "other"], "Recorded payment method.")}
IP_MOVEMENT_FILTERS = {**IP_INGREDIENT, **IP_DATES, "movement_type": IP_MOVEMENT,
    "movement_types": {"type": "array", "items": IP_MOVEMENT, "minItems": 1, "maxItems": 8, "uniqueItems": True},
    "order_id": identifier("Related order ID; timestamps remain movement event times.")}
IP_TRANSFER_FILTERS = {**IP_INGREDIENT, **IP_DATES,
    "status": choice(["pending", "approved", "rejected", "cancelled"], "Request status; only approved means completed."),
    "from_branch_id": identifier("Source endpoint filter within permitted transfer visibility."),
    "to_branch_id": identifier("Destination endpoint filter within permitted transfer visibility.")}
IP_GROUPING = {**PAGING,
    "ranking": choice(["identity", "highest", "lowest"], "Order groups by their first stated metric; quantities rank within original units, not comparable across units."),
    "group_by": choice(["month", "day"], "Trend interval; omitted means month.")}
IP_SORTS = {
    "ingredients": ("name", "-name", "available", "-available", "stock_value", "-stock_value"),
    "stocks": ("name", "-name", "available", "-available", "stock_value", "-stock_value"),
    "low_stock": ("name", "-name", "available", "-available"),
    "recipes": ("id", "-id", "quantity_required", "-quantity_required"),
    "lines": ("id", "-id", "quantity", "-quantity", "total_price", "-total_price"),
    "history": ("id", "-id", "quantity", "-quantity", "total_price", "-total_price"),
    "movements": ("created_at", "-created_at", "change_quantity", "-change_quantity"),
    "transfers": ("created_at", "-created_at", "quantity", "-quantity"),
    "logs": ("created_at", "-created_at"),
    "suppliers": ("name", "-name", "balance", "-balance", "purchases", "-purchases"),
    "invoices": ("purchase_date", "-purchase_date", "total_amount", "-total_amount", "invoice_number", "-invoice_number"),
    "payments": ("date", "-date", "amount", "-amount"),
}


def ip_queries(context, p, operation):
    return InventoryQueries(principal=context.principal, parameters=p, operation=operation)


def ip_metadata(p):
    return {"scope": "trusted_authorized_scope", "currency": "AFN", "timezone": "Asia/Kabul",
        "period": {"from": p.get("date", p.get("date_from")), "to": p.get("date", p.get("date_to"))},
        "basis": "Current stock and supplier balances ignore activity dates. Purchase dates filter invoice cohorts/lines; payment dates filter payment rows; movement/transfer/log timestamps use inclusive Kabul days. Omitted dates mean all history. Invoice cohort Paid/Remaining include all payment dates and are not historical balances. Ingredient-filtered invoice financials cover whole matching invoices; ingredient line amounts are separate. Stock value is current quantity x current cost, not historical spending/COGS. Movement categories are separate views, not additional purchases. Quantities retain original units; cross-unit numeric rankings are not physical comparisons. Transfers use creation date and count requests once. Ledgers reconstruct current records, not immutable snapshots."}


def ip_result(p, **payload):
    return json_values({**ip_metadata(p), **payload})


def ip_actor(person, restaurant_id):
    allowed = person and person.restaurant_id == restaurant_id
    return {"id": person.pk if allowed else None, "name": person.name if allowed else None}


def ip_ingredient(row):
    def value(key):
        return row.get(key) if isinstance(row, dict) else getattr(row, key)
    return {"id": value("id"), "name": value("name"), "unit": value("unit"), "is_active": value("is_active"),
        "definition_branch_id": value("branch_id"), "shared_definition": value("branch_id") is None,
        "branch_id": value("applicable_branch_id"), "stock_row_id": value("stock_row_id"), "stock_active": value("stock_active"),
        "available_quantity": value("available"), "minimum_threshold": value("threshold"),
        "current_unit_cost": value("cost"), "current_stock_value": value("stock_value"), "stock_status": value("stock_status")}


def ip_supplier(row):
    return {"id": row.pk, "branch_id": row.branch_id,
        **{key: getattr(row, key) for key in ("name", "contact_person", "phone", "email", "address", "notes", "is_active")},
        "recognized_purchases": row.purchases, "recorded_payments": row.paid, "outstanding_balance": row.balance}


def ip_invoice(row):
    return {"id": row.pk, "invoice_number": row.invoice_number, "reference": row.invoice_number or f"PINV-{row.pk}",
        "supplier_id": row.supplier_id, "supplier_name": row.supplier.name if row.supplier_id else None,
        "branch_id": row.branch_id, "purchase_date": row.purchase_date, "due_date": row.due_date,
        "status": row.status, "recognized": row.status != "draft", "total_amount": row.total_amount,
        "stored_paid_amount": row.amount_paid, "current_capped_paid": row.effective_paid, "remaining_balance": row.remaining,
        "is_inventory_posted": row.is_inventory_posted, "notes": row.notes,
        "created_by": ip_actor(row.created_by, row.restaurant_id), "created_at": row.created_at, "updated_at": row.updated_at}


def ip_line(row):
    movement = row.stock_movement
    permitted_movement = movement and movement.restaurant_id == row.invoice.restaurant_id and movement.branch_id == row.invoice.branch_id and movement.ingredient_id == row.ingredient_id
    return {"id": row.pk, "invoice_id": row.invoice_id, "invoice_number": row.invoice.invoice_number,
        "invoice_status": row.invoice.status, "recognized": row.invoice.status != "draft", "purchase_date": row.invoice.purchase_date,
        "supplier_id": row.invoice.supplier_id, "supplier_name": row.invoice.supplier.name if row.invoice.supplier_id else None,
        "ingredient_id": row.ingredient_id, "ingredient_name": row.ingredient.name, "unit": row.ingredient.unit,
        "quantity": row.quantity, "historical_unit_price": row.unit_price, "line_total": row.total_price,
        "stock_movement_id": movement.pk if permitted_movement else None}


def ip_payment(row):
    return {"id": row.pk, "supplier_id": row.supplier_id, "supplier_name": row.supplier.name,
        "invoice_id": row.purchase_invoice_id, "invoice_number": row.purchase_invoice.invoice_number,
        "date": row.date, "amount": row.amount, "payment_method": row.payment_method,
        "reference_number": row.reference_number, "notes": row.notes, "created_by": ip_actor(row.created_by, row.restaurant_id)}


def ip_movement(row):
    return {"id": row.pk, "ingredient_id": row.ingredient_id, "ingredient_name": row.ingredient.name,
        "unit": row.ingredient.unit, "branch_id": row.branch_id, "signed_quantity": row.change_quantity,
        "movement_type": row.movement_type, "unit_cost": row.unit_cost, "notes": row.note,
        "order_id": row.related_order_id, "created_by": ip_actor(row.created_by, row.restaurant_id), "created_at": row.created_at}


def ip_transfer(row):
    return {"id": row.pk, "ingredient_id": row.ingredient_id, "ingredient_name": row.ingredient.name,
        "unit": row.ingredient.unit, "quantity": row.quantity, "status": row.status, "notes": row.notes,
        "from_branch_id": row.from_branch_id, "from_branch_name": row.from_branch.name,
        "to_branch_id": row.to_branch_id, "to_branch_name": row.to_branch.name,
        "created_by": ip_actor(row.created_by, row.restaurant_id), "approved_by": ip_actor(row.approved_by, row.restaurant_id),
        "created_at": row.created_at, "approved_at": row.approved_at, "updated_at": row.updated_at}


def ip_recipe(row):
    return {"id": row.pk, "ingredient_id": row.ingredient_id, "ingredient_name": row.ingredient.name,
        "unit": row.ingredient.unit, "menu_item_id": row.menu_item_id, "menu_item_name": row.menu_item.name,
        "menu_item_available": row.menu_item.is_available, "quantity_required": row.quantity_required}


def ip_list(context, p, operation, kind, serializer):
    q = ip_queries(context, p, operation)
    order = p.get("sort", IP_SORTS[kind][0])
    ordering = (order, "id", "applicable_branch_id") if kind == "stocks" else (order, "id")
    extra = {"excluded_movement_types": q.excluded_movement_types} if kind == "movements" else {}
    return ip_result(p, **page(q.records(kind), p, serializer, ordering), **extra)


@business_tool
def list_ingredients(context, p):
    return ip_list(context, p, "list_ingredients", "ingredients", ip_ingredient)


@business_tool
def get_ingredient_details(context, p):
    row, count = ip_queries(context, p, "get_ingredient_details").ingredient_detail()
    return ip_result(p, ingredient=ip_ingredient(row), recipe_usage_count=count)


@business_tool
def list_ingredient_stocks(context, p):
    return ip_list(context, p, "list_ingredient_stocks", "stocks", ip_ingredient)


@business_tool
def list_ingredient_recipe_usages(context, p):
    return ip_list(context, p, "list_ingredient_recipe_usages", "recipes", ip_recipe)


@business_tool
def list_ingredient_purchase_history(context, p):
    return ip_list(context, p, "list_ingredient_purchase_history", "history", ip_line)


@business_tool
def list_stock_movements(context, p):
    return ip_list(context, p, "list_stock_movements", "movements", ip_movement)


@business_tool
def get_stock_movement_details(context, p):
    q = ip_queries(context, p, "get_stock_movement_details")
    row = q.one(q.records("movements"), p, "movement_id", "unused")
    return ip_result(p, movement=ip_movement(row))


@business_tool
def list_low_stock_ingredients(context, p):
    return ip_list(context, p, "list_low_stock_ingredients", "low_stock", ip_ingredient)


@business_tool
def list_stock_transfers(context, p):
    return ip_list(context, p, "list_stock_transfers", "transfers", ip_transfer)


@business_tool
def get_stock_transfer_details(context, p):
    q = ip_queries(context, p, "get_stock_transfer_details")
    return ip_result(p, transfer=ip_transfer(q.one(q.records("transfers"), p, "transfer_id", "unused")))


@business_tool
def list_stock_transfer_logs(context, p):
    q = ip_queries(context, p, "list_stock_transfer_logs")
    def serialize(row):
        return {"id": row.pk, "transfer_id": row.transfer_id, "action": row.action, "message": row.message,
            "actor": ip_actor(row.actor, q.restaurant_id), "created_at": row.created_at}
    return ip_result(p, **page(q.records("logs"), p, serialize, (p.get("sort", "created_at"), "id")))


@business_tool
def list_suppliers(context, p):
    return ip_list(context, p, "list_suppliers", "suppliers", ip_supplier)


@business_tool
def get_supplier_details(context, p):
    row, details = ip_queries(context, p, "get_supplier_details").supplier_detail()
    return ip_result(p, supplier=ip_supplier(row), **details)


@business_tool
def list_purchase_invoices(context, p):
    return ip_list(context, p, "list_purchase_invoices", "invoices", ip_invoice)


@business_tool
def get_purchase_invoice_details(context, p):
    q = ip_queries(context, p, "get_purchase_invoice_details")
    row, related = q.invoice_detail()
    def attachment(item):
        return {"id": item.pk, "original_filename": item.original_filename, "content_type": item.content_type,
            "file_size": item.file_size, "file_type": item.file_type, "uploaded_at": item.uploaded_at,
            "uploaded_by": ip_actor(item.uploaded_by, q.restaurant_id)}
    return ip_result(p, invoice=ip_invoice(row),
        lines=page(related["lines"], p, ip_line, ("id",), page_key="lines_page"),
        payments=page(related["payments"], p, ip_payment, ("date", "id"), page_key="payments_page"),
        attachments=page(related["attachments"], p, attachment, ("id",), page_key="attachments_page"))


@business_tool
def list_purchase_invoice_lines(context, p):
    return ip_list(context, p, "list_purchase_invoice_lines", "lines", ip_line)


@business_tool
def list_supplier_payments(context, p):
    return ip_list(context, p, "list_supplier_payments", "payments", ip_payment)


@business_tool
def get_supplier_ledger(context, p):
    row, ledger = ip_queries(context, p, "get_supplier_ledger").ledger()
    return ip_result(p, supplier=ip_supplier(row), ledger=ledger)


@business_tool
def get_inventory_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_inventory_summary").inventory_summary())


@business_tool
def get_ingredient_summary(context, p):
    row, summary = ip_queries(context, p, "get_ingredient_summary").ingredient_summary()
    return ip_result(p, current=ip_ingredient(row), **summary)


@business_tool
def get_low_stock_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_low_stock_summary").inventory_summary(low=True))


@business_tool
def get_stock_movements_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_stock_movements_summary").movement_summary())


@business_tool
def get_consumption_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_consumption_summary").movement_summary(source="consumption"))


@business_tool
def get_waste_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_waste_summary").movement_summary(source="waste"))


@business_tool
def get_stock_transfers_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_stock_transfers_summary").transfers_summary())


@business_tool
def get_suppliers_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_suppliers_summary").suppliers_summary())


@business_tool
def get_supplier_summary(context, p):
    row, summary = ip_queries(context, p, "get_supplier_summary").supplier_activity(one=True)
    return ip_result(p, supplier=ip_supplier(row), **summary)


@business_tool
def get_purchase_invoices_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_purchase_invoices_summary").purchase_summary())


@business_tool
def get_supplier_payments_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_supplier_payments_summary").payment_summary())


@business_tool
def get_procurement_summary(context, p):
    return ip_result(p, **ip_queries(context, p, "get_procurement_summary").procurement_summary())


IP_ACTOR = obj({"id": OPTIONAL_ID, "name": OPTIONAL_TEXT})
IP_INGREDIENT_RECORD = obj({"id": INTEGER, "name": TEXT, "unit": TEXT, "is_active": BOOLEAN,
    "definition_branch_id": OPTIONAL_ID, "shared_definition": BOOLEAN, "branch_id": INTEGER,
    "stock_row_id": OPTIONAL_ID, "stock_active": {"type": ["boolean", "null"]}, "available_quantity": NULL_DECIMAL,
    "minimum_threshold": NULL_DECIMAL, "current_unit_cost": NULL_DECIMAL, "current_stock_value": NULL_DECIMAL, "stock_status": TEXT})
IP_SUPPLIER_RECORD = obj({"id": INTEGER, "branch_id": INTEGER, **{key: TEXT for key in ("name", "contact_person", "phone", "email", "address", "notes")},
    "is_active": BOOLEAN, **{key: DECIMAL for key in ("recognized_purchases", "recorded_payments", "outstanding_balance")}})
IP_INVOICE_RECORD = obj({"id": INTEGER, "invoice_number": TEXT, "reference": TEXT, "supplier_id": OPTIONAL_ID,
    "supplier_name": OPTIONAL_TEXT, "branch_id": INTEGER, "purchase_date": TEXT, "due_date": OPTIONAL_TEXT,
    "status": TEXT, "recognized": BOOLEAN, **{key: DECIMAL for key in ("total_amount", "stored_paid_amount", "current_capped_paid", "remaining_balance")},
    "is_inventory_posted": BOOLEAN, "notes": TEXT, "created_by": IP_ACTOR, "created_at": TEXT, "updated_at": TEXT})
IP_LINE_RECORD = obj({"id": INTEGER, "invoice_id": INTEGER, "invoice_number": TEXT, "invoice_status": TEXT,
    "recognized": BOOLEAN, "purchase_date": TEXT, "supplier_id": OPTIONAL_ID, "supplier_name": OPTIONAL_TEXT,
    "ingredient_id": INTEGER, "ingredient_name": TEXT, "unit": TEXT, "quantity": DECIMAL,
    "historical_unit_price": DECIMAL, "line_total": DECIMAL, "stock_movement_id": OPTIONAL_ID})
IP_PAYMENT_RECORD = obj({"id": INTEGER, "supplier_id": INTEGER, "supplier_name": TEXT, "invoice_id": INTEGER,
    "invoice_number": TEXT, "date": TEXT, "amount": DECIMAL, "payment_method": TEXT, "reference_number": TEXT,
    "notes": TEXT, "created_by": IP_ACTOR})
IP_MOVEMENT_RECORD = obj({"id": INTEGER, "ingredient_id": INTEGER, "ingredient_name": TEXT, "unit": TEXT,
    "branch_id": INTEGER, "signed_quantity": DECIMAL, "movement_type": TEXT, "unit_cost": NULL_DECIMAL,
    "notes": OPTIONAL_TEXT, "order_id": OPTIONAL_ID, "created_by": IP_ACTOR, "created_at": TEXT})
IP_TRANSFER_RECORD = obj({"id": INTEGER, "ingredient_id": INTEGER, "ingredient_name": TEXT, "unit": TEXT,
    "quantity": DECIMAL, "status": TEXT, "notes": TEXT, "from_branch_id": INTEGER, "from_branch_name": TEXT,
    "to_branch_id": INTEGER, "to_branch_name": TEXT, "created_by": IP_ACTOR, "approved_by": IP_ACTOR,
    "created_at": TEXT, "approved_at": OPTIONAL_TEXT, "updated_at": TEXT})
IP_RECIPE_RECORD = obj({"id": INTEGER, "ingredient_id": INTEGER, "ingredient_name": TEXT, "unit": TEXT,
    "menu_item_id": INTEGER, "menu_item_name": TEXT, "menu_item_available": BOOLEAN, "quantity_required": DECIMAL})
IP_LOG_RECORD = obj({"id": INTEGER, "transfer_id": INTEGER, "action": TEXT, "message": TEXT, "actor": IP_ACTOR, "created_at": TEXT})
IP_INVOICE_TOTALS = obj({**{key: INTEGER for key in ("count", "recognized_count", "draft_count", "unpaid_count")},
    **{key: DECIMAL for key in ("recognized_charges", "draft_face_value", "current_capped_paid", "current_remaining")}})
IP_CURRENT_SUPPLIERS = obj({**{key: INTEGER for key in ("count", "active", "inactive")},
    **{key: DECIMAL for key in ("recognized_purchases", "recorded_payments", "sum_supplier_balances", "aggregate_net_first_balance", "recognized_invoice_remaining")}})


def ip_group(dimensions, metrics):
    fields = {key: OPTIONAL_ID if key.endswith("_id") else OPTIONAL_TEXT for key in dimensions}
    return paged(obj({**fields, "count": INTEGER, **{key: DECIMAL for key in metrics}}))


IP_PURCHASE_SUMMARY = {"invoice_cohort": IP_INVOICE_TOTALS,
    "by_status": array(obj({"status": TEXT, "count": INTEGER, "face_value": DECIMAL})),
    "by_supplier": ip_group(("supplier_id", "supplier__name"), ("charges",)),
    "ingredients": ip_group(("ingredient_id", "ingredient__name", "ingredient__unit"), ("quantity", "line_charges")),
    "trends": ip_group(("period",), ("charges",))}
IP_PAYMENTS_SUMMARY = {"payment_count": INTEGER, "recorded_payments": DECIMAL,
    "by_method": array(obj({"payment_method": TEXT, "count": INTEGER, "amount": DECIMAL})),
    "by_supplier": ip_group(("supplier_id", "supplier__name"), ("amount",)),
    "by_invoice": ip_group(("purchase_invoice_id", "purchase_invoice__invoice_number"), ("amount",)),
    "trends": ip_group(("period",), ("amount",))}
IP_SUPPLIERS_SUMMARY = {"current": IP_CURRENT_SUPPLIERS, "purchases": obj(IP_PURCHASE_SUMMARY),
    "payments": obj(IP_PAYMENTS_SUMMARY), "supplier_ranking": paged(obj({"id": INTEGER, "name": TEXT,
        "is_active": BOOLEAN, "purchases": DECIMAL, "paid": DECIMAL, "balance": DECIMAL}))}
IP_INVENTORY_SUMMARY = {"current": obj({**{key: INTEGER for key in ("ingredient_count", "active", "inactive", "low_stock", "out_of_stock", "negative", "unknown_stock")}, "valuation": DECIMAL, "valuation_complete": BOOLEAN, "valuation_scope": TEXT}),
    "by_unit_status": array(obj({"unit": TEXT, "stock_status": TEXT, "is_active": BOOLEAN,
        "count": INTEGER, "quantity": NULL_DECIMAL, "threshold": NULL_DECIMAL, "value": NULL_DECIMAL}))}


def ip_movement_output(usage=False):
    metrics = (["net_recorded_usage"] if usage else []) + ["net_quantity", "increases", "decreases"]
    return {"movement_count": INTEGER, "excluded_movement_types": array(TEXT),
        "by_unit": array(obj({"ingredient__unit": TEXT, "count": INTEGER, **{key: DECIMAL for key in metrics}})),
        "by_type_unit": array(obj({"movement_type": TEXT, "ingredient__unit": TEXT, "count": INTEGER, **{key: DECIMAL for key in metrics}})),
        "by_ingredient": ip_group(("ingredient_id", "ingredient__name", "ingredient__unit"), metrics),
        "trends": ip_group(("period", "ingredient__unit", "movement_type"), metrics)}


def ip_envelope(fields):
    return obj({"scope": {"const": "trusted_authorized_scope"}, "currency": {"const": "AFN"},
        "timezone": {"const": "Asia/Kabul"}, "period": obj({"from": OPTIONAL_TEXT, "to": OPTIONAL_TEXT}), "basis": TEXT, **fields})


def inventory_procurement_definitions():
    inv = "admin_inventory_ingredients"
    movement = "admin_inventory_stock_movements"
    transfer = "admin_inventory_dashboard"
    supplier = "admin_procurement_suppliers"
    purchase = "admin_procurement_purchase_invoices"
    payment = "admin_procurement_payments"
    finance = "admin_procurement_shared_financial_meaning"
    specs = []
    def add(handler, description, filters, output, docs, *, domain="inventory", required=(), returns=""):
        specs.append(ToolDefinition(id=handler.__name__, description=description, domain=domain,
            parameters=obj(filters, required=list(required)), output=ip_envelope(output), knowledge_ids=tuple(docs),
            authorize=partial(authorize_tool, handler.__name__), handler=handler, returns=returns))
    def record(handler, kind, filters, schema, docs, description, domain="inventory", required=(), returns=""):
        output = {**paged(schema)["properties"]}
        if kind == "movements":
            output["excluded_movement_types"] = array(TEXT)
        add(handler, description, {**filters, **PAGING, "sort": choice(IP_SORTS[kind], "Stable ordering with ID tie-breaker.")},
            output, docs, domain=domain, required=required, returns=returns)
    record(list_ingredients, "ingredients", IP_STOCK_FILTERS, IP_INGREDIENT_RECORD, [inv], "Current ingredient definitions and authorized branch quantities, thresholds, costs and values; no activity dates.",
        returns="Paginated definitions/status and current authorized branch quantity, unit, threshold, unit cost, value and warning status; shared definitions use branch stock, missing stock is unknown.")
    add(get_ingredient_details, "One current ingredient by ID or unambiguous name; current stock, cost, threshold and recipe relationship count.", IP_INGREDIENT,
        {"ingredient": IP_INGREDIENT_RECORD, "recipe_usage_count": INTEGER}, [inv],
        returns="One current ingredient definition, branch stock identifiers, quantity/unit, threshold, cost/value, status and recipe usage count; no historical stock reconstruction.")
    record(list_ingredient_stocks, "stocks", {**IP_STOCK_FILTERS,
        "stock_branch_ids": {"type": "array", "items": identifier("Branch filter; server verifies all branches against existing access."), "minItems": 1, "maxItems": 20, "uniqueItems": True}},
        IP_INGREDIENT_RECORD, [inv], "Current stock positions; default active branch. Multiple branch filters require existing all-branch access; shared definitions are represented once per branch.",
        returns="Paginated current positions per authorized branch with ingredient/unit, quantity, threshold, cost/value and stock status; shared definitions appear once per branch, with unknown missing positions.")
    record(list_ingredient_recipe_usages, "recipes", {**IP_INGREDIENT, "menu_item_id": identifier("Related menu item."), "menu_item_name": SEARCH},
        IP_RECIPE_RECORD, [inv], "Recipe requirements by ingredient or menu item; quantities are per recipe entry, not actual order consumption.",
        returns="Paginated ingredient/menu-item relationships with recipe quantity, stock unit and menu-item availability; requirements are per recipe entry, not actual consumption.")
    record(list_ingredient_purchase_history, "history", IP_PURCHASE_FILTERS, IP_LINE_RECORD, [inv, purchase], "Historical purchase invoice lines, original prices and supplierless purchases; defaults to non-draft history, explicit status can include drafts.",
        returns="Paginated historical invoice lines with invoice/date/status, supplier including supplierless, ingredient/unit, purchased quantity, original four-decimal price, line total and movement reference; default excludes drafts.")
    record(list_stock_movements, "movements", IP_MOVEMENT_FILTERS, IP_MOVEMENT_RECORD, [movement], "All eight signed movement types, event dates and order references; no default 30-day restriction.",
        returns="Paginated signed movement events with ingredient/unit, category, recorded cost, notes, order, actor and Kabul timestamp; includes all permitted types and explicitly flags excluded transfer categories.")
    add(get_stock_movement_details, "One authorized stock movement and its linked references.", {"movement_id": identifier("Movement ID.")}, {"movement": IP_MOVEMENT_RECORD}, [movement], required=["movement_id"],
        returns="One authorized movement with signed quantity/unit, category, recorded unit cost, notes, order/branch references, actor and event timestamp.")
    record(list_low_stock_ingredients, "low_stock", IP_STOCK_FILTERS, IP_INGREDIENT_RECORD, ["admin_inventory_low_stock_alerts"], "Current threshold warnings, including zero and legacy negative balances; low_stock selects positive quantities at or below threshold, out_of_stock selects exactly zero. No forecast.",
        returns="Paginated current threshold-warning positions, including zero stock and qualifying legacy negatives; quantities, units, thresholds, cost/value and active status; no forecast or reorder quantity.")
    record(list_stock_transfers, "transfers", IP_TRANSFER_FILTERS, IP_TRANSFER_RECORD, [transfer], "Transfer requests visible through an authorized endpoint, filtered by creation dates/status; pending requests have not moved stock.",
        returns="Paginated transfer requests with ingredient/quantity/unit, endpoints, status, creator/approver and creation/approval timestamps; pending requests are not completed stock movements.")
    add(get_stock_transfer_details, "One authorized transfer request with endpoints, actors and timestamps.", {"transfer_id": identifier("Transfer ID.")}, {"transfer": IP_TRANSFER_RECORD}, [transfer], required=["transfer_id"],
        returns="One authorized transfer request with ingredient/quantity/unit, source/destination, status, notes, actors and timestamps; no double-counted outgoing/incoming events.")
    record(list_stock_transfer_logs, "logs", {"transfer_id": identifier("Authorized parent transfer."), "action": SEARCH, **IP_DATES}, IP_LOG_RECORD, [transfer], "Parent-authorized transfer activity logs by action and Kabul event date.", required=["transfer_id"],
        returns="Paginated authorized parent-transfer audit events with action, message, actor and Kabul timestamp; log date is independent of transfer creation/approval.")
    record(list_suppliers, "suppliers", {**IP_SUPPLIER, "is_active": BOOLEAN}, IP_SUPPLIER_RECORD, [supplier, finance], "Supplier directory and complete all-history purchases/payments/current floored balances, independent of pagination.", "procurement",
        returns="Paginated supplier contacts/status and complete all-history recognized purchases, payment rows and current per-supplier floored balance; account totals are independent of pagination.")
    add(get_supplier_details, "One supplier by ID or unambiguous name, contact profile and all-history account/record counts.", IP_SUPPLIER,
        {"supplier": IP_SUPPLIER_RECORD, "invoice_totals": IP_INVOICE_TOTALS, "payment_count": INTEGER}, [supplier, finance], domain="procurement",
        returns="One supplier contact/status profile and current all-history purchase/payment/balance totals, invoice counts/financial totals including separate drafts, and payment count.")
    record(list_purchase_invoices, "invoices", IP_PURCHASE_FILTERS, IP_INVOICE_RECORD, [purchase, finance], "Invoice records by purchase date, supplier, ingredient, status and posting; Paid/Remaining are current all-date values, not period payments.", "procurement",
        returns="Paginated invoices including supplierless purchases and drafts, purchase/due dates, status/posting, total, stored paid and current all-date capped paid/remaining; not historical settlement snapshots.")
    attachment = obj({"id": INTEGER, "original_filename": TEXT, "content_type": TEXT, "file_size": INTEGER, "file_type": TEXT, "uploaded_at": TEXT, "uploaded_by": IP_ACTOR})
    add(get_purchase_invoice_details, "One invoice by ID or unambiguous stored number, historical lines, separately paginated all-date payments and attachment metadata; no file content or URLs.",
        {**IP_INVOICE, "page_size": PAGING["page_size"], **{key: PAGING["page"] for key in ("lines_page", "payments_page", "attachments_page")}},
        {"invoice": IP_INVOICE_RECORD, "lines": paged(IP_LINE_RECORD), "payments": paged(IP_PAYMENT_RECORD), "attachments": paged(attachment)}, [purchase, payment], domain="procurement",
        returns="Full invoice, historical prices/quantities/line totals, current paid/remaining and independently paginated lines, all-date payments and attachment metadata; no file contents or URLs.")
    record(list_purchase_invoice_lines, "lines", IP_PURCHASE_FILTERS, IP_LINE_RECORD, [purchase], "Individual purchase lines with original four-decimal prices, quantities and rounded charges; draft lines explicitly unrecognized.", "procurement",
        returns="Paginated individual purchase lines with invoice/date/status/recognized flag, ingredient/unit, quantity, original price, line total, supplier and permitted inventory movement reference.")
    record(list_supplier_payments, "payments", IP_PAYMENT_FILTERS, IP_PAYMENT_RECORD, [payment], "Individual payment rows using SupplierPayment.date and recorded method, independent of invoice purchase date.", "procurement",
        returns="Paginated payment rows with supplier/invoice references, payment date, amount/method, reference number, notes and actor; supplierless stored paid need not have payment rows.")
    add(get_supplier_ledger, "Reconstructed chronological supplier ledger: non-draft charges, payment credits, signed running balances and pre-range opening; current floored debt stays separate.",
        {**IP_SUPPLIER, **IP_DATES, **PAGING}, {"supplier": IP_SUPPLIER_RECORD, "ledger": obj({**paged(obj({"id": INTEGER, "event_date": TEXT,
            "entry_type": TEXT, "reference": TEXT, "debit": DECIMAL, "credit": DECIMAL, "signed_change": DECIMAL, "running_balance": DECIMAL}))["properties"],
            **{key: DECIMAL for key in ("opening_reconstructed", "invoice_debits", "payment_credits", "closing_reconstructed")}})}, [supplier, finance], domain="procurement",
        returns="Paginated chronological non-draft invoice debits/payment credits, signed changes/running balances, pre-range opening and closing reconstruction; separate current supplier profile/floored debt. Not an immutable snapshot.")
    add(get_inventory_summary, "Current inventory counts, active/inactive and stock warning statuses, valuation and separate unit totals; unknown shared branch stock remains unknown.", IP_STOCK_FILTERS, IP_INVENTORY_SUMMARY, [inv],
        returns="Current definition/active/inactive and stock-status counts, known-position valuation, completeness/population labels and separate unit/status quantity/threshold/value groups; inactive records included unless filtered.")
    add(get_ingredient_summary, "Complete ingredient profile: current branch stock/value and recipe count, separately dated historical purchase lines and signed movements by type, including order/production, corrections, waste and transfers. Purchases and their movements must never be added together.",
        {**IP_INGREDIENT, **IP_DATES, **IP_GROUPING}, {"current": IP_INGREDIENT_RECORD, "recipe_usage_count": INTEGER,
        "purchase_activity": obj({"line_count": INTEGER, "quantity": DECIMAL, "line_charges": DECIMAL}), "movement_activity": obj(ip_movement_output())}, [inv, movement, purchase],
        returns="Current ingredient stock/unit/threshold/cost/value/status and recipe count, separate period purchase quantities/line charges, and movement counts/net signed quantities by type, ingredient/unit and trend; flags excluded categories.")
    add(get_low_stock_summary, "Current warning counts/values and threshold comparisons by unit/status/activity; zero is out-of-stock, positive <= threshold is low, negative is separately identified. No reorder forecast.", IP_STOCK_FILTERS, IP_INVENTORY_SUMMARY, ["admin_inventory_low_stock_alerts"],
        returns="Current warning counts split into positive low, zero, legacy negative and active/inactive populations, valuation/completeness and unit/status quantity-versus-threshold groups; no purchase forecast.")
    add(get_stock_movements_summary, "All-category signed movement counts, positive increases/negative decreases, unit-separated groups and event trends; group pagination never limits totals.", {**IP_MOVEMENT_FILTERS, **IP_GROUPING}, ip_movement_output(), [movement],
        returns="Complete movement count, signed net/increase/decrease quantities by unit and type; paginated ingredient groups/rankings and event trends. Physical units stay separate; excluded categories are explicit.")
    add(get_consumption_summary, "Order versus production ingredient consumption and signed production adjustments/returns. net_recorded_usage is negative of net signed changes; waste, transfers and manual adjustments are excluded. Rank raw quantities only within matching units; event time is not order completion time.",
        {**IP_INGREDIENT, **IP_DATES, **IP_GROUPING, "source": choice(["order", "production"], "Consumption source; omitted includes both, with distinct categories.")}, ip_movement_output(True), [movement],
        returns="Order/production/production-adjustment counts and net recorded usage (negative of signed changes), increases/returns and decreases by ingredient/unit/type, ranked groups and event trends; excludes waste, manual adjustments and transfers.")
    add(get_waste_summary, "Net recorded waste = negative signed waste changes, preserving positive corrections and original units; gross decreases and increases separate. No historical monetary loss from current costs.",
        {**IP_INGREDIENT, **IP_DATES, **IP_GROUPING}, ip_movement_output(True), [movement],
        returns="Waste event count, net recorded waste (negative of signed changes), gross signed decreases and positive corrections, ingredient/unit rankings and trends; no historical monetary-loss estimate.")
    add(get_stock_transfers_summary, "Transfer request counts/statuses and endpoint/ingredient/unit groups; approved completed quantities separated from pending request quantities; creation-date scope, no movement double counting.",
        {**IP_TRANSFER_FILTERS, **IP_GROUPING}, {"transfer_count": INTEGER, "by_status": array(obj({"status": TEXT, "count": INTEGER})),
        "quantities": ip_group(("ingredient_id", "ingredient__name", "ingredient__unit", "status", "from_branch_id", "to_branch_id"), ("request_quantity", "approved_quantity", "pending_quantity"))}, [transfer],
        returns="Transfer request counts/statuses and paginated ingredient/unit/endpoint groups with approved completed quantities and separate pending request quantities; filtered by creation date, each transfer counted once.")
    add(get_suppliers_summary, "Supplier counts, all-history current balances and rankings; separate period purchases/payments and supplierless activity. Exposes per-supplier floored versus aggregate net-first versus per-invoice balances.",
        {**IP_SUPPLIER, "is_active": BOOLEAN, **IP_DATES, **IP_GROUPING}, {**IP_SUPPLIERS_SUMMARY, "supplierless_activity": IP_INVOICE_TOTALS}, [supplier, finance], domain="procurement",
        returns="Supplier counts/current all-history purchases/payments, per-supplier floored versus aggregate net-first debt and invoice remaining; supplier rankings, separate period purchase/payment breakdowns/trends and supplierless activity.")
    add(get_supplier_summary, "Complete supplier by ID or unambiguous name: contact/current debt and all-history totals, separate period invoice charges/drafts/statuses, ingredient purchases, payment methods and trends.",
        {**IP_SUPPLIER, **IP_DATES, **IP_GROUPING}, {"supplier": IP_SUPPLIER_RECORD, **IP_SUPPLIERS_SUMMARY}, [supplier, purchase, payment, finance], domain="procurement",
        returns="One supplier profile and current all-history account; separate period invoice/unpaid counts, recognized charges/drafts/statuses, ingredient quantities/values, payments/methods and purchase/payment trends.")
    add(get_purchase_invoices_summary, "Purchase-date invoice cohorts, statuses/drafts, recognized charges and current all-date settlement; ingredient line analysis remains separate from whole matching invoice balances, without line join multiplication.",
        {**IP_PURCHASE_FILTERS, **IP_GROUPING}, IP_PURCHASE_SUMMARY, [purchase, finance], domain="procurement",
        returns="Complete matching invoice-cohort counts/statuses, drafts/recognized charges and current all-date paid/remaining; supplier/trend groups and separately filtered ingredient line quantities/charges. Line amounts are not whole-invoice balances.")
    add(get_supplier_payments_summary, "Payment-date row counts/amounts by method, supplier, invoice and chronological trend; counts payments rather than cumulative invoice paid values.",
        {**IP_PAYMENT_FILTERS, **IP_GROUPING}, IP_PAYMENTS_SUMMARY, [payment, finance], domain="procurement",
        returns="Complete payment-row count/amount, method totals and paginated supplier/invoice groups and payment-date trends; counts individual payments, not cumulative invoice paid values.")
    add(get_procurement_summary, "Procurement overview: period purchases/drafts/invoice counts, payment rows/trends, supplierless activity, and separate all-history current supplier liabilities/counts. Payments are not additional expense; stock valuation is obtained from inventory tools.",
        {**IP_DATES, **IP_GROUPING}, {"current_supplier_accounts": IP_CURRENT_SUPPLIERS, "purchase_activity": obj(IP_PURCHASE_SUMMARY),
        "payment_activity": obj(IP_PAYMENTS_SUMMARY), "supplierless_activity": IP_INVOICE_TOTALS, "current_supplierless_invoices": IP_INVOICE_TOTALS}, [purchase, payment, finance], domain="procurement",
        returns="Period recognized charges, separate drafts/invoice counts, payment rows/totals and purchase/payment trends with supplier/ingredient groups; separate current all-history supplier accounts/payables and supplierless activity/current invoices. Payments are not extra expense.")
    return tuple(specs)


# Menu, kitchen, production, feedback and sales remain in the authoritative file.
# All data access and aggregation live in menu.selectors/reports.selectors.
def mp_nullable(schema):
    return {**schema, "type": [schema["type"], "null"]}


MP_REF = obj({"id": INTEGER, "name": TEXT, "name_dari": OPTIONAL_TEXT, "name_pashto": OPTIONAL_TEXT})
MP_PRODUCT_REF = obj({**MP_REF["properties"], "product_type": choice(["dish", "platter"], "Independently sold product type.")})
MP_PRODUCT = obj({**MP_PRODUCT_REF["properties"], "description": OPTIONAL_TEXT,
    "description_dari": OPTIONAL_TEXT, "description_pashto": OPTIONAL_TEXT, "price": DECIMAL,
    "category": mp_nullable(MP_REF), "assigned_station": mp_nullable(MP_REF), "effective_station": mp_nullable(MP_REF),
    "uses_fallback_routing": BOOLEAN, "routing_warning": OPTIONAL_TEXT, "manual_available": BOOLEAN,
    "stock_available": BOOLEAN, "selling_available": BOOLEAN, "availability_reason": TEXT,
    "uses_daily_production": BOOLEAN, "prepared_remaining": OPTIONAL_ID, "component_count": INTEGER,
    "configuration_scope": TEXT, "display_order": INTEGER, "warnings": array(TEXT)})
MP_RECIPE = obj({"id": INTEGER, "menu_item": MP_REF, "ingredient": MP_REF, "unit": TEXT,
    "quantity_required": DECIMAL, "current_unit_cost": NULL_DECIMAL, "estimated_cost_contribution": NULL_DECIMAL,
    "current_quantity_available": NULL_DECIMAL, "one_portion_shortage": NULL_DECIMAL, "cost_information_accessible": BOOLEAN})
MP_COMPONENT = obj({"id": INTEGER, "platter": MP_REF, "menu_item": MP_REF, "quantity": DECIMAL,
    "dish_selling_price": DECIMAL, "estimated_cost_contribution": NULL_DECIMAL, "cost_complete": BOOLEAN})
MP_COST = obj({"selling_price": DECIMAL, "estimated_unit_cost": NULL_DECIMAL, "estimated_unit_profit": NULL_DECIMAL,
    "estimated_margin_percent": NULL_DECIMAL, "cost_complete": BOOLEAN, "warnings": array(TEXT)})
MP_COST_ITEM = obj({"product": MP_PRODUCT_REF, "cost": MP_COST})
MP_PROFILE = obj({"product": MP_PRODUCT, "cost": MP_COST, "recipes_accessible": BOOLEAN,
    "recipes": paged(MP_RECIPE), "components": paged(MP_COMPONENT), "containing_platters": paged(MP_REF),
    "ingredient_shortages": paged(MP_RECIPE), "unavailable_components": paged(MP_PRODUCT)})
MP_COUNTS = obj({key: INTEGER for key in ("dish_count", "platter_count", "product_count", "available_count",
    "manually_hidden_count", "stock_unavailable_count", "production_sold_out_count", "other_unavailable_count", "production_tracked_dish_count")})
MP_CATEGORY = obj({**MP_REF["properties"], "description": OPTIONAL_TEXT, "rank": OPTIONAL_ID,
    "configuration_scope": TEXT, "dish_count": INTEGER, "platter_count": INTEGER, "product_count": INTEGER,
    "available_count": INTEGER, "manually_hidden_count": INTEGER})
MP_CATEGORY_GROUP = obj({"category": mp_nullable(MP_REF), "counts": MP_COUNTS,
    "minimum_price": NULL_DECIMAL, "maximum_price": NULL_DECIMAL, "costs_accessible": BOOLEAN,
    "complete_cost_count": OPTIONAL_ID, "incomplete_cost_count": OPTIONAL_ID,
    "highest_estimated_unit_profit": mp_nullable(MP_COST_ITEM), "lowest_estimated_unit_profit": mp_nullable(MP_COST_ITEM),
    "highest_price_product": mp_nullable(MP_PRODUCT_REF), "lowest_price_product": mp_nullable(MP_PRODUCT_REF),
    "highest_estimated_margin_product": mp_nullable(MP_COST_ITEM), "lowest_estimated_margin_product": mp_nullable(MP_COST_ITEM)})
MP_STATION = obj({**MP_REF["properties"], "description": OPTIONAL_TEXT, "is_default": BOOLEAN,
    "is_active": BOOLEAN, "configuration_scope": TEXT, "assigned_dish_count": INTEGER,
    "assigned_platter_count": INTEGER, "effective_product_count": INTEGER, "fallback_product_count": INTEGER})
MP_PRODUCTION = obj({"menu_item": MP_REF, "production_id": OPTIONAL_ID, "quantity_produced": OPTIONAL_ID,
    "quantity_remaining": OPTIONAL_ID, "net_prepared_consumption": OPTIONAL_ID, "status": TEXT,
    "created_at": OPTIONAL_TEXT, "updated_at": OPTIONAL_TEXT, "notes": OPTIONAL_TEXT,
    "created_by": mp_nullable(obj({"id": INTEGER, "name": TEXT}))})
MP_PROFILE["properties"].update({"production_accessible": BOOLEAN, "current_production": mp_nullable(MP_PRODUCTION)})
MP_PROFILE["required"].extend(["production_accessible", "current_production"])
MP_REVIEW = obj({"id": INTEGER, "rating": INTEGER, "comment": OPTIONAL_TEXT, "responded": BOOLEAN,
    "response": OPTIONAL_TEXT, "created_at": TEXT, "responded_at": OPTIONAL_TEXT,
    "menu_item": mp_nullable(MP_REF), "delivery_id": OPTIONAL_ID, "target_type": TEXT})
MP_SALES_ROW = obj({"product": MP_PRODUCT_REF, "current_category": mp_nullable(MP_REF),
    "current_catalogue_price": NULL_DECIMAL, "units_sold": INTEGER, "qualifying_order_count": INTEGER,
    "gross_sales": AMOUNT, "attributed_discount": AMOUNT, "net_revenue": AMOUNT,
    "average_realized_price": AMOUNT, "cancelled_units": INTEGER, "revenue_share_percent": AMOUNT})
MP_SALES_METRICS = obj({"distinct_selling_products": INTEGER, "matched_product_count": INTEGER,
    "units_sold": INTEGER, "qualifying_order_count": INTEGER, "gross_sales": AMOUNT, "attributed_discount": AMOUNT,
    "net_revenue": AMOUNT, "average_realized_price": AMOUNT, "average_revenue_per_selling_product": AMOUNT, "cancelled_units": INTEGER})
MP_SALES_QUALITY = obj({"legacy_current_price_fallback_line_count": INTEGER, "legacy_current_price_fallback_units": INTEGER,
    "invalid_percentage_line_count": INTEGER, "malformed_target_line_count_excluded_in_period": INTEGER,
    "inaccessible_target_line_count_excluded_in_period": INTEGER, "retained_line_scope_complete": BOOLEAN})
MP_SALES_CATEGORY = obj({"current_category": mp_nullable(MP_REF), "totals": MP_SALES_METRICS,
    "revenue_share_percent": AMOUNT, "top_products": array(MP_SALES_ROW), "bottom_products": array(MP_SALES_ROW)})
MP_TREND_ROW = obj({"period": TEXT, "units_sold": INTEGER, "gross_sales": AMOUNT, "attributed_discount": AMOUNT, "net_revenue": AMOUNT})
MP_SALES_TREND = obj({"group_by": TEXT, **paged(MP_TREND_ROW)["properties"],
    "rounding_reconciliation_difference": obj({"gross_sales": AMOUNT, "attributed_discount": AMOUNT, "net_revenue": AMOUNT})})
MP_SALES_SUMMARY = {"totals": MP_SALES_METRICS, "data_quality": MP_SALES_QUALITY,
    "top_products": array(MP_SALES_ROW), "bottom_products": array(MP_SALES_ROW),
    "by_product_type": array(obj({"product_type": TEXT, "totals": MP_SALES_METRICS})),
    "categories": paged(MP_SALES_CATEGORY), "trends": MP_SALES_TREND}
MP_PAGING = {"page": {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1},
    "page_size": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}}
MP_CHILD_PAGES = {key: {"type": "integer", "minimum": 1, "maximum": 10000} for key in
    ("recipes_page", "components_page", "platters_page", "problems_page")}
MP_DISH = {"menu_item_id": identifier("Dish ID; never a platter ID."), "menu_item_name": {**SEARCH, "description": "Dish name in English, Dari or Pashto; details require an unambiguous name."}}
MP_PLATTER = {"platter_id": identifier("Platter ID; never a dish ID."), "platter_name": {**SEARCH, "description": "Platter name in English, Dari or Pashto; details require an unambiguous name."}}
MP_CATEGORY_FILTER = {"category_id": identifier("Authorized current category ID."), "category_name": SEARCH}
MP_STATION_FILTER = {"station_id": identifier("Assigned station ID; effective fallback routing is returned separately."), "station_name": SEARCH}
MP_PRODUCT_FILTER = {"product_id": identifier("Product ID; specify product_type to distinguish overlapping dish/platter IDs."), "product_name": SEARCH}
MP_TYPE = {"product_type": choice(["dish", "platter"], "Independently sold product, not expanded components.")}
MP_FILTERS = {**MP_PRODUCT_FILTER, **MP_CATEGORY_FILTER, **MP_STATION_FILTER, **MP_TYPE, "search": SEARCH,
    "manual_available": BOOLEAN, "stock_available": BOOLEAN, "selling_available": BOOLEAN,
    "price_min": {"type": "string", "pattern": r"^\d+(?:\.\d{1,5})?$"},
    "price_max": {"type": "string", "pattern": r"^\d+(?:\.\d{1,5})?$"}}
MP_PRODUCT_SORT = choice(["name", "-name", "id", "-id", "price", "-price"], "Stable current catalogue ordering, not sales ranking.")
MP_PRODUCTS = {"products": {"type": "array", "minItems": 1, "maxItems": 5,
    "items": obj({**MP_TYPE, **MP_PRODUCT_FILTER}, required=["product_type"]),
    "description": "At most five products. Each needs product_type and product_id or an unambiguous product_name."}}
MP_REVIEW_FILTERS = {**MP_DISH, **IP_DATES, "review_id": identifier("Authorized review ID."),
    "delivery_id": identifier("Linked order ID in the active branch; does not imply successful delivery."),
    "rating": {"type": "integer", "minimum": 1, "maximum": 5}, "responded": BOOLEAN,
    "target_type": choice(["dish", "order", "both", "general"], "Actual review links; there is no direct platter review target.")}
MP_SALES_FILTERS = {**MP_PRODUCT_FILTER, **MP_CATEGORY_FILTER, **MP_TYPE, "search": SEARCH, **IP_DATES,
    "category_ids": {"type": "array", "items": identifier("Authorized category ID."), "minItems": 1, "maxItems": 20, "uniqueItems": True},
    "include_zero_sales": {"type": "boolean", "default": False},
    "sort": choice(["name", "-name", "units_sold", "-units_sold", "net_revenue", "-net_revenue",
        "gross_sales", "-gross_sales", "qualifying_order_count", "-qualifying_order_count", "average_realized_price", "-average_realized_price"], "Sort aggregated selling products; totals always use the full filtered population.")}
MP_SALES_GROUPING = {"group_by": choice(["day", "week", "month"], "Kabul order-creation periods; weeks start Monday."),
    "trends_page": {"type": "integer", "minimum": 1, "maximum": 10000},
    "limit": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3}}


def mp_envelope(fields):
    return obj({"scope": {"const": "trusted_active_branch"},
        "configuration_scope": {"const": "active_branch_and_restaurant_wide"}, "currency": {"const": "AFN"},
        "as_of": TEXT, "timezone": {"const": "Asia/Kabul"}, "basis": TEXT,
        "period": obj({"from": OPTIONAL_TEXT, "to": OPTIONAL_TEXT}), "limitations": array(TEXT), **fields})


def _menu_handler(identity, method, argument=None, *, sales=False):
    """A server-owned dispatch table, never a method or query supplied by the AI."""
    def handler(context, parameters):
        context.check_deadline()
        queries = (MenuSalesQueries if sales else MenuQueries)(principal=context.principal,
            operation=identity, parameters=parameters)
        result = getattr(queries, method)(argument) if argument is not None else getattr(queries, method)()
        context.check_deadline()
        return menu_json_values(result)
    handler.__name__ = identity
    handler.selector_name = (MenuSalesQueries if sales else MenuQueries).__name__
    return business_tool(handler)


def menu_definitions():
    menu, station = "admin_restaurant_menu", "admin_restaurant_kitchen_stations"
    production, feedback = "admin_operations_daily_productions", "admin_administration_feedbacks"
    sales_docs = ("admin_reports_menu_scope_cards", "admin_reports_menu_tables_charts_export")
    specs = []
    def add(identity, method, filters, output, docs, description, returns, *, domain="restaurant", required=(), argument=None, sales=False):
        specs.append(ToolDefinition(id=identity, description=description, domain=domain,
            parameters=obj(filters, required=list(required)), output=mp_envelope(output), knowledge_ids=tuple(docs),
            authorize=partial(authorize_tool, identity), handler=_menu_handler(identity, method, argument, sales=sales), returns=returns))
    def records(identity, method, filters, record, docs, description, returns, *, domain="restaurant", argument=None, sales=False, extra=None):
        add(identity, method, {**filters, **MP_PAGING}, {**paged(record)["properties"], **(extra or {})}, docs,
            description, returns, domain=domain, argument=argument, sales=sales)
    records("list_menu_categories", "list_categories", {**MP_CATEGORY_FILTER, "search": SEARCH,
        "rank": {"type": "integer", "minimum": 0}, "sort": choice(["id", "-id", "name", "-name", "rank", "-rank"], "Catalogue category ordering.")}, MP_CATEGORY, [menu],
        "List authorized shared/branch categories with multilingual names, rank and complete current dish/platter counts; not sales.",
        "Paginated category configuration with multilingual names, description/rank, shared/branch scope and full associated dish/platter/available/hidden counts.")
    add("get_menu_category_details", "category_details", {**MP_CATEGORY_FILTER, **MP_PAGING},
        {"category": MP_CATEGORY, "products": paged(MP_PRODUCT)}, [menu],
        "One category by ID or unambiguous multilingual name; child products are paginated.",
        "Category identity, description/rank, complete dish/platter and availability totals, plus a bounded page of current child products and routing/prices.")
    records("list_menu_items", "list_products", {**MP_FILTERS, **MP_DISH, **IP_INGREDIENT,
        "uses_daily_production": BOOLEAN, "has_recipe": BOOLEAN, "sort": MP_PRODUCT_SORT}, MP_PRODUCT, [menu],
        "List dishes only; current price, category/station and effective selling/stock/manual/production availability. Recipe filters require recipe access.",
        "Paginated ordinary dishes with multilingual descriptions, current price, category, assigned/effective station, availability flags/reason and current prepared portions; no platters.", argument="dish")
    menu_item_profile_descriptions = {
        "get_menu_item_details": "Compatibility alias for get_menu_item_summary: the same complete current one-dish profile by ID or unambiguous name; not sales.",
        "get_menu_item_summary": "Primary tool for one complete current dish profile by ID or unambiguous name: configuration, availability, recipe and cost; not sales.",
    }
    menu_item_profile_returns = {
        "get_menu_item_details": "The same authorized current dish profile as get_menu_item_summary: configuration/routing, availability/prepared portions, batch metadata, recipe/shortages, cost estimates and containing platters; child pages are bounded.",
        "get_menu_item_summary": "Complete authorized current dish configuration/routing, availability/prepared portions, batch metadata, recipe/shortages, estimated cost/profit/margin and containing platters; child pages are bounded.",
    }
    for identity in ("get_menu_item_details", "get_menu_item_summary"):
        add(identity, "profile", {**MP_DISH, **MP_PAGING, **MP_CHILD_PAGES}, {"profile": MP_PROFILE}, [menu, station],
            menu_item_profile_descriptions[identity], menu_item_profile_returns[identity], argument="dish")
    records("list_platters", "list_products", {**MP_FILTERS, **MP_PLATTER, "sort": MP_PRODUCT_SORT}, MP_PRODUCT, [menu],
        "List independently sellable platters with their own price, category/station, availability and component count.",
        "Paginated platter catalogue records with multilingual descriptions, current own selling price/station, stored effective availability and component dish count; components are not separate sales.", argument="platter")
    platter_profile_descriptions = {
        "get_platter_details": "Compatibility alias for get_platter_summary: the same complete current one-platter profile by ID or unambiguous name; not sales.",
        "get_platter_summary": "Primary tool for one complete current platter profile by ID or unambiguous name: configuration, components, availability and cost; not sales.",
    }
    platter_profile_returns = {
        "get_platter_details": "The same authorized current platter profile as get_platter_summary: own price/routing, exact component quantities, cost/profit/margin estimates, availability and unavailable components; child pages are bounded.",
        "get_platter_summary": "Complete authorized current platter price/routing, exact component quantities, estimated cost/profit/margin, availability and unavailable components; child pages are bounded and costing limitations explicit.",
    }
    for identity in ("get_platter_details", "get_platter_summary"):
        add(identity, "profile", {**MP_PLATTER, **MP_PAGING, **MP_CHILD_PAGES}, {"profile": MP_PROFILE}, [menu, station],
            platter_profile_descriptions[identity], platter_profile_returns[identity], argument="platter")
    records("list_menu_item_recipes", "list_recipes", {**MP_DISH, **IP_INGREDIENT, **MP_CATEGORY_FILTER}, MP_RECIPE, [menu, "admin_inventory_ingredients"],
        "Current per-portion MenuItemIngredient relationships; supports reverse ingredient lookup, not actual consumption.",
        "Paginated dish/ingredient recipe references, stock unit and exact requirement; authorized effective current unit cost, contribution, quantity and one-portion shortage; no activity history.")
    records("list_platter_components", "list_components", {**MP_PLATTER, **MP_DISH}, MP_COMPONENT, [menu],
        "Current PlatterItem relationships, including fractional quantities; reverse lookup of platters containing a dish.",
        "Paginated platter/component dish references, exact fractional quantities and dish selling price; authorized estimated component cost and completeness; no inferred component sales.")
    station_filters = {**MP_STATION_FILTER, "search": SEARCH, "is_active": BOOLEAN, "is_default": BOOLEAN,
        "sort": choice(["id", "-id", "name", "-name"], "Stable station configuration ordering.")}
    records("list_kitchen_stations", "list_stations", station_filters, MP_STATION, [station],
        "Configured branch/shared stations and assigned dish/platter counts; active/default are configuration, not workload.",
        "Paginated multilingual station configuration/status, shared/branch scope, assigned dish/platter counts and effective/fallback product counts; not preparation activity.")
    add("get_kitchen_station_details", "station_details", {**MP_STATION_FILTER, **MP_PAGING,
        "routed_page": {"type": "integer", "minimum": 1, "maximum": 10000}},
        {"station": MP_STATION, "assigned_products": paged(MP_PRODUCT), "effectively_routed_products": paged(MP_PRODUCT), "staff_assignments_included": BOOLEAN,
         "current_user_assignment_filter": obj({"mode": TEXT, "matches_this_station": BOOLEAN})}, [station],
        "One station by ID/unambiguous name; uses actual branch-first/default routing and bounded assigned/effective products.",
        "Full station configuration, assigned/effective/fallback counts, paginated products and the current user's assignment filter; actual active branch default precedes shared default; no full staff roster.")
    for identity, method, docs, description, returns in (
        ("get_menu_availability", "availability", [menu, production], "Check up to five selected dishes/platters using current application availability; no arbitrary-quantity guarantee.",
         "Selected current product profiles with manual/stock/prepared flags, availability reasons, authorized shortages and component problems; stored flags are not rewritten or promised for multiplied order quantities."),
        ("get_menu_cost_estimates", "cost_estimates", [menu], "Current recipe/component estimates for up to five selected dishes/platters; costs are not realized financial profit.",
         "Current selling price, recipe/component cost, estimated unit profit/margin and paginated breakdowns; completeness/access warnings; excludes labour, overhead, discounts and historical costs."),
    ):
        add(identity, method, {**MP_PRODUCTS, **MP_PAGING, **MP_CHILD_PAGES}, {"results": array(MP_PROFILE)}, docs,
            description, returns, required=["products"])
    add("get_menu_catalog_summary", "catalog_summary", {**MP_FILTERS, **MP_PAGING},
        {"counts": MP_COUNTS, "category_count": INTEGER, "uncategorized_or_inaccessible_category_count": INTEGER,
         "ui_unfiltered_category_catalogue_counts": MP_COUNTS, "categories": paged(MP_CATEGORY_GROUP), "population": TEXT}, [menu],
        "Complete current catalogue snapshot; distinguish all authorized products from the UI's unfiltered category-only catalogue counts.",
        "Full filtered dish/platter/availability/production counts including uncategorized products, separate unfiltered UI category-catalogue counts and paginated category groups; never sales counts.")
    add("get_menu_category_summary", "category_summary", {**MP_CATEGORY_FILTER, **MP_PAGING},
        {"counts": MP_COUNTS, "categories": paged(MP_CATEGORY_GROUP)}, [menu],
        "Current one/all category profiles: product counts, availability, prices and authorized cost/margin extremes; no date filters.",
        "Complete filtered category catalogue counts, price ranges and high/low price products, accessible complete/incomplete costing counts and highest/lowest estimated unit-profit and margin products; group pages do not limit totals.")
    add("get_kitchen_station_summary", "station_summary", {**station_filters, **MP_PAGING},
        {"station_count": INTEGER, "active_count": INTEGER, "inactive_count": INTEGER, "default_count": INTEGER,
         "custom_count": INTEGER, "fallback_product_count": INTEGER, "unresolved_routing_count": INTEGER, "stations": paged(MP_STATION)}, [station],
        "Current configured stations, assigned products and effective fallback routing; no inferred preparation speed or workload.",
        "Full station active/inactive/default/custom counts and paginated per-station assigned/effective dish/platter data; catalogue fallback and unresolved routing counts are configuration warnings.")
    add("get_menu_availability_summary", "availability_summary", {**MP_FILTERS, **MP_PAGING},
        {"counts": MP_COUNTS, "categories": paged(MP_CATEGORY_GROUP), "by_product_type": array(obj({"product_type": TEXT, "counts": MP_COUNTS}))}, [menu, production],
        "Current availability totals with non-overlapping manual/production/stock/other reason precedence, not historical stock or sales.",
        "Full current filtered available/hidden/stock-unavailable/production-sold-out/other counts, split dishes/platters and paginated categories; no double-counting reason categories.")
    add("get_menu_cost_summary", "cost_summary", {**MP_FILTERS, **MP_PAGING,
        "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5}},
        {"product_count": INTEGER, "complete_cost_count": INTEGER, "incomplete_cost_count": INTEGER,
         "minimum_selling_price": NULL_DECIMAL, "maximum_selling_price": NULL_DECIMAL, "average_complete_unit_cost": NULL_DECIMAL,
         "minimum_complete_unit_cost": NULL_DECIMAL, "maximum_complete_unit_cost": NULL_DECIMAL,
         "highest_unit_profit": array(MP_COST_ITEM), "lowest_unit_profit": array(MP_COST_ITEM),
         "highest_margin_percent": array(MP_COST_ITEM), "lowest_margin_percent": array(MP_COST_ITEM), "incomplete_products": paged(MP_COST_ITEM)}, [menu],
        "Rank complete current recipe/component estimates by unit profit or margin; incomplete recipes are flagged and excluded from rankings.",
        "Full filtered complete/incomplete costing counts and price/cost ranges; separate highest/lowest unit-profit and percentage-margin rankings, plus incomplete-product pages; no summed business profit.")
    coverage_row = obj({"menu_item": MP_REF, "ingredient_count": INTEGER, "has_recipe": BOOLEAN,
        "accessible_ingredient_count": INTEGER, "recipe_references_complete": BOOLEAN,
        "uses_daily_production": BOOLEAN, "cost_complete": {"type": ["boolean", "null"]}})
    add("get_recipe_coverage_summary", "recipe_coverage", {**MP_DISH, **MP_CATEGORY_FILTER, **MP_STATION_FILTER,
        "uses_daily_production": BOOLEAN, "has_recipe": BOOLEAN, **MP_PAGING},
        {"dish_count": INTEGER, "with_recipe_count": INTEGER, "without_recipe_count": INTEGER,
         "production_tracked_without_recipe_count": INTEGER, "distinct_configured_ingredient_count": INTEGER,
         "dishes_with_inaccessible_recipe_references": INTEGER,
         "incomplete_cost_count": OPTIONAL_ID, "dishes": paged(coverage_row)}, [menu, "admin_inventory_ingredients"],
        "Current recipe configuration coverage, missing recipes and production-tracked dishes without recipes; not consumption.",
        "Complete dish/recipe coverage counts, distinct configured ingredients, production-tracked missing recipes, accessible incomplete-cost counts and paginated per-dish ingredient coverage.")
    production_filters = {**MP_DISH, **MP_CATEGORY_FILTER,
        "production_status": choice(["remaining", "sold_out", "no_batch"], "Current batch state, not a historical day.")}
    records("list_production_batches", "production_list", production_filters, MP_PRODUCTION, [production],
        "Current branch production state per tracked dish, including optional explicit no-batch rows; no historical date filters.",
        "Paginated tracked dishes with current batch ID or no batch, produced/remaining/net-consumed portions, status, timestamps and notes; creator identity requires independent staff-read access.", domain="operations")
    add("get_production_details", "production_details", {**MP_DISH, "production_id": identifier("Current authorized production batch ID; alternatively use a dish ID/name.")},
        {"production": MP_PRODUCTION}, [production],
        "One current batch by ID or unambiguous dish; explicit no-batch or not-tracked state, not a permanent daily ledger.",
        "Current dish/batch quantities, remaining and net prepared consumption, sold-out/no-batch/not-tracked status, timestamps/notes and authorized actor; quantities do not prove paid sales or waste.", domain="operations")
    add("get_production_summary", "production_summary", {**production_filters, **MP_PAGING},
        {"tracked_dish_count": INTEGER, "with_positive_balance_count": INTEGER, "sold_out_count": INTEGER,
         "without_batch_count": INTEGER, "needing_production_count": INTEGER, "recorded_produced_portions": INTEGER,
         "recorded_remaining_portions": INTEGER, "net_prepared_consumption": INTEGER, "dishes": paged(MP_PRODUCTION)}, [production],
        "Full current prepared-production totals across tracked dishes; no midnight reset and no historical sales reconstruction.",
        "Full tracked/positive/sold-out/no-batch/needing-production counts, produced and remaining portions, net prepared consumption and paginated dishes; counts cover all filtered rows.", domain="operations")
    records("list_customer_reviews", "review_list", {**MP_REVIEW_FILTERS,
        "sort": choice(["id", "-id", "rating", "-rating", "created_at", "-created_at"], "Review creation/rating ordering.")}, MP_REVIEW, [feedback],
        "Authorized review opinions by dish/order/general links, rating, response and inclusive Kabul creation dates; no customer identity/contact information.",
        "Paginated review IDs, ratings, comments, response text/status/timestamps and actual dish/order/general/both targets; customer names, account IDs, phone and addresses are omitted.", domain="administration")
    review_group = obj({"menu_item": MP_REF, "review_count": INTEGER, "average_rating": DECIMAL})
    review_trend = obj({"period": TEXT, "review_count": INTEGER, "average_rating": DECIMAL})
    add("get_customer_reviews_summary", "review_summary", {**MP_REVIEW_FILTERS, **MP_PAGING,
        "group_by": choice(["day", "month"], "Review creation periods in Kabul, not response dates."),
        "trends_page": {"type": "integer", "minimum": 1, "maximum": 10000}},
        {"review_count": INTEGER, "average_rating": NULL_DECIMAL, "rating_distribution": array(obj({"rating": INTEGER, "count": INTEGER})),
         "responded_count": INTEGER, "unresponded_count": INTEGER, "low_rating_count": INTEGER, "high_rating_count": INTEGER,
         "target_counts": obj({key: INTEGER for key in ("dish", "order", "both", "general")}),
         "dishes": paged(review_group), "trends": obj({"group_by": TEXT, **paged(review_trend)["properties"]})}, [feedback],
        "Full authorized review count/average/distribution, response counts and dish/creation-date trends; opinions are not purchases or resolved complaints.",
        "Complete matching count/average, all five rating buckets, low/high ratings, responded/unresponded and actual target counts, paginated dish averages and Kabul creation trends; no customer identities.", domain="administration")
    records("list_menu_product_sales", "sales_list", MP_SALES_FILTERS, MP_SALES_ROW, sales_docs,
        "Actual retained dish/platter sales under the Finance Menu Items definition, by optional inclusive Kabul order-creation dates; default positive-selling products.",
        "Paginated selling-product units, distinct orders, snapshot-price gross, attributed discount, net revenue, realized average, cancelled units and current category; independent full-population totals and fallback warnings.",
        domain="finance", sales=True, extra={"totals": MP_SALES_METRICS, "data_quality": MP_SALES_QUALITY})
    add("get_menu_sales_summary", "sales_summary", {**MP_SALES_FILTERS, **MP_PAGING, **MP_SALES_GROUPING}, MP_SALES_SUMMARY, sales_docs,
        "Full actual menu sales analytics, rankings, dish/platter comparisons, current-category contributions and Kabul trends; not estimated unit margin.",
        "Complete filtered units, distinct products/orders, gross/discount/net and averages; top/bottom products, separate dish/platter totals, paginated categories/trends and disclosed legacy-price/rounding limitations.", domain="finance", sales=True)
    add("get_menu_product_sales_summary", "product_sales_summary", {**MP_SALES_FILTERS, **MP_PAGING, **MP_SALES_GROUPING},
        {**MP_SALES_SUMMARY, "product": MP_PRODUCT_REF, "current_catalogue_price": DECIMAL}, sales_docs,
        "One dish/platter's actual sales by product_type and ID/unambiguous name; current price is separate from realized historical price.",
        "Verified product identity/current catalogue price plus complete units/orders/gross/discount/net, realized average, trends and fallback counts; a valid never-sold product returns zero activity.",
        domain="finance", sales=True, required=["product_type"])
    add("get_menu_category_sales_summary", "category_sales_summary", {**MP_SALES_FILTERS, **MP_PAGING, **MP_SALES_GROUPING},
        {"totals": MP_SALES_METRICS, "data_quality": MP_SALES_QUALITY, "categories": paged(MP_SALES_CATEGORY), "trends": MP_SALES_TREND}, sales_docs,
        "Actual sales grouped by products' current categories, optionally one/multiple authorized categories; no historical category snapshot exists.",
        "Full filtered sales totals and paginated current-category distinct products/units/orders/gross/discount/net, contribution percentages and top/bottom products, plus Kabul trends; revenue shares are not profit shares.", domain="finance", sales=True)
    return tuple(specs)


# Orders contracts stay in the single authoritative registry. Query methods are
# fixed server-owned names, never supplied by model input.
OS_REF = obj({"id": INTEGER, "label": TEXT})
OS_ACTOR = mp_nullable(obj({"id": INTEGER, "name": TEXT}))
OS_PRODUCT = obj({"id": INTEGER, "label": TEXT, "product_type": choice(["dish", "platter"], "Sold product type.")})
OS_CHARGES = obj({key: DECIMAL for key in ("item_subtotal", "reservation_charge", "delivery_charge", "before_discount",
    "discount_percent", "calculated_discount", "stored_discount_amount_ignored", "calculated_total")})
OS_ORDER = obj({"order": OS_REF, "order_type": TEXT, "status": TEXT, "created_at": TEXT, "updated_at": TEXT,
    "customer_display_name": TEXT, "table": mp_nullable(OS_REF), "reservation": mp_nullable(OS_REF),
    "created_by": OS_ACTOR, "received_by": OS_ACTOR, "delivery_staff": OS_ACTOR,
    **{key: INTEGER for key in ("non_cancelled_line_count", "non_cancelled_quantity", "all_line_count", "all_quantity", "legacy_price_fallback_line_count")},
    "charges": OS_CHARGES, "paid_at": OPTIONAL_TEXT, "bill_printed": BOOLEAN, "preparation_start": OPTIONAL_TEXT,
    "preparation_end": OPTIONAL_TEXT, "preparation_minutes": NULL_DECIMAL, "displayed_balance_after_reservation_prepayment": DECIMAL})
OS_LINE = obj({"id": INTEGER, "order": OS_REF, "order_status": TEXT, "product": OS_PRODUCT, "quantity": INTEGER,
    "price_at_order": NULL_DECIMAL, "effective_unit_price": DECIMAL, "legacy_price_fallback": BOOLEAN, "gross_line_value": DECIMAL,
    "status": TEXT, "added_by": OS_ACTOR, "cancelled_by": OS_ACTOR,
    **{key: OPTIONAL_TEXT for key in ("approved_at", "started_at", "ready_at", "cancelled_at")},
    "station": mp_nullable(OS_REF), "printed_to_kitchen": BOOLEAN, "is_new": BOOLEAN, "description": OPTIONAL_TEXT})
OS_TOTALS = obj({**{key: INTEGER for key in ("order_count", "successful_order_count", "cancelled_order_count", "non_cancelled_line_count",
    "non_cancelled_quantity", "all_line_count", "all_quantity", "legacy_price_fallback_line_count", "invalid_discount_percentage_count")},
    **{key: DECIMAL for key in ("all_status_calculated_value", "successful_order_revenue", "successful_food_revenue", "successful_delivery_revenue",
    "successful_reservation_revenue", "calculated_discount", "successful_discount", "item_subtotal", "reservation_charge", "delivery_charge")},
    "average_successful_order_value": NULL_DECIMAL})
OS_GROUP = obj({"key": TEXT, "reference": OS_ACTOR, "order_count": INTEGER, "percentage": NULL_DECIMAL,
    "successful_order_count": INTEGER, "cancelled_order_count": INTEGER, "quantity": INTEGER,
    "all_status_calculated_value": DECIMAL, "successful_order_revenue": DECIMAL, "average_successful_order_value": DECIMAL,
    "successful_delivery_revenue": DECIMAL, "successful_reservation_revenue": DECIMAL})
OS_SUMMARY = {"totals": OS_TOTALS, "by_status": paged(OS_GROUP), "by_type": paged(OS_GROUP),
    "status_type_groups": paged(obj({"status": TEXT, "order_type": TEXT, "order_count": INTEGER, "quantity": INTEGER,
        "all_status_calculated_value": DECIMAL, "successful_order_revenue": DECIMAL})),
    "trends": obj({"group_by": TEXT, **paged(obj({"period": TEXT, "order_count": INTEGER, "successful_order_revenue": DECIMAL}))["properties"]}),
    "excluded_unsafe_order_count_in_period": INTEGER}
OS_PREPARATION = {"order_count": INTEGER, "valid_duration_count": INTEGER, "missing_duration_count": INTEGER, "invalid_duration_count": INTEGER,
    "average_minutes": NULL_DECIMAL, "minimum_minutes": NULL_DECIMAL, "maximum_minutes": NULL_DECIMAL,
    "by_type": array(obj({"order_type": TEXT, "valid_duration_count": INTEGER, "average_minutes": NULL_DECIMAL})),
    "trends": paged(obj({"period": TEXT, "valid_duration_count": INTEGER, "average_minutes": NULL_DECIMAL})),
    "fastest": paged(OS_ORDER), "slowest": paged(OS_ORDER)}
OS_LINE_TOTALS = {"line_count": INTEGER, "quantity": INTEGER, "gross_line_value": DECIMAL}
OS_PRODUCT_LINES = obj({"product": OS_PRODUCT, **OS_LINE_TOTALS})
OS_RESERVATION = obj({"reservation": OS_REF, "table": OS_REF, "customer_display_name": TEXT, "reservation_type": TEXT,
    "status": TEXT, "reservation_date": TEXT, "start_time": OPTIONAL_TEXT, "end_time": OPTIONAL_TEXT,
    "duration_minutes": INTEGER, "guests": INTEGER, **{key: DECIMAL for key in ("stored_amount", "recorded_prepayment",
    "dynamic_duration_rate_total", "eligible_order_reservation_charge", "displayed_reservation_balance")}, "created_by": OS_ACTOR, "created_at": TEXT})
OS_RES_METRICS = {"reservation_count": INTEGER, "booked_guests": INTEGER,
    **{key: DECIMAL for key in ("stored_amount", "recorded_prepayment", "dynamic_duration_rate_total", "eligible_reservation_charges", "displayed_balances")}}
OS_RES_GROUP = obj({"key": TEXT, **OS_RES_METRICS})
OS_RES_SUMMARY = {"totals": obj(OS_RES_METRICS), **{key: paged(OS_RES_GROUP) for key in ("by_status", "by_type", "by_table", "by_date")},
    "by_start_hour": paged(obj({"hour": OPTIONAL_ID, "reservation_count": INTEGER, "booked_guests": INTEGER})),
    "table_capacity_groups": paged(obj({"capacity": INTEGER, "reservation_count": INTEGER, "booked_guests": INTEGER})), "linked_order_count": INTEGER,
    "linked_orders": paged(obj({"order": OS_REF, "reservation": OS_REF, "status": TEXT, "created_at": TEXT,
        "calculated_order_total": DECIMAL, "included_reservation_charge": DECIMAL}))}
OS_TABLE = obj({"table": OS_REF, "capacity": INTEGER, "hourly_price": DECIMAL, "allow_free_reservation": BOOLEAN,
    "stored_status": TEXT, "effective_status": TEXT, "current_order": mp_nullable(OS_ORDER), "current_reservation": mp_nullable(OS_REF),
    "next_reservation": mp_nullable(OS_REF), "reservation_details_accessible": BOOLEAN, "note": OPTIONAL_TEXT})
OS_REQUEST = obj({"id": INTEGER, "order": OS_REF, "requested_percent": DECIMAL, "reason": TEXT, "status": TEXT,
    "requested_by": OS_ACTOR, "reviewed_by": OS_ACTOR, "created_at": TEXT, "decision_at": OPTIONAL_TEXT,
    **{key: DECIMAL for key in ("current_preview_original", "current_preview_discount", "current_preview_final", "actual_current_order_total")}})
OS_CARD = obj({"card": OS_REF, "discount_percentage": DECIMAL, "stored_status": TEXT, "valid_from": TEXT, "valid_until": TEXT,
    "validity_checked_on_utc_date": TEXT, "valid_from_enforced_by_application": BOOLEAN, "past_validity": BOOLEAN, "usage_limit": OPTIONAL_ID,
    "used_count": INTEGER, "remaining_uses": OPTIONAL_ID, "unlimited_usage": BOOLEAN, "ui_displays_unlimited": BOOLEAN,
    "usage_exhausted": BOOLEAN, "minimum_order_amount": DECIMAL, "currently_linked_order_count": INTEGER,
    "configuration_preconditions_pass": BOOLEAN, "eligibility_reasons": array(TEXT), "requires_order_and_exact_registered_phone_check": BOOLEAN})

OS_PAGING = MP_PAGING
OS_DATES = IP_DATES
OS_ID = {"type": "integer", "minimum": 1}
OS_NAME = {"type": "string", "minLength": 1, "maxLength": 120}
OS_AMOUNT = {"type": "string", "pattern": r"^-?\d+(?:\.\d{1,6})?$"}
OS_PERCENT = {"type": "string", "pattern": r"^\d+(?:\.\d{1,2})?$"}
OS_ORDER_REF = {"order_id": OS_ID, "order_number": OS_ID}
OS_TABLE_REF = {"table_id": OS_ID, "table_name": OS_NAME}
OS_RES_REF = {"reservation_id": OS_ID, "reservation_number": OS_ID}
OS_CARD_REF = {"discount_card_id": OS_ID, "discount_card_name": OS_NAME}
OS_STAFF_FILTERS = {key: value for role in ("created_by", "received_by", "delivery_boy")
    for key, value in ((role + "_id", OS_ID), (role + "_name", OS_NAME))}
OS_ORDER_FILTERS = {**OS_ORDER_REF, **OS_DATES, **OS_TABLE_REF, **OS_STAFF_FILTERS,
    "order_type": choice(["dine-in", "takeaway", "delivery"], "Order type."),
    "status": choice(["pending", "in_progress", "ready", "completed", "cancelled", "served", "picked_up", "out_for_delivery", "delivered"], "Current order status."),
    "customer_id": OS_ID, "customer_name": OS_NAME, "customer_phone": OS_NAME, "search": OS_NAME,
    "reservation_id": OS_ID, "discount_card_id": OS_ID, "station_id": OS_ID, "station_name": OS_NAME,
    "amount_min": OS_AMOUNT, "amount_max": OS_AMOUNT, "discount_percent_min": OS_PERCENT, "discount_percent_max": OS_PERCENT}
OS_ORDER_SORT = choice(["id", "-id", "order_number", "-order_number", "created_at", "-created_at", "_value_units", "-_value_units"], "Stable creation/number/current-value ordering.")
OS_ANALYSIS = {**OS_PAGING, "types_page": OS_ID, "status_types_page": OS_ID, "trends_page": OS_ID,
    "group_by": choice(["day", "week", "month"], "Kabul creation buckets; Monday weeks.")}
OS_TRENDS = {key: value for key, value in OS_ANALYSIS.items() if key not in ("types_page", "status_types_page")}
OS_LINE_FILTERS = {**OS_ORDER_FILTERS, **MP_DISH, **MP_PLATTER, **MP_CATEGORY_FILTER,
    "order_item_id": OS_ID, "line_status": choice(["pending", "approved", "in_progress", "ready", "cancelled"], "Current line status."),
    **{key: value for role in ("added_by", "cancelled_by") for key, value in ((role + "_id", OS_ID), (role + "_name", OS_NAME))},
    "cancelled_date": OS_DATES["date"], "cancelled_date_from": OS_DATES["date_from"], "cancelled_date_to": OS_DATES["date_to"]}
OS_RES_FILTERS = {**OS_RES_REF, **OS_TABLE_REF, **OS_DATES, "customer_name": OS_NAME, "customer_phone": OS_NAME, "search": OS_NAME,
    "reservation_status": choice(["reserved", "arrived", "cancelled", "completed", "no_show"], "Current booking status."),
    "reservation_type": choice(["free", "fee", "prepaid"], "Booking type; prepayment is a separate recorded amount."), "guests_min": OS_ID, "guests_max": OS_ID}
OS_RES_PAGES = {**OS_PAGING, **{key: OS_ID for key in ("types_page", "tables_page", "trends_page", "hours_page", "capacity_page", "orders_page")}}
OS_TABLE_FILTERS = {**OS_TABLE_REF, "table_status": choice(["available", "occupied", "unavailable"], "Stored state, before reservation precedence."),
    "capacity_min": OS_ID, "capacity_max": OS_ID, "hourly_price_min": OS_AMOUNT, "hourly_price_max": OS_AMOUNT}
OS_REQUEST_FILTERS = {"request_id": OS_ID, **OS_ORDER_REF, **OS_DATES,
    "request_status": choice(["pending", "approved", "rejected"], "Request status, not current applied order percentage."),
    "discount_percent_min": OS_PERCENT, "discount_percent_max": OS_PERCENT,
    **{key: value for role in ("requested_by", "approved_by") for key, value in ((role + "_id", OS_ID), (role + "_name", OS_NAME))}}
OS_CARD_FILTERS = {**OS_CARD_REF, "card_status": choice(["active", "inactive", "expired"], "Stored card status."),
    "customer_name": OS_NAME, "customer_phone": OS_NAME, "discount_percent_min": OS_PERCENT, "discount_percent_max": OS_PERCENT,
    "past_validity": BOOLEAN, "usage_state": choice(["unlimited", "exhausted", "remaining"], "Only a null limit is unlimited; zero is exhausted.")}


def os_envelope(fields):
    return obj({"scope": {"const": "trusted_active_branch"}, "currency": {"const": "AFN"}, "timezone": {"const": "Asia/Kabul"},
        "as_of": TEXT, "staff_identity_accessible": BOOLEAN, "date_basis": TEXT, "period": obj({"from": OPTIONAL_TEXT, "to": OPTIONAL_TEXT}), "basis": TEXT, "limitations": array(TEXT), **fields})


def _orders_handler(identity, method):
    def handler(context, parameters):
        context.check_deadline()
        result = getattr(OrdersQueries(principal=context.principal, operation=identity, parameters=parameters), method)()
        context.check_deadline()
        return menu_json_values(result)
    handler.__name__ = identity
    handler.selector_name = OrdersQueries.__name__
    return business_tool(handler)


def orders_definitions():
    specs = []
    order_docs = ["admin_operations_orders", "admin_dashboard_sales_meaning"]
    report_docs = ["admin_reports_orders_cards", "admin_reports_orders_charts_tables"]
    reservations = ["admin_operations_reservations"]
    table_docs = ["admin_operations_tables"]
    requests = ["admin_operations_discount_requests"]
    cards = ["admin_operations_discount_cards"]
    def add(identity, method, inputs, output, docs, description, returns, *, domain="operations", required=()):
        specs.append(ToolDefinition(id=identity, domain=domain, description=description, parameters=obj(inputs, required=list(required)),
            output=os_envelope(output), knowledge_ids=tuple(docs), authorize=partial(authorize_tool, identity),
            handler=_orders_handler(identity, method), returns=returns))
    for identity, description in (("list_orders", "List orders of any current status; calculated values are not collected revenue."),
            ("list_active_orders", "List unfinished workflow states; Completed, Delivered and Cancelled are excluded, not every active order is cooking."),
            ("list_reservation_orders", "Orders currently linked to reservations; order-creation dates, not booking/payment dates."),
            ("list_discount_card_orders", "Orders currently linked to one card by ID/unambiguous name; not immutable application history.")):
        inputs = {**OS_ORDER_FILTERS, **OS_PAGING, "sort": OS_ORDER_SORT}
        if identity == "list_discount_card_orders":
            inputs.update(OS_CARD_REF)
        add(identity, "order_list", inputs, paged(OS_ORDER)["properties"], cards if "card" in identity else reservations + order_docs if "reservation" in identity else order_docs,
            description, "Bounded order rows with type/status, creation time, display name, permitted staff, table/reservation, line counts/quantities, precise charge breakdown, preparation and recorded payment metadata.")
    add("get_order_details", "order_details", {**OS_ORDER_REF, **OS_PAGING, "items_page": OS_ID, "requests_page": OS_ID},
        {"order": OS_ORDER, "customer_phone": OPTIONAL_TEXT, "address": TEXT, "note": OPTIONAL_TEXT, "discount_card": mp_nullable(OS_REF),
         "discount_card_accessible": BOOLEAN, "discount_requests_accessible": BOOLEAN,
         "items": paged(OS_LINE), "discount_requests": paged(OS_REQUEST)}, order_docs,
        "Full order by ID/restaurant order number; cancelled lines remain visible, related pages bounded and independently authorized.",
        "Order profile, customer contact saved on this authorized order (no coordinates/account data), item/fee/reservation/percentage breakdown, metadata and separately paginated lines/authorized requests.")
    add("get_order_summary", "order_summary", OS_ORDER_REF, {"order": OS_ORDER}, order_docs,
        "Compact analytical profile of one order by ID/number, without an unbounded item list.",
        "One complete compact current order profile: non-cancelled quantities, charges/discount, associations, preparation, fulfillment and recorded receiver/payment timestamp; no cash-collection inference.")
    for identity in ("list_order_items", "list_cancelled_order_items"):
        add(identity, "line_list", {**OS_LINE_FILTERS, **OS_PAGING,
            "sort": choice(["id", "-id", "quantity", "-quantity", "cancelled_at", "-cancelled_at"], "Line ordering.")}, paged(OS_LINE)["properties"], order_docs,
            "Cancelled line records only; parent creation bounds and optional separate cancellation-event bounds; not refunds or waste." if "cancelled" in identity else "Individual dish/platter lines across scoped orders, with parent creation dates and independent line status.",
            "Bounded product-line records with quantity, saved price/explicit legacy fallback, gross value, current status, preparation/cancellation timestamps, permitted actors, actual station and printing markers.")
    add("get_order_item_details", "line_details", {"order_item_id": OS_ID}, {"item": OS_LINE}, order_docs,
        "One actual OrderItem by ID with parent authorization; no invented line history.",
        "Current line/parent identity, product/quantity, snapshot/effective price, subtotal, status, permitted actors, timestamps, station, notes and printing metadata.", required=["order_item_id"])
    for identity, description, returns in (
        ("get_orders_summary", "Primary general overview of the full filtered all-status order population; use when no narrower status, type, sales, charges or fulfillment emphasis is requested.",
         "All matching order/line/quantity counts, current status/type percentages, all-status calculated values, separate Completed/Delivered revenue, charge components, discounts, bounded trends and unsafe-link exclusions."),
        ("get_order_status_summary", "Status-focused view of the same full all-status population as get_orders_summary: current status counts, percentages and type cross-tabs; not transition history.",
         "All matching totals plus current status groups and status-by-type groups, with all-status calculated values kept separate from Completed/Delivered revenue; bounded creation-date trends and unsafe-link exclusions."),
        ("get_order_type_summary", "Type-focused view of the same full all-status population as get_orders_summary: compare dine-in, takeaway and delivery with current status cross-tabs.",
         "All matching totals plus dine-in/takeaway/delivery groups and status-by-type groups, including quantities, all-status calculated values and separate Completed/Delivered revenue; bounded creation-date trends."),
        ("get_order_sales_summary", "Sales/revenue view that restricts the population to current Completed/Delivered orders by order creation date; not payment collection or status history.",
         "Completed/Delivered order/line/quantity counts and revenue, discounted food, delivery and eligible reservation components, type/status groups, bounded creation-date trends and unsafe-link exclusions."),
        ("get_order_charges_summary", "Charge-composition view of the same full filtered all-status population as get_orders_summary: food, reservation, delivery and discount components; calculated value is not revenue.",
         "All matching totals with food, eligible reservation, delivery and discount components, plus status/type groups, separate Completed/Delivered revenue, bounded creation-date trends and unsafe-link exclusions."),
        ("get_order_fulfillment_summary", "Fulfillment-focused view of the same current all-status population as get_order_status_summary; use for finalized versus unfinished states, not transitions or delivery duration.",
         "All matching current finalized and unfinished status counts, percentages, type cross-tabs, quantities and values, with Completed/Delivered revenue separate; bounded creation-date trends, no transition timeline."),
    ):
        add(identity, "summary", {**OS_ORDER_FILTERS, **OS_ANALYSIS}, OS_SUMMARY, order_docs + report_docs, description,
            returns,
            domain="finance" if identity in ("get_order_sales_summary", "get_order_charges_summary") else "operations")
    add("get_order_preparation_summary", "preparation", {**OS_ORDER_FILTERS, **OS_TRENDS, "slowest_page": OS_ID}, OS_PREPARATION, order_docs + report_docs,
        "Recorded preparation_start-to-end durations, not total customer wait or delivery time; missing/negative durations separate.",
        "Full valid/missing/invalid preparation counts, Decimal average/min/max minutes, type averages and bounded fastest/slowest order profiles.")
    add("get_order_staff_activity_summary", "staff_activity", {**OS_ORDER_FILTERS, **OS_PAGING,
        "staff_sort": {**choice(["order_count", "-order_count", "successful_order_revenue", "-successful_order_revenue", "name", "-name"], "Staff groups ranked over the full population."), "default": "-order_count"}},
        {"totals": OS_TOTALS, "roles": array(obj({"role": TEXT, "groups": paged(OS_GROUP),
            "breakdowns": paged(obj({"actor": OS_ACTOR, "order_type": TEXT, "status": TEXT, "order_count": INTEGER, "successful_order_revenue": DECIMAL}))}))}, order_docs,
        "Separately group created-by, received-by and delivery staff; independent staff-read permission required.",
        "Unique overall order totals and bounded independent role-association counts/quantities/successful values; permitted staff identity, unassigned groups, no wage/commission/cash-handled inference.")
    add("get_order_cancellations_summary", "cancellations", {**OS_LINE_FILTERS, **OS_PAGING, "actors_page": OS_ID},
        {"cancelled_order_count": INTEGER, "cancelled_order_current_value": DECIMAL, "cancelled_line_count": INTEGER, "cancelled_quantity": INTEGER,
         "cancelled_line_value": DECIMAL, "products": paged(OS_PRODUCT_LINES),
         "actors": paged(obj({"actor": OS_ACTOR, "line_count": INTEGER, "quantity": INTEGER})), "by_order_type": paged(OS_GROUP)}, order_docs,
        "Separate cancelled orders from cancelled lines, using creation dates and optional recorded line-cancellation dates.",
        "Full cancelled-order counts/current potential value, cancelled line counts/quantities/gross values, bounded product/authorized actor/type groups; neither refunds nor confirmed loss/waste.")
    add("get_order_items_summary", "line_summary", {**OS_LINE_FILTERS, **OS_PAGING},
        {"totals": obj(OS_LINE_TOTALS), "products": paged(OS_PRODUCT_LINES), "statuses": array(obj({"status": TEXT, **OS_LINE_TOTALS}))}, order_docs,
        "Ordered line/portion activity by product/category/line status and parent order scope; use existing Menu Sales tools for actual sales rankings.",
        "Full matching line-record count, quantity and gross value, bounded dish/platter product groups and line-status totals; no assumption that ordered or cancelled quantities are completed sales.")
    add("get_delivery_orders_summary", "delivery", {**OS_ORDER_FILTERS, **OS_ANALYSIS},
        {**OS_SUMMARY, "out_for_delivery_count": INTEGER, "assigned_staff_count": INTEGER, "missing_assignment_count": INTEGER,
         "preparation": os_envelope(OS_PREPARATION)}, order_docs,
        "Delivery-type orders only, including current in-transit state, assigned staff, charges and successful revenue.",
        "Full delivery counts/statuses, completed/delivered revenue, discounted delivery fees, assignment/missing counts and recorded preparation distributions; no location, arrival time or cash-handover claim.")
    add("list_tables", "table_list", {**OS_TABLE_FILTERS, **OS_PAGING, "sort": choice(["id", "-id", "name", "-name", "capacity", "-capacity"], "Table ordering.")},
        paged(OS_TABLE)["properties"], table_docs, "Current table configuration with stored state and effective reserved precedence; no historical activity dates.",
        "Bounded table identity/capacity/rate/free-booking policy, stored/effective state, latest active order and permitted current/next booking references; configured seats are not occupied guests.")
    add("get_table_details", "table_details", OS_TABLE_REF, {"table": OS_TABLE}, table_docs,
        "One table by ID/unambiguous name, using existing current/next reservation and latest active-order precedence.",
        "Full current table configuration, notes, effective display state, current order amount and permitted current/next booking references; no historical occupancy estimate.")
    add("get_tables_summary", "tables_summary", {**OS_TABLE_FILTERS, **OS_PAGING},
        {"table_count": INTEGER, "configured_seats": INTEGER, "effectively_reserved_count": INTEGER,
         "stored_status_counts": array(obj({"status": TEXT, "count": INTEGER})),
         "capacity_status_groups": paged(obj({"stored_status": TEXT, "capacity": INTEGER, "table_count": INTEGER, "configured_seats": INTEGER, "effectively_reserved_count": INTEGER}))}, table_docs,
        "Full current table/seat counts, stored Available/Occupied/Unavailable and separate effective Reserved counts.",
        "Full filtered configured table/seating totals and bounded capacity/status groups, keeping stored state and reservation override separate; no dated occupancy percentage.")
    add("get_table_reservation_schedule", "schedule", {**OS_RES_FILTERS, **OS_PAGING},
        paged(obj({"reservation": OS_RESERVATION, "has_active_overlap": BOOLEAN}))["properties"], table_docs + reservations,
        "Read-only table booking schedule by inclusive reservation dates; requires table and reservation source permissions.",
        "Bounded booking/table identities, scheduled dates/start/end/duration, guests/type/status and active-overlap observation; overlapping records do not establish acceptance of a new booking.")
    add("list_reservations", "reservation_list", {**OS_RES_FILTERS, **OS_PAGING,
        "sort": choice(["id", "-id", "reservation_number", "-reservation_number", "reservation_date", "-reservation_date", "start_time", "-start_time", "guests", "-guests"], "Booking ordering.")}, paged(OS_RESERVATION)["properties"], reservations,
        "Bookings by reservation_date, type/status/table and authorized saved customer lookup; no default date/status restriction.",
        "Bounded booking records with scheduled times/guests, stored amount, recorded prepayment and separate dynamic/displayed/eligible charges, plus permitted creator identity; booked guests are not attendance.")
    add("get_reservation_details", "reservation_details", {**OS_RES_REF, **OS_PAGING, "orders_page": OS_ID},
        {"reservation": OS_RESERVATION, "phone": TEXT, "notes": OPTIONAL_TEXT, "linked_orders": paged(OS_ORDER)}, reservations + order_docs,
        "Full booking by ID/restaurant number with authorized contacts, current computed charge and linked orders.",
        "Booking/contact/notes/timestamps, stored amount and prepayment versus dynamic duration/rate charge, unfloored display balance and bounded current linked orders; Free computed display is not an actual fee.")
    reservation_summary_metadata = {
        "get_reservations_summary": (
            "Primary comprehensive booking-date summary: guest demand, current status/type and distinct stored, prepaid and calculated financial measures; not order revenue.",
            "All matching reservation/guest totals and financial measures, with bounded status, type, table, date, start-hour and capacity groups plus linked-order references; booked guests are not attendance."),
        "get_reservation_financial_summary": (
            "Financial-intent alias over the same comprehensive booking summary as get_reservations_summary; use for stored amounts, prepayments, dynamic charges and displayed balances, not order revenue.",
            "All matching stored amounts, recorded prepayments, dynamic and eligible charges and displayed balances, plus the same bounded demand/status/table groups and linked-order references; booking totals remain separate from order revenue."),
        "get_reservation_guest_demand_summary": (
            "Guest-demand-intent alias over the same comprehensive booking summary as get_reservations_summary; use for booked guests by date, start hour, type, table or capacity; not attendance.",
            "All matching reservation and booked-guest totals with bounded date, start-hour, type, table and capacity groups, plus the same financial/status fields and linked-order references; bookings do not prove attendance."),
    }
    for identity in ("get_reservations_summary", "get_reservation_financial_summary", "get_reservation_guest_demand_summary"):
        description, returns = reservation_summary_metadata[identity]
        add(identity, "reservation_summary", {**OS_RES_FILTERS, **OS_RES_PAGES}, OS_RES_SUMMARY, reservations,
            description, returns,
            domain="finance" if identity == "get_reservation_financial_summary" else "operations")
    add("list_discount_requests", "request_list", {**OS_REQUEST_FILTERS, **OS_PAGING, "sort": choice(["id", "-id", "created_at", "-created_at", "discount_percent", "-discount_percent"], "Request ordering.")}, paged(OS_REQUEST)["properties"], requests,
        "Admin/BranchAdmin all-request records by request creation time; pending requests are separate from applied order discounts.",
        "Bounded requests with order, requested percentage/reason/status, permitted requester/reviewer and decision time; current serializer preview and actual current order total stay separate.")
    add("get_discount_request_details", "request_details", {"request_id": OS_ID}, {"request": OS_REQUEST}, requests,
        "One authorized manual request and its current preview, not an immutable historical quote or refund.",
        "Full request/order/actor/timestamp profile; original/discount/final preview reuses serializer rules including cancelled lines/Free displayed charge, alongside actual order total.", required=["request_id"])
    add("get_discount_requests_summary", "requests_summary", {**OS_REQUEST_FILTERS, **OS_TRENDS, "requesters_page": OS_ID, "reviewers_page": OS_ID},
        {"request_count": INTEGER, "distinct_order_count": INTEGER, "by_status": array(obj({"status": TEXT, "count": INTEGER})),
         **{key: paged(obj({"key": TEXT, "request_count": INTEGER})) for key in ("by_percentage", "by_requester", "by_reviewer")},
         "trends": paged(obj({"period": TEXT, "request_count": INTEGER}))}, requests,
        "Full request counts/statuses, percentage distribution and permitted requester/reviewer groups; request-creation dates, not decision dates.",
        "Matching request and distinct-order counts, all Pending/Approved/Rejected counts and bounded percentage/actor/Kabul trend groups; approvals are not proof of the order's current applied percentage.")
    add("list_discount_cards", "card_list", {**OS_CARD_FILTERS, **OS_PAGING, "sort": choice(["id", "-id", "card_name", "-card_name", "used_count", "-used_count", "valid_until", "-valid_until"], "Card configuration ordering.")}, paged(OS_CARD)["properties"], cards,
        "Current branch card configurations; stored status, UTC expiry, null/zero limits and application counters are distinct.",
        "Bounded cards with percentage/status/validity/minimum/remaining-use data and linked-order count; numbers and customer contacts omitted; configuration checks do not establish full application eligibility.")
    add("get_discount_card_details", "card_details", {**OS_CARD_REF, **OS_ORDER_REF, "customer_phone": OS_NAME, "include_sensitive": BOOLEAN},
        {"card": OS_CARD, "notes": TEXT, "card_number": OPTIONAL_TEXT, "customer_name": OPTIONAL_TEXT, "customer_phone": OPTIONAL_TEXT,
         "order_checks": mp_nullable(obj({"order": OS_REF, "current_total": DECIMAL, "minimum_met": BOOLEAN, "order_finalized": BOOLEAN,
            "order_already_discounted": BOOLEAN, "exact_phone_matches": {"type": ["boolean", "null"]}}))}, cards,
        "One card by ID/unambiguous name; optional scoped order eligibility checks; contact/card number only when explicitly requested within card-read permission.",
        "Full card configuration/notes and current eligibility blockers, explicit unenforced Valid from/zero-limit behavior, linked-order count and optional actual-order/minimum/phone checks; Active alone is not usable.")
    add("get_discount_cards_summary", "cards_summary", {**OS_CARD_FILTERS, **OS_PAGING},
        {**{key: INTEGER for key in ("card_count", "recorded_uses", "past_validity_count", "exhausted_count", "unlimited_count", "zero_limit_count")},
         "stored_status_counts": array(obj({"status": TEXT, "count": INTEGER})),
         "by_percentage": paged(obj({"percentage": DECIMAL, "card_count": INTEGER, "recorded_uses": INTEGER}))}, cards,
        "Full current card-state/counter summary, separating stored status, actual expiry/exhaustion and truly unlimited null limits.",
        "All filtered card/status counts, UTC past-validity/exhausted/unlimited/zero-limit counts, total recorded uses and bounded percentage distribution; uses are not completed/paid orders.")
    add("get_order_discounts_summary", "discounts_summary", {**OS_ORDER_FILTERS, **OS_ANALYSIS},
        {**OS_SUMMARY, "discounted_order_count": INTEGER, "discounted_successful_order_count": INTEGER, "total_applied_discount": DECIMAL,
         "successful_applied_discount": DECIMAL, "average_applied_percentage": NULL_DECIMAL,
         "card_linked_order_count": OPTIONAL_ID, "matching_approved_request_order_count": OPTIONAL_ID}, order_docs + requests + cards,
        "Current applied order percentage reductions, successful-order discounts separated; stored discount_amount is not subtracted again.",
        "Full filtered order context plus discounted-order counts, applied reduction totals, successful reductions, mean percentage and independently permitted card/request associations; not refunds, expenses or proven historical source.", domain="finance")
    return tuple(specs)


HP_REF = obj({"id": INTEGER, "name": TEXT})
HP_CONFIGURATION = obj({"employee": HP_REF, "employment_status": TEXT, "salary_type": TEXT,
    **{key: DECIMAL for key in ("base_rate","recurring_allowances","recurring_deductions","overtime_rate")},
    "payment_day": INTEGER, "payroll_enabled": BOOLEAN})
HP_PERSON = obj({"employee": HP_REF, "role": TEXT, "custom_role": OPTIONAL_TEXT, "employment_status": TEXT,
    "hire_date": OPTIONAL_TEXT, "shift": mp_nullable(HP_REF), "shift_reference_withheld":BOOLEAN, "branches": paged(HP_REF),
    "salary_configuration_accessible": BOOLEAN, "payroll_enabled": {"type":["boolean","null"]}})
HP_SHIFT = obj({"shift": HP_REF, "branch": HP_REF, "start_time": TEXT, "end_time": TEXT,
    "configured_minutes": DECIMAL, "overnight": BOOLEAN, "assigned_staff_count": INTEGER})
HP_ATTENDANCE = obj({"id": INTEGER,"employee":HP_REF,"branch":HP_REF,"date":TEXT,"status":TEXT,"shift":mp_nullable(HP_REF)})
HP_ATT_TOTALS = obj({**{key:INTEGER for key in ("record_count","present","absent","leave","distinct_dates","distinct_employees")},"present_percentage":DECIMAL})
HP_ATT_GROUP = obj({"label":TEXT,"id":OPTIONAL_ID,"record_count":INTEGER,"present":INTEGER,"absent":INTEGER,"leave":INTEGER,"present_percentage":DECIMAL})
HP_PAYROLL_REF = obj({"id":INTEGER,"period_start":TEXT,"period_end":TEXT,"run_type":TEXT})
HP_PAYROLL = obj({"id":INTEGER,"employee":HP_REF,"branch":HP_REF,"run_type":TEXT,"period_start":TEXT,"period_end":TEXT,"status":TEXT,
    **{key:DECIMAL for key in ("base_salary","allowances","bonuses","overtime_hours","overtime_rate","overtime_amount","gross_salary",
        "deductions","advance_deductions","net_salary","amount_paid","expense_amount","remaining_balance","recognized_expense")},
    "generated_at":TEXT,"approved_at":OPTIONAL_TEXT,"paid_at":OPTIONAL_TEXT})
HP_PAYMENT = obj({"id":INTEGER,"employee":HP_REF,"branch":HP_REF,"payroll":HP_PAYROLL_REF,"date":TEXT,"amount":DECIMAL,"method":TEXT,"created_at":TEXT})
HP_ADVANCE = obj({"id":INTEGER,"employee":HP_REF,"branch":HP_REF,"date":TEXT,"amount":DECIMAL,"reason":TEXT,"applied":BOOLEAN,
    "payroll":mp_nullable(HP_PAYROLL_REF),"created_at":TEXT,"created_by":mp_nullable(HP_REF)})
HP_TOTALS = obj({**{key:INTEGER for key in ("record_count","employee_count","draft_count","approved_count","paid_count","outstanding_record_count",
    "outstanding_employee_count","unpaid_approved_count","partially_paid_approved_count","zero_net_approved_count","paid_with_remaining_count")},
    **{key:DECIMAL for key in ("gross","ordinary_deductions","advance_deductions","net","cumulative_paid","calculated_remaining","draft_gross","draft_net",
    "recognized_expense","recognized_net","approved_outstanding")}})
HP_PAY_GROUP = obj({"label":TEXT,"id":OPTIONAL_ID,"record_count":INTEGER,
    **{key:DECIMAL for key in ("gross","net","cumulative_paid","recognized_expense","approved_outstanding")}})
HP_PAY_SUMMARY = {"totals":HP_TOTALS,**{key:paged(HP_PAY_GROUP) for key in ("employees","statuses","run_types","periods","branches","roles")}}
HP_PAYMENT_TOTALS = obj({"record_count":INTEGER,"amount":DECIMAL,"employee_count":INTEGER,"payroll_count":INTEGER})
HP_ADVANCE_TOTALS = obj({"record_count":INTEGER,"amount":DECIMAL,"open_count":INTEGER,"open_amount":DECIMAL,"applied_count":INTEGER,"applied_amount":DECIMAL})
HP_ACTIVITY_GROUP = obj({"label":TEXT,"id":OPTIONAL_ID,"record_count":INTEGER,"amount":DECIMAL})
HP_ID = {"type":"integer","minimum":1}
HP_NAME = {"type":"string","minLength":1,"maxLength":100}
HP_DATE = {"type":"string","pattern":r"^\d{4}-\d{2}-\d{2}$"}
HP_DATES = {key:HP_DATE for key in ("date","date_from","date_to")}
HP_SCOPE = {"requested_branch_id":HP_ID,"all_branches":BOOLEAN}
HP_EMPLOYEE = {"employee_id":HP_ID,"employee_name":HP_NAME,"employee_role":HP_NAME}
HP_PAGING = {"page":{"type":"integer","minimum":1,"maximum":10000,"default":1},
    "page_size":{"type":"integer","minimum":1,"maximum":50,"default":10}}
HP_PEOPLE = {**HP_EMPLOYEE,"employment_status":choice(["Active","Inactive","Resigned"],"Employment status."),
    "shift_id":HP_ID,"shift_name":HP_NAME,"payroll_enabled":BOOLEAN,"hire_date_from":HP_DATE,"hire_date_to":HP_DATE}
HP_PAY_FILTERS = {**HP_EMPLOYEE,**HP_DATES,"payroll_id":HP_ID,"payroll_status":choice(["draft","approved","paid"],"Stored status."),
    "run_type":choice(["monthly","weekly"],"Payroll run, not salary type."),
    "date_basis":choice(["period_overlap","period_end","generated","approved","finance_recognition"],"Salary cohort or approval date (Finance falls back to period end)."),
    "settlement":choice(["unpaid","partial","outstanding","zero_net"],"Current balances; not historical settlement.")}
HP_GROUP_PAGES = {key:HP_ID for key in ("statuses_page","run_types_page","periods_page","branches_page","roles_page")}
HP_PAYMENT_FILTERS = {**HP_EMPLOYEE,**HP_DATES,"payment_id":HP_ID,"payroll_id":HP_ID,
    "payment_method":choice(["cash","card","bank_transfer","mobile_money","cheque","other"],"Recorded method.")}
HP_ADVANCE_FILTERS = {**HP_EMPLOYEE,**HP_DATES,"advance_id":HP_ID,"payroll_id":HP_ID,"applied":BOOLEAN,"reason_search":HP_NAME}


def hp_envelope(fields):
    return obj({"currency":{"const":"AFN"},"timezone":{"const":"Asia/Kabul"},"as_of":TEXT,
        "scope":obj({"mode":TEXT,"branch":mp_nullable(HP_REF),"branch_count":INTEGER}),"date_basis":TEXT,
        "period":obj({"from":OPTIONAL_TEXT,"to":OPTIONAL_TEXT}),
        "excluded_inconsistent_records":obj({key:OPTIONAL_ID for key in ("payroll","payment","advance","attendance")}),
        "unattributed_records_included":BOOLEAN,"limitations":array(TEXT),**fields})


def _hr_handler(identity, method):
    def handler(context, parameters):
        context.check_deadline()
        result=getattr(HRPayrollQueries(principal=context.principal,operation=identity,parameters=parameters),method)()
        context.check_deadline()
        return menu_json_values(result)
    handler.__name__=identity
    handler.selector_name=HRPayrollQueries.__name__
    return business_tool(handler)


def hr_payroll_definitions():
    specs=[]
    staff="admin_hr_staff"; shifts="admin_hr_shifts"; attendance="admin_hr_attendance"
    records="admin_payroll_records"; advances="admin_payroll_salary_advances"; payments="admin_payroll_payments"
    def add(identity,method,parameters,fields,docs,description,returns,domain="hr",required=()):
        specs.append(ToolDefinition(id=identity,domain=domain,description=description,parameters=obj({**HP_SCOPE,**parameters},required=list(required)),
            output=hp_envelope(fields),knowledge_ids=tuple(docs),authorize=partial(authorize_tool,identity),handler=_hr_handler(identity,method),returns=returns))
    add("list_staff","staff_list",{**HP_PEOPLE,**HP_PAGING,"branches_page":HP_ID,"sort":choice(["id","-id","name","-name","hire_date","-hire_date"],"Roster order.")},
        paged(HP_PERSON)["properties"],[staff],"Current authorized roster; salary fields require separate permission.",
        "Bounded names, roles, true employment status, visible branch/shift assignments and hire dates; authorized payroll flag, no personal contacts.")
    add("get_staff_profile","staff_profile",{**HP_EMPLOYEE,**HP_PAGING,"branches_page":HP_ID},{"staff":HP_PERSON,"salary_configuration":mp_nullable(HP_CONFIGURATION),"stations":paged(HP_REF)},[staff,shifts],
        "One unambiguous scoped profile; never unrestricted employee histories.","Profile, bounded visible stations/branches and independently authorized current salary configuration; no cross-branch histories.")
    add("get_staff_roster_summary","roster_summary",{**HP_PEOPLE,**HP_PAGING},
        {"staff_count":INTEGER,"status_counts":array(obj({"status":TEXT,"count":INTEGER})),
        "groups":paged(obj({"role":TEXT,"employment_status":TEXT,"count":INTEGER})),"with_visible_shift_count":INTEGER,"eligible_count":OPTIONAL_ID},[staff],
        "Full current Active/Inactive/Resigned roster, role and shift coverage.","Full scoped headcounts and bounded role/status groups; eligible count withheld without salary permission, not employees actually paid.")
    add("get_staff_payroll_configuration","staff_configuration",HP_EMPLOYEE,{"configuration":HP_CONFIGURATION},[staff,"admin_payroll_wizard"],
        "Sensitive current salary agreement; explicit salary/payroll permissions required.","One authorized employee's salary type/base rate, recurring fixed allowances/deductions, overtime rate, payment day and enablement; not earnings/payments.")
    add("list_shifts","shift_list",{"shift_id":HP_ID,"shift_name":HP_NAME,**HP_PAGING},paged(HP_SHIFT)["properties"],[shifts],
        "Current scoped shifts, including overnight configurations.","Bounded definitions, start/end, overnight-safe duration and scoped assigned employee counts; configured time is not worked/payable hours.")
    add("get_shift_details","shift_details",{"shift_id":HP_ID,"shift_name":HP_NAME,**HP_PAGING},{"shift":HP_SHIFT,"staff":paged(HP_PERSON)},[shifts],
        "One shift by ID/unambiguous name and its authorized current assignments.","Shift configuration/duration, full assignment count and bounded directory-only employees; no inferred attendance or salary.")
    add("get_shifts_summary","shifts_summary",{"shift_id":HP_ID,"shift_name":HP_NAME,**HP_PAGING},
        {"shift_count":INTEGER,"distinct_assigned_staff_count":INTEGER,"assignment_count":INTEGER,"unassigned_or_inaccessible_shift_staff_count":INTEGER,"shifts":paged(HP_SHIFT)},[shifts],
        "Full current shift definition and assignment coverage.","Scoped definition/assignment/distinct employee counts, unassigned/inaccessible shift count and bounded shift groups; not presence.")
    att_filters={**HP_EMPLOYEE,**HP_DATES,"shift_id":HP_ID,"attendance_status":choice(["Present","Absent","Leave"],"Saved status."),"attendance_id":HP_ID}
    add("list_attendance_records","attendance_list",{**att_filters,**HP_PAGING,"sort":choice(["id","-id","date","-date"],"Saved-entry order.")},
        paged(HP_ATTENDANCE)["properties"],[attendance,shifts],"Saved attendance by business date; missing entries remain unknown.","Bounded employee/date/shift/status/branch records; no presumed Present/Absent entries and no worked-hour inference.")
    attendance_summary_metadata = {
        "get_staff_attendance_summary": (
            "One required unambiguous employee's saved Present/Absent/Leave records and trends; missing entries remain unknown and no salary deduction is inferred.",
            "The selected employee's saved attendance totals, record-based percentage and bounded shift/trend/optional daily rows; no presumed entries, worked hours or salary deductions."),
        "get_attendance_summary": (
            "General scoped summary of saved Present/Absent/Leave records across matching employees; optional employee filters do not require one employee.",
            "All matching saved-record totals, distinct dates/employees, record-based percentage and bounded employee/shift/trend/optional daily rows; no presumed entries, worked hours or salary deductions."),
    }
    for identity in ("get_staff_attendance_summary","get_attendance_summary"):
        description, returns = attendance_summary_metadata[identity]
        add(identity,"attendance_summary",{**att_filters,**HP_PAGING,"include_records":BOOLEAN,"records_page":HP_ID,"shifts_page":HP_ID,"trends_page":HP_ID,
            "group_by":choice(["day","month"],"Saved-date buckets.")},
            {"totals":HP_ATT_TOTALS,**{key:paged(HP_ATT_GROUP) for key in ("employees","shifts","trends")},"records":paged(HP_ATTENDANCE)},[attendance,shifts],
            description, returns)
    add("get_payroll_eligibility_summary","eligibility",{**HP_PEOPLE,**HP_PAGING},
        {"eligible_count":INTEGER,"ineligible_count":INTEGER,"salary_types":array(obj({"salary_type":TEXT,"count":INTEGER})),
        "employees":paged(obj({"employee":HP_REF,"eligible":BOOLEAN,"reasons":array(TEXT)}))},[staff,"admin_payroll_wizard"],
        "Read-only wizard eligibility under explicit payroll permissions.","Active plus Payroll Active plus authorized actual assignment; full eligible/ineligible counts, reasons and eligible salary-type counts; never generates payroll.")
    add("list_payroll_records","payroll_list",{**HP_PAY_FILTERS,**HP_PAGING,"sort":choice(["id","-id","period_start","-period_start","period_end","-period_end","generated_at","-generated_at"],"Payroll order.")},
        paged(HP_PAYROLL)["properties"],[records],"Scoped saved salary calculations; default inclusive period overlap, no default date bounds.",
        "Bounded employee/branch/period/status and stored earnings/deductions/net/cumulative paid/current balance, recognized expense and timestamps; drafts separate.","payroll")
    add("get_payroll_record_details","payroll_details",{"payroll_id":HP_ID,**HP_PAGING,"payments_page":HP_ID,"advances_page":HP_ID,"include_private":BOOLEAN},
        {"payroll":HP_PAYROLL,"payments":paged(HP_PAYMENT),"advances":paged(HP_ADVANCE),"created_by":mp_nullable(HP_REF),"notes":OPTIONAL_TEXT},[records,payments,advances],
        "One payroll with independently permitted, fully scoped child histories.","All stored calculation fields and current balance; bounded all-date linked payments/advances, safe creator and optional notes; inconsistent chains withheld.","payroll",["payroll_id"])
    payroll_summary_metadata = {
        "get_payroll_records_summary": (
            "Primary comprehensive payroll-cohort summary across matching Draft, Approved and Paid records; saved calculations, payments, balances and recognized cost stay distinct.",
            "All matching record/employee and Draft/Approved/Paid counts, gross, deductions, net, cumulative paid, current balances and recognized cost, with bounded employee/status/run/period/branch/role groups."),
        "get_payroll_cost_summary": (
            "Recognized payroll-cost summary restricted to Approved/Paid records; defaults to approval date with period-end fallback (finance_recognition), not payment date.",
            "Approved/Paid matching records only: recognized gross-minus-ordinary-deductions cost, net, cumulative paid and current balances, with bounded employee/status/run/period/branch/role groups."),
        "get_outstanding_salaries_summary": (
            "Current outstanding salary summary restricted to Approved records with a positive net-minus-paid balance; period filters are not a historical as-of liability snapshot.",
            "Approved records with positive current balances only: record/employee counts, gross, deductions, net, cumulative paid and outstanding totals, with bounded employee/run/period/branch/role groups."),
        "get_payroll_status_summary": (
            "Status-focused alias over the same comprehensive cohort as get_payroll_records_summary; use for Draft/Approved/Paid and current unpaid, partial, outstanding or zero-net states.",
            "All matching Draft/Approved/Paid and current settlement-state counts and amounts, plus gross, deductions, net, cumulative paid, balances and recognized cost with bounded status and cohort groups."),
    }
    for identity in ("get_payroll_records_summary","get_payroll_cost_summary","get_outstanding_salaries_summary","get_payroll_status_summary"):
        description, returns = payroll_summary_metadata[identity]
        add(identity,"payroll_summary",{**HP_PAY_FILTERS,**HP_PAGING,**HP_GROUP_PAGES},HP_PAY_SUMMARY,[records,"admin_payroll_shared_scope_dates"],
            description, returns,"payroll")
    add("get_staff_payroll_summary","staff_payroll_summary",{**HP_PAY_FILTERS,**HP_PAGING,**HP_GROUP_PAGES},
        {"employee":HP_REF,"payroll":hp_envelope(HP_PAY_SUMMARY),"all_date_payments":HP_PAYMENT_TOTALS,"all_date_advances":HP_ADVANCE_TOTALS},[records,payments,advances],
        "One employee's scoped payroll cohort; payment/advance totals independently span all dates.",
        "Authorized branch-limited salary profile and payroll groups, plus explicitly all-date payment and open/applied advance activity; never employee-wide cross-branch totals.","payroll")
    add("get_payroll_dashboard_summary","dashboard",{**HP_PAGING,"payments_page":HP_ID,"profiles_page":HP_ID},
        {"today":TEXT,**{key:DECIMAL for key in ("payroll_cost_this_month","payroll_cost_this_year","pending_payroll","advances_dashboard_figure")},
        "payroll_enabled_profiles":INTEGER,"awaiting_payroll_record_count":INTEGER,"awaiting_distinct_employee_count":INTEGER,
        "awaiting_records":paged(HP_PAYROLL),"recent_payments":paged(HP_PAYMENT),"upcoming_profiles":paged(HP_CONFIGURATION)},["admin_payroll_dashboard"],
        "Faithful scoped dashboard definitions, including future period ends and misleading labels.",
        "Month/year lower-bound recognized cost, all-period Approved balances, enabled profiles, all issued advances since month start, bounded awaiting/payment/upcoming indicators.","payroll")
    add("list_salary_advances","advance_list",{**HP_ADVANCE_FILTERS,**HP_PAGING,"sort":choice(["id","-id","date","-date","amount","-amount"],"Advance order.")},
        paged(HP_ADVANCE)["properties"],[advances],"Issued advances by recorded date; Open/Applied means payroll linkage.",
        "Bounded employee/branch/date/amount/reason, current linkage and safe payroll references; separate from payments and actual recovery.","payroll")
    add("get_salary_advance_details","advance_details",{"advance_id":HP_ID,"include_private":BOOLEAN},
        {"advance":HP_ADVANCE,"notes":OPTIONAL_TEXT,"created_by":mp_nullable(HP_REF)},[advances],"One fully scoped advance; private notes only when explicitly requested.",
        "Authorized advance profile, linked payroll period, creator/timestamp and optional notes; linkage does not prove cash recovery.","payroll",["advance_id"])
    add("get_salary_advances_summary","advance_summary",{**HP_ADVANCE_FILTERS,**HP_PAGING,"trends_page":HP_ID},
        {"totals":HP_ADVANCE_TOTALS,"employees":paged(HP_ACTIVITY_GROUP),"trends":paged(HP_ACTIVITY_GROUP)},[advances],"Full issued, Open and Applied advances by advance date.",
        "Complete issued/open/applied counts and amounts plus bounded employees/daily trends; no inferred partial recovery or extra salary expense.","payroll")
    add("list_payroll_payments","payment_list",{**HP_PAYMENT_FILTERS,**HP_PAGING,"sort":choice(["id","-id","date","-date","amount","-amount"],"Payment order.")},
        paged(HP_PAYMENT)["properties"],[payments],"Recorded salary payment transactions filtered by payment date.",
        "Bounded payment identity, employee/branch/linked period, amount/method/date/creation time; private references omitted by default, not bank verification.","payroll")
    add("get_payroll_payment_details","payment_details",{"payment_id":HP_ID,"include_private":BOOLEAN},
        {"payment":HP_PAYMENT,"reference":OPTIONAL_TEXT,"notes":OPTIONAL_TEXT,"created_by":mp_nullable(HP_REF),"updated_at":TEXT},[payments],
        "One payment; payroll, employee, tenant and branch must all agree.","Authorized payment/period metadata, creator/timestamps and explicitly requested private reference/notes; no cross-branch parent fallback.","payroll",["payment_id"])
    add("get_payroll_payments_summary","payment_summary",{**HP_PAYMENT_FILTERS,**HP_PAGING,"methods_page":HP_ID,"trends_page":HP_ID},
        {"totals":HP_PAYMENT_TOTALS,**{key:paged(HP_ACTIVITY_GROUP) for key in ("employees","methods","trends")}},[payments],
        "Full recorded disbursements by payment date, not salary-period expense.","Complete payment count/amount and distinct employees/payrolls, bounded method/employee/day groups; payment count is not fully paid employee count.","payroll")
    add("get_payroll_advance_recovery_summary","recovery",{**HP_PAY_FILTERS,**HP_PAGING},
        {"payroll_totals":obj({"payroll_count":INTEGER,**{key:DECIMAL for key in ("linked_advance_amount","stored_advance_deductions","effective_net_reduction","excess_deductions")}}),
        "all_date_advances":HP_ADVANCE_TOTALS,"payrolls":paged(obj({"payroll":HP_PAYROLL_REF,"employee":HP_REF,
        **{key:DECIMAL for key in ("linked_advance_amount","stored_advance_deductions","effective_net_reduction","linked_minus_effective","excess_deductions")}}))},[records,advances],
        "Reconcile scoped payroll deductions, linked advances and net-floor effects; no cash-recovery claim.",
        "Payroll-cohort linked amounts versus saved deductions and expense-minus-net reduction, excess deductions and bounded records; all-date issued/open/applied advances stay separate.","payroll")
    return tuple(specs)


def definitions():
    from .reporting_tools import reporting_definitions
    return (contractor_definitions() + expense_definitions() + inventory_procurement_definitions()
            + menu_definitions() + orders_definitions() + hr_payroll_definitions()
            + reporting_definitions())


def register_tools(registry):
    for definition in definitions():
        registry.register(definition)
