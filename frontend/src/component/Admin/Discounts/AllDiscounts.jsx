import React, { useCallback, useEffect, useState } from "react";
import { TicketPercent } from "lucide-react";
import { useTranslation } from "react-i18next";
import instance from "../../../api/axiosInstance";
import PaginationControls from "../../ui/PaginationControls";
import DiscountRequestsTable from "../../Manager/DiscountRequest/DiscountRequestsTable";
import PageHeader from "../../../modules/shared/erp/components/PageHeader";
import { getApiErrorMessage } from "../../../utils/apiError";

const PAGE_SIZE = 20;

export default function AllDiscounts() {
  const { t } = useTranslation();
  const [requests, setRequests] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [page, setPage] = useState(1);
  const [filters, setFilters] = useState({ search: "", status: "", start: "", end: "" });
  const [pagination, setPagination] = useState({ count: 0, next: null, previous: null });

  const getAllRequests = useCallback(async () => {
    try {
      setLoading(true);
      setError("");
      const res = await instance.get("orders/discount-requests", {
        params: {
          page,
          page_size: PAGE_SIZE,
          search: filters.search || undefined,
          status: filters.status || undefined,
          start: filters.start || undefined,
          end: filters.end || undefined,
        },
      });
      const payload = Array.isArray(res.data)
        ? { results: res.data, count: res.data.length, next: null, previous: null }
        : res.data;
      setRequests(payload.results);
      setPagination({ count: payload.count, next: payload.next, previous: payload.previous });
    } catch (error) {
      setError(getApiErrorMessage(error, t("legacy.failed_to_fetch_discount_requests_please_try_again_d2a7c666")));
    } finally {
      setLoading(false);
    }
  }, [page, filters, t]);

  useEffect(() => {
    getAllRequests();
  }, [getAllRequests]);

  const updateFilter = (field, value) => {
    setPage(1);
    setFilters((current) => ({ ...current, [field]: value }));
  };

  return (
    <section className="w-full min-w-0 space-y-4">
      <PageHeader
        icon={TicketPercent}
        title={t("legacy.all_discount_requests_75f16ff6")}
        description={t("legacy.manage_and_review_all_customer_discount_requests_f16dff9c")}
      />
      {error && (
        <div role="alert" className="rounded-lg border border-[var(--theme-danger)] bg-[var(--theme-danger-soft)] px-3 py-2 text-sm text-[var(--theme-danger-hover)]">
          {error}
        </div>
      )}
      <div className="theme-card grid gap-2 p-3 md:grid-cols-2 xl:grid-cols-[minmax(220px,2fr)_minmax(120px,1fr)_minmax(140px,1fr)_minmax(140px,1fr)_auto]">
        <input
          type="search"
          value={filters.search}
          onChange={(event) => updateFilter("search", event.target.value)}
          placeholder={t("legacy.search_order_table_customer_reason_d05d8939")}
          aria-label={t("legacy.search_order_table_customer_reason_d05d8939")}
          className="theme-input h-9 min-w-0 px-3"
        />
        <select
          value={filters.status}
          onChange={(event) => updateFilter("status", event.target.value)}
          aria-label={t("table.status")}
          className="theme-input h-9 min-w-0 px-3"
        >
          <option value="">{t("legacy.all_status_543fccc9")}</option>
          <option value="pending">{t("stats.pending")}</option>
          <option value="approved">{t("inventory_manager.statuses.approved")}</option>
          <option value="rejected">{t("inventory_manager.statuses.rejected")}</option>
        </select>
        <input
          type="date"
          value={filters.start}
          onChange={(event) => updateFilter("start", event.target.value)}
          aria-label={t("dashboard.sales_chart.start_date")}
          className="theme-input h-9 min-w-0 px-3"
        />
        <input
          type="date"
          value={filters.end}
          onChange={(event) => updateFilter("end", event.target.value)}
          aria-label={t("dashboard.sales_chart.end_date")}
          className="theme-input h-9 min-w-0 px-3"
        />
        <button
          type="button"
          onClick={() => {
            setPage(1);
            setFilters({ search: "", status: "", start: "", end: "" });
          }}
          className="theme-btn theme-btn-outline h-9 px-3"
        >
          {t("inventory_manager.common.reset")}
        </button>
      </div>
      <DiscountRequestsTable requests={requests} loading={loading} showApprovedBy />
      <PaginationControls
        page={page}
        count={pagination.count}
        hasNext={Boolean(pagination.next)}
        hasPrevious={Boolean(pagination.previous)}
        onPageChange={setPage}
        pageSize={PAGE_SIZE}
      />
    </section>
  );
}
