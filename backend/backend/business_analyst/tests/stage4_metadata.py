"""The only registry fields intentionally changed during Stage 4."""

STAGE4_METADATA_TOOL_IDS = frozenset({
    "get_menu_item_details",
    "get_menu_item_summary",
    "get_platter_details",
    "get_platter_summary",
    "get_orders_summary",
    "get_order_status_summary",
    "get_order_type_summary",
    "get_order_sales_summary",
    "get_order_charges_summary",
    "get_order_fulfillment_summary",
    "get_reservations_summary",
    "get_reservation_financial_summary",
    "get_reservation_guest_demand_summary",
    "get_staff_attendance_summary",
    "get_attendance_summary",
    "get_payroll_records_summary",
    "get_payroll_cost_summary",
    "get_outstanding_salaries_summary",
    "get_payroll_status_summary",
})

STAGE4_METADATA_FIELDS = frozenset({"description", "returns"})


def is_stage4_metadata_change(tool_id, field):
    return tool_id in STAGE4_METADATA_TOOL_IDS and field in STAGE4_METADATA_FIELDS
