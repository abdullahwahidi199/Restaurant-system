"""Thin Business Analyst registrations for Phase 1 and Phase 2 reporting."""
from functools import partial

from menu.selectors import menu_json_values
from system.analytical_reporting import ALL_DIMENSIONS, METRIC_REGISTRY, AnalyticalReportQueries
from system.reporting_selectors import OperationalReportingQueries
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
OPEN_OBJECT = {"type": "object"}
ARRAY_OBJECT = {"type": "array", "items": OPEN_OBJECT}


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
NULL_INTEGER = {"type": ["integer", "null"]}
NULL_BOOLEAN = {"type": ["boolean", "null"]}
COMPARISON_COVERAGE = obj({
    "sold_line_count": INTEGER,
    "uncosted_sold_line_count": NULL_INTEGER,
    "missing_recipe_product_count": NULL_INTEGER,
    "inconsistent_recipe_count": NULL_INTEGER,
    "invalid_platter_component_count": NULL_INTEGER,
    "cogs_complete": NULL_BOOLEAN,
    "waste_cost_complete": NULL_BOOLEAN,
    "profit_estimate_complete": NULL_BOOLEAN,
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

COMPARE_METRICS = list(FinancialReportingQueries.COMPARISON_METRICS)
COMPARISON_VALUE = {"type": ["string", "integer", "null"], "pattern": r"^-?\d+\.\d{2}$"}
COMPARISON = obj({
    "metric": choice(COMPARE_METRICS, "Exact supported period metric identifier."),
    "unit": choice(["AFN", "percent", "count"], "Metric unit."),
    "period_a_value": COMPARISON_VALUE,
    "period_b_value": COMPARISON_VALUE,
    "absolute_difference": COMPARISON_VALUE,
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
    "get_order_peak_hours_report": ("get_orders_summary",),
    "get_menu_profitability_estimates": ("get_menu_sales_summary", "get_menu_cost_estimates"),
    "get_purchase_cost_intelligence_report": ("get_procurement_summary",),
    "get_inventory_cost_analysis_report": (
        "get_inventory_summary", "get_stock_movements_summary", "get_procurement_summary",
    ),
    "get_staff_performance_report": ("get_order_staff_activity_summary", "get_attendance_summary"),
    "get_reporting_data_quality": (
        "get_order_sales_summary", "get_menu_sales_summary", "get_menu_cost_estimates",
        "get_inventory_summary", "get_procurement_summary",
    ),
}

BRANCH_METRIC_SOURCES = {
    "successful_order_revenue": ("get_order_sales_summary",),
    "successful_order_count": ("get_order_sales_summary",),
    "average_successful_order_value": ("get_order_sales_summary",),
    "ordinary_expense": ("get_expense_summary",),
    "contractor_expense": ("get_service_invoices_summary",),
    "payroll_expense": ("get_payroll_cost_summary",),
    "estimated_cogs": ("get_order_sales_summary", "get_menu_cost_estimates"),
    "estimated_gross_profit": ("get_order_sales_summary", "get_menu_cost_estimates"),
    "estimated_net_profit": ("get_financial_performance_report",),
    "current_stock_value": ("get_inventory_summary",),
    "recorded_waste_cost": ("get_waste_summary",),
    "current_supplier_liabilities": ("get_suppliers_summary",),
    "current_contractor_liabilities": ("get_contractor_summary",),
    "current_outstanding_salaries": ("get_outstanding_salaries_summary",),
}


def _metric_sources(metric_ids):
    sources = []
    for metric_id in metric_ids:
        definition = METRIC_REGISTRY.get(metric_id)
        if definition is None:
            return ()
        sources.append(definition.permission_source)
        if definition.source == "menu":
            sources.append("get_menu_sales_summary")
        if definition.source == "financial" and metric_id in {"estimated_gross_profit", "estimated_net_profit"}:
            sources.append("get_financial_performance_report")
    return tuple(dict.fromkeys(sources))


def reporting_source_tools(tool_id, parameters):
    if tool_id == "compare_reporting_periods":
        selected = parameters.get("metrics") or FinancialReportingQueries.METRICS
        if selected and all(
            metric in FinancialReportingQueries.SALES_COMPARISON_METRICS
            for metric in selected
        ):
            return ("get_order_sales_summary",)
    if tool_id in REPORTING_SOURCES:
        return REPORTING_SOURCES[tool_id]
    if tool_id == "get_staff_compensation_report":
        sources = [
            "get_payroll_cost_summary", "get_outstanding_salaries_summary",
            "get_payroll_payments_summary", "get_salary_advances_summary",
        ]
        if parameters.get("include_operational_activity"):
            sources.extend(("get_order_staff_activity_summary", "get_attendance_summary"))
        return tuple(sources)
    if tool_id == "get_branch_comparison_report":
        return tuple(dict.fromkeys(
            source for metric_id in parameters.get("metrics", ())
            for source in BRANCH_METRIC_SOURCES.get(metric_id, ())
        ))
    if tool_id == "run_analytical_report":
        return _metric_sources(parameters.get("metrics", ()))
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


def _handler(identity, method, selector=FinancialReportingQueries):
    # Import lazily because tools.py owns the common authorization wrapper.
    from .tools import business_tool

    def handler(context, parameters):
        context.check_deadline()
        try:
            result = getattr(selector(
                principal=context.principal, operation=identity, parameters=parameters
            ), method)()
        except ReportingQueryError as exc:
            raise OperationError(exc.code) from None
        context.check_deadline()
        return menu_json_values(result)

    handler.__name__ = identity
    handler.selector_name = selector.__name__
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

    def add(identity, method, parameters, output, knowledge, description, returns, required=(),
            selector=FinancialReportingQueries):
        specs.append(ToolDefinition(
            id=identity,
            domain="reporting",
            description=description,
            parameters=obj(parameters, required=required),
            output=envelope(output),
            knowledge_ids=tuple(knowledge),
            authorize=partial(_authorize, identity),
            handler=_handler(identity, method, selector),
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
                    "minItems": 1, "maxItems": len(COMPARE_METRICS), "uniqueItems": True,
                    "description": "Optional exact metric IDs. Includes successful_order_revenue, successful_order_count and average_successful_order_value; omitted means all financial metrics."},
    }
    add(
        "compare_reporting_periods", "compare_periods", compare_inputs,
        {"period_a": obj({"date_from": TEXT, "date_to": TEXT}),
         "period_b": obj({"date_from": TEXT, "date_to": TEXT}),
         "comparisons": array(COMPARISON), "period_a_coverage": COMPARISON_COVERAGE,
         "period_b_coverage": COMPARISON_COVERAGE}, docs,
        "Compare required Period A (period_a_date_from/to) with required Period B (period_b_date_from/to) over inclusive Kabul dates. Optional metrics accepts only the listed exact IDs, including successful_order_revenue, successful_order_count and average_successful_order_value. Successful orders are current Completed/Delivered orders using the authoritative Orders calculation.",
        "For each selected metric: A/B values, signed Period-B-minus-Period-A difference, backend-calculated percentage change ((B-A)/abs(A)*100) or null at zero baseline, unit, direction and coverage notes. Current liabilities and branch arguments are unsupported; scope is the trusted active branch.",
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

    phase2_docs = (
        "admin_reports_shared_period_rules", "admin_reports_orders_cards",
        "admin_reports_menu_scope_cards", "admin_inventory_stock_movements",
        "admin_procurement_purchase_invoices", "admin_hr_attendance", "admin_payroll_records",
    )
    optional_period = {
        "date": {**DATE, "description": "One inclusive Kabul business date; mutually exclusive with range bounds."},
        **PERIOD_INPUTS,
    }
    page = {"page": {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}
    identifier = {"type": "integer", "minimum": 1}
    name = {"type": "string", "minLength": 1, "maxLength": 120}
    order_type = choice(["dine-in", "takeaway", "delivery"], "Stored order type.")
    order_status = choice([
        "pending", "in_progress", "ready", "completed", "cancelled", "served",
        "picked_up", "out_for_delivery", "delivered",
    ], "Current order status.")

    add(
        "get_order_peak_hours_report", "peak_hours",
        {**optional_period, "order_type": order_type, "status": order_status,
         "group_by": {**choice(["hour", "weekday", "hour_weekday"], "Primary demand grouping; all hour and weekday distributions are still returned."), "default": "hour"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 24, "default": 10}},
        {"filters": OPEN_OBJECT, "totals": OPEN_OBJECT, "hours": ARRAY_OBJECT, "weekdays": ARRAY_OBJECT,
         "order_types": ARRAY_OBJECT, "hour_weekday_combinations": ARRAY_OBJECT, "busiest": ARRAY_OBJECT},
        phase2_docs,
        "Order demand by Kabul creation hour and weekday, including zero hour buckets, current status/type counts and Completed/Delivered revenue.",
        "Full-period order totals plus 24 hourly buckets, seven weekday buckets, order-type distribution, optional hour/weekday combinations and bounded busiest-hour ranking.",
        selector=OperationalReportingQueries,
    )
    add(
        "get_menu_profitability_estimates", "menu_profitability",
        {**optional_period, "product_type": choice(["dish", "platter"], "Independently sold product type."),
         "product_id": identifier, "product_name": name, "category_id": identifier, "category_name": name,
         "minimum_sales_quantity": {"type": "integer", "minimum": 0, "default": 0},
         "complete_cost_only": {"type": "boolean", "default": False},
         "ranking": {**choice(["sales", "estimated_contribution", "estimated_margin", "quantity"], "Ranking over the complete qualifying population."), "default": "estimated_contribution"}, **page},
        {"ranking_metric": TEXT, "totals": OPEN_OBJECT, "results": ARRAY_OBJECT, "pagination": OPEN_OBJECT},
        phase2_docs,
        "Historical attributed menu sales combined with current recipe/component cost estimates; incomplete costs are never treated as zero or definitive profit.",
        "Complete qualifying totals and paginated dish/platter estimates with historical net revenue, current price/cost, applied COGS, contribution, margin, coverage and rank.",
        selector=OperationalReportingQueries,
    )
    add(
        "get_purchase_cost_intelligence_report", "purchase_cost_intelligence",
        {**optional_period, "ingredient_id": identifier, "ingredient_name": name,
         "supplier_id": identifier, "supplier_name": name,
         "status": choice(["draft", "unpaid", "partially_paid", "paid"], "Invoice status; omitted excludes drafts."),
         "group_by": {**choice(["ingredient", "supplier", "day", "month"], "Every group retains ingredient identity and stored unit."), "default": "ingredient"},
         "ranking": {**choice(["charges", "quantity", "unit_price"], "Descending group ranking."), "default": "charges"}, **page},
        {"group_by": TEXT, "totals": OPEN_OBJECT, "results": ARRAY_OBJECT, "pagination": OPEN_OBJECT},
        phase2_docs,
        "Historical purchase-line price intelligence using saved quantities, unit prices and charges, with supplierless activity and unit-safe weighted averages.",
        "Complete charges and quantities by stored unit plus paginated ingredient/supplier/period groups with weighted average and min/max recorded unit prices.",
        selector=OperationalReportingQueries,
    )
    add(
        "get_inventory_cost_analysis_report", "inventory_cost_analysis",
        {**optional_period, "ingredient_id": identifier, "ingredient_name": name, "unit": name,
         "ranking": {**choice(["current_value", "waste_quantity", "purchase_charges"], "Descending ingredient ranking."), "default": "current_value"}, **page},
        {"current": OPEN_OBJECT, "results": ARRAY_OBJECT, "pagination": OPEN_OBJECT},
        phase2_docs,
        "Current inventory valuation beside historical purchase, consumption, waste, adjustment and authorized transfer activity without reconstructing historical stock.",
        "Present-state stock totals and paginated ingredient activity with signed quantities, recorded historical waste cost and separately labeled current-cost waste estimate.",
        selector=OperationalReportingQueries,
    )
    add(
        "get_staff_performance_report", "staff_performance",
        {**optional_period, "employee_role": name,
         "ranking": {**choice(["order_count", "successful_order_count", "cancelled_order_count", "associated_successful_revenue"], "Role-association ranking metric."), "default": "order_count"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}},
        {"ranking_metric": TEXT, "associations": ARRAY_OBJECT, "association_population_count": INTEGER,
         "attendance": ARRAY_OBJECT},
        phase2_docs,
        "Role-specific created, received and delivery order associations plus recorded attendance; never infers preparation, collections, wages or hours worked.",
        "Bounded role-association rankings with counts/revenue and authorized attendance status counts, keeping each employee action role separate.",
        selector=OperationalReportingQueries,
    )
    add(
        "get_staff_compensation_report", "staff_compensation",
        {**optional_period, "employee_role": name,
         "include_operational_activity": {"type": "boolean", "default": False},
         "ranking": {**choice(["earned_payroll_expense", "approved_net_salary", "recorded_salary_payments", "current_outstanding_approved_salary", "issued_advances"], "Compensation measure ranking."), "default": "earned_payroll_expense"}, **page},
        {"totals": OPEN_OBJECT, "payroll_status_distribution": ARRAY_OBJECT, "results": ARRAY_OBJECT,
         "pagination": OPEN_OBJECT, "operational_activity": {"type": ["object", "null"]}},
        phase2_docs,
        "Authorized payroll expense, approved net salary, actual payments, advances and current outstanding salary kept as distinct measures, optionally beside descriptive activity.",
        "Complete compensation totals and paginated employee/role breakdowns with separate recognition/payment/current-balance semantics and optional non-causal activity context.",
        selector=OperationalReportingQueries,
    )
    branch_metrics = list(BRANCH_METRIC_SOURCES)
    add(
        "get_branch_comparison_report", "branch_comparison",
        {**optional_period,
         "branch_ids": {"type": "array", "items": identifier, "minItems": 1, "maxItems": 20, "uniqueItems": True},
         "all_branches": {"type": "boolean", "default": False},
         "metrics": {"type": "array", "items": choice(branch_metrics, "Authorized comparable metric."), "minItems": 1, "maxItems": 8, "uniqueItems": True},
         "ranking_metric": choice(branch_metrics, "One selected metric used for ranking.")},
        {"selected_metrics": ARRAY_TEXT, "ranking_metric": TEXT, "branches": ARRAY_OBJECT, "combined_totals": OPEN_OBJECT},
        phase2_docs,
        "Compare selected period and current-state metrics only across branches independently authorized to the current principal.",
        "Authorized per-branch metric rows, combined totals and ranking; unauthorized branch identities and inferred differences are never returned.",
        required=("date_from", "date_to", "metrics"), selector=OperationalReportingQueries,
    )
    add(
        "get_reporting_data_quality", "data_quality",
        {**optional_period, "example_limit": {"type": "integer", "minimum": 0, "maximum": 20, "default": 10}},
        {"finding_count": INTEGER, "findings": ARRAY_OBJECT},
        phase2_docs,
        "Read-only authorized reporting limitations: incomplete recipe costs, invalid current costs, unknown branch stock, expected draft exclusions and unavailable historical cost snapshots.",
        "Bounded findings with stable IDs, domain/severity, authorized counts/examples, affected metrics and whether calculation is incomplete or unavailable.",
        selector=OperationalReportingQueries,
    )

    analytical_filters = obj({
        "order_type": order_type, "order_status": order_status,
        "product_type": choice(["dish", "platter"], "Sold product type."),
        "product_id": identifier, "product_name": name, "category_id": identifier,
        "ingredient_id": identifier, "ingredient_name": name,
        "supplier_id": identifier, "supplier_name": name,
        "contractor_id": identifier, "contractor_name": name,
        "employee_role": name,
        "branch_ids": {"type": "array", "items": identifier, "minItems": 1, "maxItems": 20, "uniqueItems": True},
    }, required=())
    metric_ids = list(METRIC_REGISTRY)
    add(
        "run_analytical_report", "run",
        {**optional_period,
         "metrics": {"type": "array", "items": choice(metric_ids, "Approved metric ID; permissions are checked per metric."), "minItems": 1, "maxItems": 6, "uniqueItems": True},
         "dimensions": {"type": "array", "items": choice(ALL_DIMENSIONS, "Approved grouping dimension; metric compatibility is validated."), "maxItems": 2, "uniqueItems": True, "default": []},
         "filters": analytical_filters,
         "sort": obj({"metric": choice(metric_ids, "Requested metric used for row ordering."),
                      "direction": {**choice(["asc", "desc"], "Sort direction."), "default": "desc"}}, required=("metric",)),
         "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}},
        {"requested_metrics": ARRAY_TEXT, "dimensions": ARRAY_TEXT, "filters": OPEN_OBJECT,
         "metric_metadata": ARRAY_OBJECT, "totals": OPEN_OBJECT, "rows": ARRAY_OBJECT,
         "total_group_count": INTEGER, "returned_group_count": INTEGER, "truncated": BOOLEAN},
        phase2_docs,
        "Controlled multi-metric analytical report using the complete approved metric catalogue embedded in this schema; no raw fields, ORM, SQL, code or discovery call.",
        "Complete totals, bounded grouped rows, truncation status, source/date/permission/coverage metadata and explicit dimensions; independent domains aggregate before key-based combination.",
        required=("metrics",), selector=AnalyticalReportQueries,
    )
    return tuple(specs)


def _authorize(tool_id, context, parameters):
    from .tools import authorize_tool
    return authorize_tool(tool_id, context, parameters)
