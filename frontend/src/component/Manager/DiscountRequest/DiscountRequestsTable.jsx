import React from "react";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { useTranslation } from "react-i18next";
import StatusBadge from "../../../modules/shared/erp/components/StatusBadge";

export default function DiscountRequestsTable({
  requests,
  loading = false,
  actionLoading = null,
  onApprove,
  onReject,
  showApprovedBy = false,
}) {
  const { t } = useTranslation();
  const hasActions = Boolean(onApprove && onReject);
  const columns = [
    ["order", "inventory_manager.types.order"],
    ["table", "table.table"],
    ["customer", "table.customer"],
    ["original", "legacy.original_c0a8060f"],
    ["discount", "menu_item_sales.discount"],
    ["final", "legacy.final_672b22cc"],
    ["reason", "legacy.reason_f219cc06"],
    ["status", "table.status"],
    ["requestedBy", "legacy.requested_by_343959a4"],
    ...(showApprovedBy ? [["approvedBy", "legacy.approved_by_2b62a43b"]] : []),
    ["createdAt", "legacy.created_at_5db1542e"],
    ...(hasActions ? [["actions", "table.actions"]] : []),
  ];
  const statusLabels = {
    pending: t("stats.pending"),
    approved: t("inventory_manager.statuses.approved"),
    rejected: t("inventory_manager.statuses.rejected"),
  };

  const renderDate = (value) => {
    const date = value ? new Date(value) : null;
    if (!date || Number.isNaN(date.getTime())) return "—";
    return (
      <time dateTime={value} className="block text-xs tabular-nums">
        <span className="block">{date.toLocaleDateString()}</span>
        <span className="block theme-text-muted">
          {date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
        </span>
      </time>
    );
  };

  return (
    <div className="theme-table min-w-0 overflow-hidden" aria-busy={loading}>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[1100px] text-xs rtl:text-right ltr:text-left">
          <caption className="sr-only">{t("legacy.discount_requests_c1f68f1c")}</caption>
          <thead>
            <tr>
              {columns.map(([key, label]) => (
                <th key={key} scope="col" className="whitespace-nowrap">
                  {t(label)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={columns.length} className="text-center">
                  <span role="status" className="inline-flex items-center gap-2 py-4 theme-text-muted">
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    {t("legacy.loading_discount_requests_4b58612f")}
                  </span>
                </td>
              </tr>
            ) : requests.length ? (
              requests.map((request) => (
                <tr key={request.id} className="border-t border-[var(--theme-border)]">
                  <td className="whitespace-nowrap font-semibold theme-text-primary">
                    #{request.order_number}
                  </td>
                  <td className="whitespace-nowrap">{request.table_name || "—"}</td>
                  <td className="max-w-40 truncate" title={request.customer_name || ""}>
                    {request.customer_name || t("legacy.walk_in_801d866b")}
                  </td>
                  <td className="whitespace-nowrap tabular-nums">
                    {request.original_total} {t("labels.afn")}
                  </td>
                  <td className="whitespace-nowrap tabular-nums text-[var(--theme-warning-hover)]">
                    {request.discount_percent}%
                  </td>
                  <td className="whitespace-nowrap font-semibold tabular-nums text-[var(--theme-primary-hover)]">
                    {request.final_total} {t("labels.afn")}
                  </td>
                  <td className="max-w-44 truncate" title={request.reason || ""}>
                    {request.reason || "—"}
                  </td>
                  <td className="whitespace-nowrap">
                    <StatusBadge status={request.status} label={statusLabels[request.status] || request.status} />
                  </td>
                  <td className="max-w-36 truncate" title={request.requested_by_name || ""}>
                    {request.requested_by_name || "—"}
                  </td>
                  {showApprovedBy && (
                    <td className="max-w-36 truncate" title={request.approved_by_name || ""}>
                      {request.approved_by_name || "—"}
                    </td>
                  )}
                  <td className="whitespace-nowrap">{renderDate(request.created_at)}</td>
                  {hasActions && (
                    <td className="whitespace-nowrap">
                      {request.status === "pending" && (
                        <div className="flex items-center justify-end gap-1.5">
                          <button
                            type="button"
                            onClick={() => onApprove(request.id)}
                            disabled={actionLoading !== null}
                            className="theme-btn theme-btn-success h-7 gap-1 px-2 text-xs"
                            aria-label={`${t("inventory_manager.common.approve")} #${request.order_number}`}
                          >
                            {actionLoading === request.id ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                            ) : (
                              <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                            )}
                            {t("inventory_manager.common.approve")}
                          </button>
                          <button
                            type="button"
                            onClick={() => onReject(request.id)}
                            disabled={actionLoading !== null}
                            className="theme-btn theme-btn-danger h-7 gap-1 px-2 text-xs"
                            aria-label={`${t("inventory_manager.common.reject")} #${request.order_number}`}
                          >
                            <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                            {t("inventory_manager.common.reject")}
                          </button>
                        </div>
                      )}
                    </td>
                  )}
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={columns.length} className="text-center">
                  <p className="py-4 theme-text-muted">
                    {t("legacy.no_discount_requests_found_64c851d8")}
                  </p>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
