import React, { useCallback, useEffect, useState } from "react";
import { NavLink } from "react-router-dom";
import { TicketPercent } from "lucide-react";
import { useTranslation } from "react-i18next";
import instance from "../../../api/axiosInstance";
import DiscountRequestsTable from "../../Manager/DiscountRequest/DiscountRequestsTable";
import useDiscountSocket from "../../../hooks/useDiscoutSocket";
import PaginationControls from "../../ui/PaginationControls";
import PageHeader from "../../../modules/shared/erp/components/PageHeader";
import { getApiErrorMessage } from "../../../utils/apiError";

const PAGE_SIZE = 20;

export default function AdminDiscountsMain() {
  const { t } = useTranslation();
  const [requests, setRequests] = useState([]);
  const [loading, setLoading] = useState(true);
  const [actionLoading, setActionLoading] = useState(null);
  const [error, setError] = useState("");
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [pagination, setPagination] = useState({ count: 0, next: null, previous: null });

  const fetchPendingRequests = useCallback(async (targetPage = page) => {
    try {
      setLoading(true);
      setError("");
      const res = await instance.get("/orders/admin/discount-requests/pending/", {
        params: { page: targetPage, page_size: PAGE_SIZE, search: search || undefined },
      });
      const payload = Array.isArray(res.data)
        ? { results: res.data, count: res.data.length, next: null, previous: null }
        : res.data;
      if (!payload.results.length && targetPage > 1) {
        setPage(targetPage - 1);
        return;
      }
      setRequests(payload.results);
      setPagination({ count: payload.count, next: payload.next, previous: payload.previous });
    } catch (error) {
      setError(getApiErrorMessage(error, t("legacy.failed_to_fetch_discount_requests_please_try_again_d2a7c666")));
    } finally {
      setLoading(false);
    }
  }, [page, search, t]);

  useEffect(() => {
    fetchPendingRequests();
  }, [fetchPendingRequests]);

  const handleAction = async (id, action) => {
    if (actionLoading !== null) return;
    try {
      setActionLoading(id);
      setError("");
      await instance.patch(`/orders/discounts/${id}/approveOrReject/`, { action });
      await fetchPendingRequests();
    } catch (error) {
      setError(getApiErrorMessage(error, t("legacy.something_went_wrong_8d886c0b")));
    } finally {
      setActionLoading(null);
    }
  };

  const handleDiscountMessage = useCallback((data) => {
    if (["NEW_DISCOUNT_REQUEST", "DISCOUNT_APPROVED", "DISCOUNT_REJECTED"].includes(data.type)) {
      fetchPendingRequests();
    }
  }, [fetchPendingRequests]);
  useDiscountSocket(handleDiscountMessage);

  return (
    <section className="w-full min-w-0 space-y-4">
      <PageHeader
        icon={TicketPercent}
        title={t("legacy.discount_requests_c1f68f1c")}
        description={t("legacy.review_and_manage_pending_discount_approvals_b5997c7b")}
        actions={
          <>
            <span className="theme-badge theme-badge-warning">
              {pagination.count} {t("stats.pending")}
            </span>
            <NavLink
              to="/admin/dashboard/all-discount-requests"
              className="theme-btn theme-btn-outline h-8 px-3 text-xs"
            >
              {t("legacy.view_all_requests_c1ab1b65")}
            </NavLink>
          </>
        }
      />
      {error && (
        <div role="alert" className="rounded-lg border border-[var(--theme-danger)] bg-[var(--theme-danger-soft)] px-3 py-2 text-sm text-[var(--theme-danger-hover)]">
          {error}
        </div>
      )}
      <div className="theme-card flex flex-col gap-2 p-3 md:flex-row md:items-center">
        <input
          type="search"
          value={search}
          onChange={(event) => {
            setPage(1);
            setSearch(event.target.value);
          }}
          placeholder={t("legacy.search_order_table_customer_reason_d05d8939")}
          aria-label={t("legacy.search_order_table_customer_reason_d05d8939")}
          className="theme-input h-9 min-w-0 flex-1 px-3"
        />
        <button
          type="button"
          onClick={() => {
            setPage(1);
            setSearch("");
          }}
          className="theme-btn theme-btn-outline h-9 px-3"
        >
          {t("inventory_manager.common.reset")}
        </button>
      </div>
      <DiscountRequestsTable
        requests={requests}
        loading={loading}
        actionLoading={actionLoading}
        onApprove={(id) => handleAction(id, "approve")}
        onReject={(id) => handleAction(id, "reject")}
      />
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
