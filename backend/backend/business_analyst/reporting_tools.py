"""Thin Business Analyst registrations for Phase 1 financial reporting."""
from functools import partial

from menu.selectors import menu_json_values
from system.selectors import FinancialReportingQueries, ReportingQueryError

from .errors import OperationError
from .registry import ToolDefinition


def obj(properties, required=None):
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties) if required is None else list(required),
    }


TEXT = {"type": "string"}
INTEGER = {"type": "integer"}
BOOLEAN = {"type": "boolean"}
AMOUNT = {"type": "string", "pattern": r"^-?\d+\.\d{2}$"}
NULL_AMOUNT = {"type": ["string", "null"], "pattern": r"^-?\d+\.\d{2}$"}
OPTIONAL_TEXT = {"type": ["string", "null"]}
DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
ARRAY_TEXT = {"type": "array", "items": TEXT}


def array(item):
    return {"type": "array", "items": item}


def choice(values, description):
    return {"type": "string", "enum": list(values), "description": description}


PERIOD_INPUTS = {
    "date_from": {**DATE, "description": "Inclusive Kabul business date."},
    "date_to": {**DATE, "description": "Inclusive Kabul business date."},
}

SCOPE = obj({
    "mode": {"const": "trusted_active_branch"},
    "restaurant_id": INTEGER,
    "branch": obj({"id": INTEGER, "name": TEXT}),
})
PERIOD = obj({"date_from": OPTIONAL_TEXT, "date_to": OPTIONAL_TEXT})


def envelope(fields):
    return obj({
        "report_type": TEXT,
        "scope": SCOPE,
        "currency": {"const": "AFN"},
        "timezone": {"const": "Asia/Kabul"},
        "as_of": TEXT,
        "period": PERIOD,
        "date_basis": TEXT,
        "calculation_basis": ARRAY_TEXT,
        "limitations": ARRAY_TEXT,
        **fields,
    })


METRICS = obj({
    "successful_order_revenue": AMOUNT,
    "estimated_cogs": AMOUNT,
    "estimated_gross_profit": AMOUNT,
    "gross_profit_margin": NULL_AMOUNT,
    "estimated_waste_cost": AMOUNT,
    "ordinary_operating_expenses": AMOUNT,
    "contractor_service_expense": AMOUNT,
    "payroll_expense": AMOUNT,
    "total_report_defined_costs": AMOUNT,
    "estimated_net_profit": AMOUNT,
    "estimated_net_profit_margin": NULL_AMOUNT,
})

COVERAGE = obj({
    "sold_line_count": INTEGER,
    "uncosted_sold_line_count": INTEGER,
    "missing_recipe_product_count": INTEGER,
    "inconsistent_recipe_count": INTEGER,
    "invalid_platter_component_count": INTEGER,
    "cogs_complete": BOOLEAN,
    "waste_cost_complete": BOOLEAN,
    "profit_estimate_complete": BOOLEAN,
    "excluded_unsafe_order_count": INTEGER,
    "legacy_price_fallback_line_count": INTEGER,
    "warnings": ARRAY_TEXT,
})

BREAKDOWN = obj({
    "groups": array(obj({"label": TEXT, "amount_afn": AMOUNT})),
    "total_groups": INTEGER,
    "other_amount_afn": AMOUNT,
})
BREAKDOWNS = obj({
    "ordinary_expenses": BREAKDOWN,
    "contractor_services": BREAKDOWN,
    "payroll_by_role": BREAKDOWN,
    "waste_by_ingredient": BREAKDOWN,
})

COST_CATEGORY = obj({
    "category": TEXT,
    "amount_afn": AMOUNT,
    "percent_of_available_report_defined_costs": NULL_AMOUNT,
    "percent_of_successful_revenue": NULL_AMOUNT,
    "complete": BOOLEAN,
})

OBLIGATION_CATEGORY = obj({
    "category": TEXT,
    "amount_afn": AMOUNT,
    "positive_account_count": INTEGER,
    "net_account_balance_afn": AMOUNT,
    "sum_positive_account_balances_afn": AMOUNT,
    "positive_invoice_remaining_afn": AMOUNT,
})
DETAIL = obj({"id": INTEGER, "name": TEXT, "amount_afn": AMOUNT})

OUTFLOW = obj({"category": TEXT, "amount_afn": AMOUNT})
METHOD = obj({"payment_method": TEXT, "transaction_count": INTEGER, "amount_afn": AMOUNT})
CASH_TREND = obj({
    "period_start": TEXT,
    "sales_based_inflow_proxy": AMOUNT,
    "supplier_payments": AMOUNT,
    "contractor_payments": AMOUNT,
    "salary_payments": AMOUNT,
    "salary_advances": AMOUNT,
    "ordinary_expenses_assumed_paid": AMOUNT,
    "known_or_assumed_outflows": AMOUNT,
    "inflow_proxy_less_outflows": AMOUNT,
})

PROFIT_TREND = obj({
    "period_start": TEXT,
    "successful_order_revenue": AMOUNT,
    "estimated_cogs": AMOUNT,
    "ordinary_operating_expenses": AMOUNT,
    "contractor_service_expense": AMOUNT,
    "payroll_expense": AMOUNT,
    "estimated_waste_cost": AMOUNT,
    "estimated_gross_profit": AMOUNT,
    "estimated_net_profit": AMOUNT,
    "profit_margin": NULL_AMOUNT,
    "cost_complete": BOOLEAN,
})

COMPARE_METRICS = list(FinancialReportingQueries.METRICS)
COMPARISON = obj({
    "metric": choice(COMPARE_METRICS, "Compatible period financial metric."),
    "unit": choice(["AFN", "percent"], "Metric unit."),
    "period_a_value": NULL_AMOUNT,
    "period_b_value": NULL_AMOUNT,
    "absolute_difference": NULL_AMOUNT,
    "percentage_change": NULL_AMOUNT,
    "direction": choice(["increase", "decrease", "unchanged", "undefined"], "Period B relative to Period A."),
    "coverage_notes": ARRAY_TEXT,
})

MEASURE = obj({"name": TEXT, "value": AMOUNT, "unit": TEXT, "date_basis": TEXT})
RECONCILIATION_COMPARISON = obj({
    "left_measure": TEXT,
    "right_measure": TEXT,
    "difference": AMOUNT,
    "expected_to_match": BOOLEAN,
    "explained_difference": TEXT,
    "remaining_unexplained_difference": NULL_AMOUNT,
})
SUPPORT = obj(
    {"label": TEXT, "amount_afn": AMOUNT, "count": INTEGER},
    required=["label"],
)


REPORTING_SOURCES = {
    "get_financial_performance_report": (
        "get_order_sales_summary", "get_menu_cost_estimates", "get_waste_summary",
        "get_expense_summary", "get_service_invoices_summary", "get_payroll_cost_summary",
    ),
    "get_financial_cost_breakdown": (
        "get_order_sales_summary", "get_menu_cost_estimates", "get_waste_summary",
        "get_expense_summary", "get_service_invoices_summary", "get_payroll_cost_summary",
    ),
    "get_financial_obligations_report": (
        "get_suppliers_summary", "get_contractor_summary", "get_outstanding_salaries_summary",
    ),
    "get_financial_cash_activity_report": (
        "get_order_sales_summary", "get_supplier_payments_summary",
        "get_contractor_payments_summary", "get_payroll_payments_summary",
        "get_salary_advances_summary", "get_expense_summary",
    ),
    "get_profit_trend_report": (
        "get_order_sales_summary", "get_menu_cost_estimates", "get_waste_summary",
        "get_expense_summary", "get_service_invoices_summary", "get_payroll_cost_summary",
    ),
    "compare_reporting_periods": (
        "get_order_sales_summary", "get_menu_cost_estimates", "get_waste_summary",
        "get_expense_summary", "get_service_invoices_summary", "get_payroll_cost_summary",
    ),
}


def reporting_source_tools(tool_id, parameters):
    if tool_id in REPORTING_SOURCES:
        return REPORTING_SOURCES[tool_id]
    if tool_id != "get_business_reconciliation_report":
        return None
    return {
        "order_revenue_vs_menu_sales": ("get_order_sales_summary", "get_menu_sales_summary"),
        "supplier_liabilities": ("get_suppliers_summary",),
        "contractor_liabilities": ("get_contractor_summary",),
        "payroll": (
            "get_payroll_cost_summary", "get_outstanding_salaries_summary",
            "get_payroll_payments_summary", "get_salary_advances_summary",
        ),
        "purchases_vs_inventory_movements": ("get_procurement_summary",),
    }.get(parameters.get("reconciliation_type"), ())


def _handler(identity, method):
    # Import lazily because tools.py owns the common authorization wrapper.
    from .tools import business_tool

    def handler(context, parameters):
        context.check_deadline()
        try:
            result = getattr(FinancialReportingQueries(
                principal=context.principal, operation=identity, parameters=parameters
            ), method)()
        except ReportingQueryError as exc:
            raise OperationError(exc.code) from None
        context.check_deadline()
        return menu_json_values(result)

    handler.__name__ = identity
    return business_tool(handler)


def reporting_definitions():
    docs = (
        "admin_reports_shared_period_rules",
        "admin_reports_finance_profit_cost",
        "admin_reports_finance_purchase_contractor_payroll",
        "admin_reports_finance_profit_flow_cash",
        "admin_reports_finance_detail_coverage",
    )
    specs = []

    def add(identity, method, parameters, output, knowledge, description, returns, required=()):
        specs.append(ToolDefinition(
            id=identity,
            domain="reporting",
            description=description,
            parameters=obj(parameters, required=required),
            output=envelope(output),
            knowledge_ids=tuple(knowledge),
            authorize=partial(_authorize, identity),
            handler=_handler(identity, method),
            returns=returns,
        ))

    add(
        "get_financial_performance_report", "performance", PERIOD_INPUTS,
        {"metrics": METRICS, "coverage": COVERAGE}, docs,
        "Complete period financial performance: successful revenue, estimated COGS/gross profit, waste, ordinary expense, contractor and recognized payroll cost, and estimated net profit with coverage warnings.",
        "Authorized active-branch financial metrics in AFN, report-defined total costs, gross/net margins, recipe-cost coverage and explicit management-estimate limitations; purchases and settlements are not double-counted.",
        required=("date_from", "date_to"),
    )
    add(
        "get_financial_cost_breakdown", "cost_breakdown",
        {**PERIOD_INPUTS, "detail_limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10}},
        {"categories": array(COST_CATEGORY), "total_available_report_defined_costs": AMOUNT,
         "successful_order_revenue": AMOUNT, "breakdowns": BREAKDOWNS, "coverage": COVERAGE}, docs,
        "Explain period cost distribution across estimated COGS/waste, saved-AFN ordinary expenses, contractor invoices and recognized payroll, with complete totals and bounded subcategories.",
        "Five non-overlapping cost categories with AFN amounts, shares of available costs and revenue, complete top subcategory aggregates with remainder amounts, and cost-data limitations.",
        required=("date_from", "date_to"),
    )
    obligations_docs = (
        "admin_procurement_payables", "admin_contractors_payables", "admin_payroll_records",
        "admin_reports_finance_purchase_contractor_payroll",
    )
    add(
        "get_financial_obligations_report", "obligations",
        {"include_details": {"type": "boolean", "default": False},
         "detail_limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10}},
        {"categories": array(OBLIGATION_CATEGORY), "combined_current_outstanding_obligations": AMOUNT,
         "details_included": BOOLEAN, "detail_limit": INTEGER,
         "details": obj({"suppliers": array(DETAIL), "contractors": array(DETAIL), "staff": array(DETAIL)})},
        obligations_docs,
        "Current supplier, contractor and approved salary obligations; no date filter because current balances cannot be reconstructed as historical snapshots.",
        "Current consolidated net-first supplier and contractor debt plus approved salary balances, separate account/invoice representations and optional bounded authorized counterparty details.",
    )
    cash_docs = (
        "admin_reports_shared_period_rules", "admin_reports_finance_profit_flow_cash",
        "admin_reports_finance_purchase_contractor_payroll", "admin_finance_expenses",
        "admin_payroll_payments", "admin_payroll_salary_advances",
    )
    add(
        "get_financial_cash_activity_report", "cash_activity",
        {**PERIOD_INPUTS, "group_by": {**choice(["day", "week", "month"], "Kabul periods; weeks start Monday; at most 120 complete groups."), "default": "month"}},
        {"sales_based_inflow_proxy": AMOUNT, "outflows": array(OUTFLOW),
         "total_known_or_assumed_outflows": AMOUNT, "inflow_proxy_less_outflows": AMOUNT,
         "payment_method_breakdowns": obj({"supplier_payments": array(METHOD), "contractor_payments": array(METHOD), "salary_payments": array(METHOD)}),
         "group_by": TEXT, "trends": array(CASH_TREND)}, cash_docs,
        "Period sales-based inflow proxy versus recorded supplier/contractor/salary/advance outflows and ordinary expenses assumed paid; never a verified cash-flow statement.",
        "Sales proxy, five separately counted outflow categories, total/difference, recorded payment-method aggregates and chronological reconciled trends with cash-collection limitations.",
        required=("date_from", "date_to"),
    )
    add(
        "get_profit_trend_report", "profit_trend",
        {**PERIOD_INPUTS, "group_by": {**choice(["day", "week", "month"], "Kabul periods; weeks start Monday; at most 120 complete groups."), "default": "month"}},
        {"group_by": TEXT, "totals": METRICS, "groups": array(PROFIT_TREND), "coverage": COVERAGE}, docs,
        "Chronological daily, Monday-weekly or monthly financial performance using the same metrics as the complete performance report.",
        "Zero-filled chronological groups for revenue, estimated COGS/gross/net profit, waste, ordinary/contractor/payroll expense and margin; group sums reconcile to full totals.",
        required=("date_from", "date_to"),
    )
    compare_inputs = {
        "period_a_date_from": DATE, "period_a_date_to": DATE,
        "period_b_date_from": DATE, "period_b_date_to": DATE,
        "metrics": {"type": "array", "items": choice(COMPARE_METRICS, "Comparable metric."),
                    "minItems": 1, "maxItems": len(COMPARE_METRICS), "uniqueItems": True},
    }
    add(
        "compare_reporting_periods", "compare_periods", compare_inputs,
        {"period_a": obj({"date_from": TEXT, "date_to": TEXT}),
         "period_b": obj({"date_from": TEXT, "date_to": TEXT}),
         "comparisons": array(COMPARISON), "period_a_coverage": COVERAGE, "period_b_coverage": COVERAGE}, docs,
        "Compare two explicit financial periods using a validated metric selection; differences are Period B minus Period A and zero baselines have undefined percentage change.",
        "For each selected compatible metric: A/B values, signed difference, percentage change or null at zero baseline, direction and coverage notes; current liabilities are excluded.",
        required=("period_a_date_from", "period_a_date_to", "period_b_date_from", "period_b_date_to"),
    )
    reconciliation_docs = docs + (
        "admin_dashboard_sales_meaning", "admin_procurement_payables",
        "admin_contractors_payables", "admin_payroll_records",
    )
    add(
        "get_business_reconciliation_report", "reconciliation",
        {"reconciliation_type": choice([
            "order_revenue_vs_menu_sales", "supplier_liabilities", "contractor_liabilities",
            "payroll", "purchases_vs_inventory_movements",
        ], "Focused related-measure reconciliation."), **PERIOD_INPUTS},
        {"reconciliation_type": TEXT, "measures": array(MEASURE),
         "comparisons": array(RECONCILIATION_COMPARISON), "supporting_breakdowns": array(SUPPORT),
         "data_quality_warnings": ARRAY_TEXT}, reconciliation_docs,
        "Reconcile one focused set of related financial measures without assuming every legitimate date/population difference is a defect.",
        "Named values and date bases, signed comparisons, known explanations, computable residuals, supporting counts/amounts and warnings; records are never corrected automatically.",
        required=("reconciliation_type",),
    )
    return tuple(specs)


def _authorize(tool_id, context, parameters):
    from .tools import authorize_tool
    return authorize_tool(tool_id, context, parameters)
