"""Read-only HR/payroll projections with independent functional and record scope.

Never use employee_payroll_history(): that helper intentionally spans branches.
Never invoke generation, recalculation, approval or payment-status refresh here.
"""
from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.db.models import Count, DecimalField, Exists, F, OuterRef, Prefetch, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Greatest, TruncMonth
from django.utils import timezone
from knowledge.access import resolve_principal
from knowledge.errors import GatewayError
from menu.models import Station
from menu.selectors import KABUL, activity_dates, dated, policies_allow
from restaurants.branching import ALL_BRANCH_ACCESS_ROLES, user_has_all_branch_access
from .models import Attendance, Payroll, PayrollPayment, SalaryAdvance, Shift, Staff
from .payroll_services import money

ZERO = Decimal("0.00")
MONEY = DecimalField(max_digits=24, decimal_places=2)
RECOGNIZED = ("approved", "paid")


class HRQueryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def hr_operation_views(operation):
    from . import views as v
    directory = (v.staffApi.cls,)
    salary = (v.staffDetailsView, v.payrollView.cls)
    attendance = (v.recent_month_attendance.cls,)
    shifts = (v.shiftApi.cls,)
    payroll = (v.payrollView.cls,)
    payments = (v.payroll_payment_list_create.cls,) + payroll
    advances = (v.salary_advance_list_create.cls,) + payroll
    return {
        **{key: directory for key in ("list_staff", "get_staff_profile", "get_staff_roster_summary")},
        "get_staff_payroll_configuration": salary,
        "list_shifts": shifts, "get_shift_details": shifts + (v.ShiftDetailsView,), "get_shifts_summary": shifts,
        **{key: attendance for key in ("list_attendance_records", "get_staff_attendance_summary", "get_attendance_summary")},
        "get_payroll_eligibility_summary": (v.payroll_generate_view.cls,) + salary,
        **{key: payroll for key in ("list_payroll_records", "get_payroll_records_summary", "get_payroll_cost_summary", "get_outstanding_salaries_summary", "get_payroll_status_summary")},
        "get_payroll_record_details": (v.PayrollDetailsView,) + payments + advances,
        "get_staff_payroll_summary": (v.staff_payroll_history_view.cls,) + payroll + payments + advances,
        "get_payroll_dashboard_summary": (v.payroll_dashboard_view.cls,) + salary + payments + advances,
        "list_salary_advances": advances, "get_salary_advance_details": advances + (v.SalaryAdvanceDetailsView,),
        "get_salary_advances_summary": advances,
        **{key: payments for key in ("list_payroll_payments", "get_payroll_payment_details", "get_payroll_payments_summary")},
        "get_payroll_advance_recovery_summary": payroll + advances,
    }.get(operation, ())


def authorize_hr(principal, operation):
    try:
        user = get_user_model().objects.select_related("staff_profile__restaurant__subscription", "staff_profile__active_branch").get(pk=principal.user_id)
        if not principal.staff_id or resolve_principal(user).binding != principal.binding:
            raise HRQueryError("PERMISSION_DENIED")
    except (get_user_model().DoesNotExist, GatewayError, ValueError):
        raise HRQueryError("PERMISSION_DENIED") from None
    if not policies_allow(user, hr_operation_views(operation)):
        raise HRQueryError("PERMISSION_DENIED")
    return user


def payroll_values(qs):
    return qs.annotate(earned_cost=Greatest(F("gross_salary") - F("deductions"), Value(ZERO), output_field=MONEY),
        current_remaining=Greatest(F("net_salary") - F("amount_paid"), Value(ZERO), output_field=MONEY))


def total(field, condition=None):
    return Coalesce(Sum(field, filter=condition), Value(ZERO), output_field=MONEY)


def on_dates(qs, field, start, end):
    if start:
        qs = qs.filter(**{field + "__gte": start})
    if end:
        qs = qs.filter(**{field + "__lte": end})
    return qs


class HRPayrollQueries:
    def __init__(self, *, principal, operation, parameters):
        self.user = authorize_hr(principal, operation)
        self.actor, self.p, self.operation = self.user.staff_profile, dict(parameters), operation
        self.restaurant_id = int(principal.restaurant_id)
        self.start, self.end = activity_dates(self.p)
        self.hire_start, self.hire_end = activity_dates({key: self.p[source] for key,source in
            (("date_from","hire_date_from"),("date_to","hire_date_to")) if source in self.p})
        if (self.start or self.end) and operation in {"list_staff","get_staff_profile","get_staff_roster_summary","get_staff_payroll_configuration",
                "list_shifts","get_shift_details","get_shifts_summary","get_payroll_eligibility_summary","get_payroll_dashboard_summary"}:
            raise HRQueryError("INVALID_PARAMETERS")
        available = self.actor.get_available_branches().filter(restaurant_id=self.restaurant_id, is_active=True)
        if self.p.get("all_branches"):
            if self.p.get("requested_branch_id") or self.actor.is_branch_admin or not user_has_all_branch_access(self.user):
                raise HRQueryError("PERMISSION_DENIED")
            self.branches, self.selected = available, None
        else:
            identity = self.p.get("requested_branch_id", int(principal.branch_id))
            self.selected = available.filter(pk=identity).first()
            if not self.selected or not self.actor.can_access_branch(self.selected):
                raise HRQueryError("PERMISSION_DENIED")
            self.branches = available.filter(pk=self.selected.pk)
        from . import views as v
        self.can_salary = policies_allow(self.user, (v.staffDetailsView, v.payrollView.cls))
        self.can_payroll = policies_allow(self.user, (v.payrollView.cls,))
        self.can_payment = self.can_payroll and policies_allow(self.user, (v.payroll_payment_list_create.cls,))
        self.can_advance = self.can_payroll and policies_allow(self.user, (v.salary_advance_list_create.cls,))
        self.can_attendance = policies_allow(self.user, (v.recent_month_attendance.cls,))
        membership = Staff.branches.through.objects.filter(staff_id=OuterRef("pk"), branch_id__in=self.branches.values("pk"))
        self.roster = Staff.objects.filter(restaurant_id=self.restaurant_id).filter(Exists(membership) | Q(role__in=ALL_BRANCH_ACCESS_ROLES))
        if self.actor.is_branch_admin:
            self.roster = self.roster.filter(Exists(membership)).filter(Q(pk=self.actor.pk) | ~Q(role__in=v.BRANCH_ADMIN_RESTRICTED_USER_ROLES))
        self.assigned_people = self.roster.filter(Exists(membership))
        self.shifts = Shift.objects.filter(restaurant_id=self.restaurant_id, branch_id__in=self.branches.values("pk"))
        self.stations = Station.objects.filter(restaurant_id=self.restaurant_id).filter(Q(branch_id__in=self.branches.values("pk")) | Q(branch__isnull=True))
        exact_membership = Staff.branches.through.objects.filter(staff_id=OuterRef("staff_id"), branch_id=OuterRef("branch_id"))
        def owned(model):
            return model.objects.filter(restaurant_id=self.restaurant_id, branch_id__in=self.branches.values("pk"))
        def chain(qs):
            return qs.filter(staff_id__in=self.assigned_people.values("pk"), staff__restaurant_id=self.restaurant_id).filter(Exists(exact_membership))
        self.payroll_raw = owned(Payroll) if self.can_payroll else Payroll.objects.none()
        parents = chain(self.payroll_raw)
        # Stored cumulative paid/deductions can already incorporate unsafe child
        # amounts. Withhold the entire affected parent; never reconstruct it by
        # silently replacing stored figures with a different balance formula.
        bad_payments = PayrollPayment.objects.filter(payroll_id=OuterRef("pk")).exclude(
            restaurant_id=OuterRef("restaurant_id"), branch_id=OuterRef("branch_id"), staff_id=OuterRef("staff_id"))
        bad_advances = SalaryAdvance.objects.filter(applied_to_id=OuterRef("pk")).exclude(
            restaurant_id=OuterRef("restaurant_id"), branch_id=OuterRef("branch_id"), staff_id=OuterRef("staff_id"))
        self.payrolls = parents.exclude(Exists(bad_payments)).exclude(Exists(bad_advances))
        self.payment_raw = owned(PayrollPayment) if self.can_payment else PayrollPayment.objects.none()
        self.payments = chain(self.payment_raw).filter(payroll_id__in=self.payrolls.values("pk"),
            payroll__staff_id=F("staff_id"), payroll__restaurant_id=F("restaurant_id"), payroll__branch_id=F("branch_id"))
        self.advance_raw = owned(SalaryAdvance) if self.can_advance else SalaryAdvance.objects.none()
        self.advances = chain(self.advance_raw).filter(Q(applied_to__isnull=True) | Q(applied_to_id__in=self.payrolls.values("pk"),
            applied_to__staff_id=F("staff_id"), applied_to__restaurant_id=F("restaurant_id"), applied_to__branch_id=F("branch_id")))
        self.advances = self.advances.annotate(visible_creator_name=Subquery(
            self.roster.filter(pk=OuterRef("created_by_id")).values("name")[:1]))
        self.attendance_raw = owned(Attendance) if self.can_attendance else Attendance.objects.none()
        self.attendance = chain(self.attendance_raw).filter(Q(shift__isnull=True) | Q(shift_id__in=self.shifts.values("pk"), shift__branch_id=F("branch_id")))

    def ref(self, record, label="name"):
        return {"id": record.pk, "name": str(getattr(record, label))}

    def meta(self, basis, *quality_kinds):
        excluded = {}
        for kind in quality_kinds:
            raw, safe = {"payroll": (self.payroll_raw, self.payrolls), "payment": (self.payment_raw, self.payments),
                "advance": (self.advance_raw, self.advances), "attendance": (self.attendance_raw, self.attendance)}[kind]
            excluded[kind] = raw.exclude(pk__in=safe.values("pk")).count()
        return {"currency": "AFN", "timezone": "Asia/Kabul", "as_of": timezone.now(),
            "scope": {"mode": "all_authorized_branches" if self.selected is None else "selected_authorized_branch",
                "branch": self.ref(self.selected) if self.selected else None, "branch_count": self.branches.count()},
            "date_basis": basis, "period": {"from": self.start, "to": self.end},
            "excluded_inconsistent_records": {key: excluded.get(key) for key in ("payroll", "payment", "advance", "attendance")},
            "unattributed_records_included": False,
            "limitations": ["Current records/balances, not historical as-of snapshots. Excluded counts cover owned records in the selected scope, before search/date filters."]}

    def check_object(self, record):
        request = SimpleNamespace(user=self.user, method="GET", query_params={}, GET={})
        for cls in hr_operation_views(self.operation):
            view = cls()
            view.request, view.args, view.kwargs = request, (), {}
            if not all(p.has_object_permission(request, view, record) for p in view.get_permissions()):
                raise HRQueryError("PERMISSION_DENIED")

    def choose(self, qs, kind, name_field="name"):
        identity, name = self.p.get(kind + "_id"), self.p.get(kind + "_name")
        if not identity and not name:
            raise HRQueryError("INVALID_PARAMETERS")
        if identity:
            qs = qs.filter(pk=identity)
        if name:
            exact = qs.filter(**{name_field + "__iexact": name})
            qs = exact if exact.exists() else qs.filter(**{name_field + "__icontains": name})
        rows = list(qs[:2])
        if len(rows) != 1:
            raise HRQueryError("AMBIGUOUS_RECORD" if rows else "RECORD_NOT_AVAILABLE")
        self.check_object(rows[0])
        return rows[0]

    def page(self, qs, mapper, key="page", sort="pk"):
        page, size = self.p.get(key, self.p.get("page", 1)), self.p.get("page_size", 10)
        count = qs.count()
        fields = list(sort) if isinstance(sort, tuple) else [sort]
        if not qs.query.group_by:
            fields.append("pk")
        return {"results": [mapper(row) for row in qs.order_by(*fields)[(page-1)*size:page*size]],
            "pagination": {"page": page, "page_size": size, "total": count, "has_more": page*size<count}}

    def people_filter(self, qs, relation="staff__"):
        if "employee_id" in self.p:
            qs = qs.filter(**{relation + "id": self.p["employee_id"]})
        if self.p.get("employee_name"):
            qs = qs.filter(**{relation + "name__icontains": self.p["employee_name"]})
        if "employee_role" in self.p:
            qs = qs.filter(**{relation + "role": self.p["employee_role"]})
        return qs

    def people(self):
        qs = self.people_filter(self.roster, "")
        for key, field in (("employment_status", "status"),):
            if key in self.p:
                qs = qs.filter(**{field: self.p[key]})
        if "shift_id" in self.p:
            qs = qs.filter(shift_id__in=self.shifts.filter(pk=self.p["shift_id"]).values("pk"))
        if "shift_name" in self.p:
            qs = qs.filter(shift_id__in=self.shifts.filter(shift_type__icontains=self.p["shift_name"]).values("pk"))
        if "payroll_enabled" in self.p:
            if not self.can_salary:
                raise HRQueryError("PERMISSION_DENIED")
            qs = qs.filter(is_payroll_active=self.p["payroll_enabled"],pk__in=self.assigned_people.values("pk"))
        qs = on_dates(qs, "hire_date", self.hire_start, self.hire_end)
        qs = qs.annotate(visible_shift_name=Subquery(self.shifts.filter(pk=OuterRef("shift_id")).values("shift_type")[:1]))
        memberships=Staff.branches.through.objects.filter(staff_id=OuterRef("pk"),branch_id__in=self.branches.values("pk")).order_by().values("staff_id").annotate(value=Count("pk"))
        qs=qs.annotate(visible_branch_count=Coalesce(Subquery(memberships.values("value")[:1]),Value(0)))
        fields = ["id", "name", "role", "custom_role", "status", "hire_date", "shift_id", "restaurant_id"]
        if self.can_salary:
            fields += ["salary_type", "payroll_base_salary", "payroll_allowances", "payroll_deductions", "overtime_rate", "payment_day", "is_payroll_active"]
        page,size=self.p.get("branches_page",1),self.p.get("page_size",10)
        return qs.only(*fields).prefetch_related(Prefetch("branches", queryset=self.branches.order_by("pk")[(page-1)*size:page*size], to_attr="visible_branches"))

    def configuration(self, employee):
        return {"employee": self.ref(employee), "employment_status": employee.status, "salary_type": employee.salary_type,
            "base_rate": employee.payroll_base_salary, "recurring_allowances": employee.payroll_allowances,
            "recurring_deductions": employee.payroll_deductions, "overtime_rate": employee.overtime_rate,
            "payment_day": employee.payment_day, "payroll_enabled": employee.is_payroll_active}

    def person_record(self, employee):
        branches = employee.visible_branches
        size = self.p.get("page_size", 10)
        return {"employee": self.ref(employee), "role": employee.role, "custom_role": employee.custom_role,
            "employment_status": employee.status, "hire_date": employee.hire_date,
            "shift": {"id": employee.shift_id, "name": employee.visible_shift_name} if employee.visible_shift_name is not None else None,
            "shift_reference_withheld": bool(employee.shift_id and employee.visible_shift_name is None),
            "branches": {"results": [self.ref(b) for b in branches], "pagination": {"page": self.p.get("branches_page",1), "page_size": size,
                "total": employee.visible_branch_count, "has_more": self.p.get("branches_page",1)*size<employee.visible_branch_count}},
            "salary_configuration_accessible": bool(self.can_salary and employee.visible_branch_count), "payroll_enabled": employee.is_payroll_active if self.can_salary and employee.visible_branch_count else None}

    def staff_list(self):
        return {**self.meta("Current roster; optional explicit hire-date bounds"), **self.page(self.people(), self.person_record, sort=self.p.get("sort", "name"))}

    def staff_profile(self):
        person = self.choose(self.people(), "employee")
        stations = self.stations.filter(assigned_staff=person)
        return {**self.meta("Current scoped profile; employee-wide histories are not fetched"), "staff": self.person_record(person),
            "salary_configuration": self.configuration(person) if self.can_salary and self.assigned_people.filter(pk=person.pk).exists() else None,
            "stations": self.page(stations, self.ref)}

    def staff_configuration(self):
        person = self.choose(self.people().filter(pk__in=self.assigned_people.values("pk")), "employee")
        return {**self.meta("Current agreed salary/rate, not earnings, net pay or payments"), "configuration": self.configuration(person)}

    def roster_summary(self):
        qs = self.people()
        groups = qs.values("role", "status").annotate(count=Count("pk"))
        return {**self.meta("Current employment status, not a headcount history"), "staff_count": qs.count(),
            "status_counts": [{"status": status, "count": qs.filter(status=status).count()} for status in ("Active", "Inactive", "Resigned")],
            "groups": self.page(groups, lambda row: {"role": row["role"], "employment_status": row["status"], "count": row["count"]}, sort=("role","status")),
            "with_visible_shift_count": qs.filter(visible_shift_name__isnull=False).count(),
            "eligible_count": qs.filter(status="Active", is_payroll_active=True, pk__in=self.assigned_people.values("pk")).count() if self.can_salary else None}

    def shift_queryset(self):
        qs = self.shifts
        if "shift_id" in self.p:
            qs = qs.filter(pk=self.p["shift_id"])
        if "shift_name" in self.p:
            qs = qs.filter(shift_type__icontains=self.p["shift_name"])
        count = self.roster.filter(shift_id=OuterRef("pk")).order_by().values("shift_id").annotate(value=Count("pk"))
        return qs.annotate(assigned_count=Coalesce(Subquery(count.values("value")[:1]), Value(0)))

    def shift_record(self, shift):
        def seconds(t):
            return t.hour*3600+t.minute*60+t.second
        duration = (seconds(shift.end_time)-seconds(shift.start_time)) % 86400
        return {"shift": self.ref(shift, "shift_type"), "branch": self.ref(shift.branch), "start_time": shift.start_time.isoformat(),
            "end_time": shift.end_time.isoformat(), "configured_minutes": Decimal(duration)/60, "overnight": shift.end_time<shift.start_time,
            "assigned_staff_count": shift.assigned_count}

    def shift_list(self):
        return {**self.meta("Current configured shift times, not measured hours worked"), **self.page(self.shift_queryset().select_related("branch"), self.shift_record)}

    def shift_details(self):
        shift = self.choose(self.shift_queryset().select_related("branch"), "shift", "shift_type")
        return {**self.meta("Current shift assignment"), "shift": self.shift_record(shift), "staff": self.page(self.people().filter(shift=shift), self.person_record)}

    def shifts_summary(self):
        shifts = self.shift_queryset()
        people = self.roster.filter(shift_id__in=shifts.values("pk"))
        return {**self.meta("Current assignment, not attendance"), "shift_count": shifts.count(), "distinct_assigned_staff_count": people.count(),
            "assignment_count": people.count(), "unassigned_or_inaccessible_shift_staff_count": self.roster.exclude(shift_id__in=self.shifts.values("pk")).count(),
            "shifts": self.page(shifts.select_related("branch"), self.shift_record)}

    def eligibility(self):
        qs = self.people()
        eligible = qs.filter(status="Active", is_payroll_active=True, pk__in=self.assigned_people.values("pk"))
        groups = eligible.values("salary_type").annotate(count=Count("pk"))
        def record(person):
            reasons = []
            if person.status != "Active": reasons.append("Employment status is not Active.")
            if not person.is_payroll_active: reasons.append("Payroll is disabled.")
            if not person.visible_branch_count: reasons.append("No explicit assignment in the selected branch scope.")
            return {"employee": self.ref(person), "eligible": not reasons, "reasons": reasons}
        return {**self.meta("Wizard eligibility: Active employment, payroll enabled, explicit authorized branch assignment; no generation"),
            "eligible_count": eligible.count(), "ineligible_count": qs.exclude(pk__in=eligible.values("pk")).count(),
            "salary_types": [{"salary_type": row["salary_type"], "count": row["count"]} for row in groups], "employees": self.page(qs, record)}

    def attendance_queryset(self):
        qs = self.people_filter(self.attendance)
        if "attendance_id" in self.p: qs = qs.filter(pk=self.p["attendance_id"])
        if "shift_id" in self.p: qs = qs.filter(shift_id=self.p["shift_id"])
        if "attendance_status" in self.p: qs = qs.filter(status=self.p["attendance_status"])
        return on_dates(qs, "date", self.start, self.end).select_related("staff", "shift", "branch")

    def attendance_record(self, row):
        return {"id": row.pk, "employee": self.ref(row.staff), "date": row.date, "status": row.status,
            "shift": self.ref(row.shift, "shift_type") if row.shift else None, "branch": self.ref(row.branch)}

    def attendance_list(self):
        return {**self.meta("Attendance.date; only saved entries, no presumed Present/Absent", "attendance"),
            **self.page(self.attendance_queryset(), self.attendance_record, sort=self.p.get("sort", "-date"))}

    def attendance_counts(self, qs):
        result = qs.aggregate(record_count=Count("pk"), present=Count("pk", filter=Q(status="Present")),
            absent=Count("pk", filter=Q(status="Absent")), leave=Count("pk", filter=Q(status="Leave")),
            distinct_dates=Count("date", distinct=True), distinct_employees=Count("staff_id", distinct=True))
        denominator = result["present"]+result["absent"]+result["leave"]
        result["present_percentage"] = money(Decimal(result["present"])*100/denominator) if denominator else ZERO
        return result

    def attendance_summary(self):
        qs = self.attendance_queryset()
        if self.operation == "get_staff_attendance_summary":
            person = self.choose(self.people(), "employee")
            qs = qs.filter(staff=person)
        def group(fields, key, date_group=False):
            source = qs.annotate(month=TruncMonth("date")) if date_group else qs
            rows = source.values(*fields).annotate(count=Count("pk"), present=Count("pk", filter=Q(status="Present")),
                absent=Count("pk", filter=Q(status="Absent")), leave=Count("pk", filter=Q(status="Leave")))
            def record(row):
                known = row["present"]+row["absent"]+row["leave"]
                return {"label": str(row[fields[-1]]) if row[fields[-1]] is not None else "unassigned",
                    "id": row[fields[0]] if fields[0].endswith("_id") else None, "record_count": row["count"],
                    "present": row["present"], "absent": row["absent"], "leave": row["leave"],
                    "present_percentage": money(Decimal(row["present"])*100/known) if known else ZERO}
            return self.page(rows, record, key, tuple(fields))
        return {**self.meta("Attendance.date; percentages count saved shift records, not days or worked hours", "attendance"),
            "totals": self.attendance_counts(qs), "employees": group(("staff_id","staff__name"), "page"),
            "shifts": group(("shift_id","shift__shift_type"), "shifts_page"),
            "trends": group(("month",), "trends_page", True) if self.p.get("group_by")=="month" else group(("date",), "trends_page"),
            "records": self.page(qs, self.attendance_record, "records_page", "-date") if self.p.get("include_records") else self.empty_page()}

    def empty_page(self):
        return {"results": [], "pagination": {"page": 1, "page_size": self.p.get("page_size",10), "total": 0, "has_more": False}}

    def period_filter(self, qs):
        basis = self.p.get("date_basis", "finance_recognition" if self.operation=="get_payroll_cost_summary" else "period_overlap")
        if basis == "period_overlap":
            if self.start: qs = qs.filter(period_end__gte=self.start)
            if self.end: qs = qs.filter(period_start__lte=self.end)
        elif basis == "period_end":
            qs = on_dates(qs, "period_end", self.start, self.end)
        elif basis in ("generated", "approved"):
            qs = dated(qs, "generated_at" if basis=="generated" else "approved_at", self.p)
        elif basis == "finance_recognition":
            qs = qs.filter(pk__in=dated(qs.filter(approved_at__isnull=False), "approved_at", self.p).values("pk")) | on_dates(qs.filter(approved_at__isnull=True), "period_end", self.start, self.end)
        else:
            raise HRQueryError("INVALID_PARAMETERS")
        return qs

    def payroll_queryset(self, *, period=True):
        qs = self.people_filter(self.payrolls)
        for key, field in (("payroll_id","pk"),("payroll_status","status"),("run_type","period_type")):
            if key in self.p: qs = qs.filter(**{field:self.p[key]})
        if period: qs = self.period_filter(qs)
        if "settlement" in self.p:
            qs = payroll_values(qs)
            condition = {"unpaid": Q(status="approved", net_salary__gt=0, amount_paid__lte=0),
                "partial": Q(status="approved", amount_paid__gt=0, current_remaining__gt=0),
                "outstanding": Q(status="approved", current_remaining__gt=0), "zero_net": Q(net_salary=0)}[self.p["settlement"]]
            qs = qs.filter(condition)
        return payroll_values(qs).select_related("staff", "branch")

    def payroll_record(self, row):
        return {"id": row.pk, "employee": self.ref(row.staff), "branch": self.ref(row.branch), "run_type": row.period_type,
            "period_start": row.period_start, "period_end": row.period_end, "status": row.status,
            **{field: getattr(row,field) for field in ("base_salary","allowances","bonuses","overtime_hours","overtime_rate","overtime_amount",
                "gross_salary","deductions","advance_deductions","net_salary","amount_paid","generated_at","approved_at","paid_at")},
            "expense_amount": row.expense_amount, "remaining_balance": row.remaining_balance,
            "recognized_expense": row.expense_amount if row.status in RECOGNIZED else ZERO}

    def payroll_list(self):
        return {**self.meta(self.p.get("date_basis","period_overlap")+"; balances include all recorded payment dates", "payroll"),
            **self.page(self.payroll_queryset(), self.payroll_record, sort=self.p.get("sort","-period_start"))}

    def payroll_details(self):
        row = self.choose(self.payroll_queryset(period=False), "payroll")
        return {**self.meta("Selected current payroll; all-date linked histories", "payroll","payment","advance"), "payroll": self.payroll_record(row),
            "created_by":self.creator(row.created_by_id),"notes":row.notes if self.p.get("include_private") else None,
            "payments": self.page(self.payments.filter(payroll=row).select_related("staff","payroll","branch"), self.payment_record, "payments_page", "-date"),
            "advances": self.page(self.advances.filter(applied_to=row).select_related("staff","applied_to","branch"), self.advance_record, "advances_page", "-date")}

    def payroll_totals(self, qs):
        qs = payroll_values(qs)
        raw = qs.aggregate(record_count=Count("pk"), employee_count=Count("staff_id",distinct=True),
            draft_count=Count("pk",filter=Q(status="draft")), approved_count=Count("pk",filter=Q(status="approved")), paid_count=Count("pk",filter=Q(status="paid")),
            gross=total("gross_salary"), ordinary_deductions=total("deductions"), advance_deductions=total("advance_deductions"),
            net=total("net_salary"), cumulative_paid=total("amount_paid"), calculated_remaining=total("current_remaining"),
            draft_gross=total("gross_salary",Q(status="draft")), draft_net=total("net_salary",Q(status="draft")),
            recognized_expense=total("earned_cost",Q(status__in=RECOGNIZED)), recognized_net=total("net_salary",Q(status__in=RECOGNIZED)),
            approved_outstanding=total("current_remaining",Q(status="approved")),
            outstanding_record_count=Count("pk",filter=Q(status="approved",current_remaining__gt=0)),
            outstanding_employee_count=Count("staff_id",distinct=True,filter=Q(status="approved",current_remaining__gt=0)),
            unpaid_approved_count=Count("pk",filter=Q(status="approved",net_salary__gt=0,amount_paid__lte=0)),
            partially_paid_approved_count=Count("pk",filter=Q(status="approved",amount_paid__gt=0,current_remaining__gt=0)),
            zero_net_approved_count=Count("pk",filter=Q(status="approved",net_salary=0)),
            paid_with_remaining_count=Count("pk",filter=Q(status="paid",current_remaining__gt=0)))
        return {key: money(value) if isinstance(value,Decimal) else value for key,value in raw.items()}

    def payroll_groups(self, qs, fields, page_key="page"):
        rows = payroll_values(qs).values(*fields).annotate(record_count=Count("pk"), gross=total("gross_salary"), net=total("net_salary"),
            cumulative_paid=total("amount_paid"), recognized_expense=total("earned_cost",Q(status__in=RECOGNIZED)), approved_outstanding=total("current_remaining",Q(status="approved")))
        def record(row):
            return {"label": " / ".join(str(row[field]) for field in fields), "id": row[fields[0]] if fields[0].endswith("_id") else None,
                **{key: money(row[key]) if key!="record_count" else row[key] for key in ("record_count","gross","net","cumulative_paid","recognized_expense","approved_outstanding")}}
        return self.page(rows, record, page_key, tuple(fields))

    def payroll_summary(self):
        qs = self.payroll_queryset()
        if self.operation == "get_outstanding_salaries_summary":
            qs = qs.filter(status="approved", current_remaining__gt=0)
        if self.operation == "get_payroll_cost_summary":
            qs = qs.filter(status__in=RECOGNIZED)
        return {**self.meta(self.p.get("date_basis","finance_recognition" if self.operation=="get_payroll_cost_summary" else "period_overlap"), "payroll"),
            "totals": self.payroll_totals(qs), "employees": self.payroll_groups(qs,("staff_id","staff__name")),
            "statuses": self.payroll_groups(qs,("status",),"statuses_page"), "run_types": self.payroll_groups(qs,("period_type",),"run_types_page"),
            "periods": self.payroll_groups(qs,("period_start","period_end"),"periods_page"),
            "branches": self.payroll_groups(qs,("branch_id","branch__name"),"branches_page"),
            "roles": self.payroll_groups(qs,("staff__role",),"roles_page")}

    def payment_queryset(self, *, dates=True):
        qs = self.people_filter(self.payments)
        for key,field in (("payment_id","pk"),("payroll_id","payroll_id"),("payment_method","payment_method")):
            if key in self.p: qs = qs.filter(**{field:self.p[key]})
        if dates: qs = on_dates(qs,"date",self.start,self.end)
        return qs.select_related("staff","payroll","branch")

    def advance_queryset(self, *, dates=True):
        qs = self.people_filter(self.advances)
        if "advance_id" in self.p: qs = qs.filter(pk=self.p["advance_id"])
        if "payroll_id" in self.p: qs = qs.filter(applied_to_id=self.p["payroll_id"])
        if "applied" in self.p: qs = qs.filter(applied_to__isnull=not self.p["applied"])
        if self.p.get("reason_search"): qs = qs.filter(reason__icontains=self.p["reason_search"])
        if dates: qs = on_dates(qs,"date",self.start,self.end)
        return qs.select_related("staff","applied_to","branch")

    def payroll_ref(self, row):
        return {"id": row.pk,"period_start":row.period_start,"period_end":row.period_end,"run_type":row.period_type}

    def payment_record(self, row):
        return {"id":row.pk,"employee":self.ref(row.staff),"branch":self.ref(row.branch),"payroll":self.payroll_ref(row.payroll),
            "date":row.date,"amount":row.amount,"method":row.payment_method,"created_at":row.created_at}

    def advance_record(self, row):
        return {"id":row.pk,"employee":self.ref(row.staff),"branch":self.ref(row.branch),"date":row.date,"amount":row.amount,
            "reason":row.reason,"applied":row.is_applied,"payroll":self.payroll_ref(row.applied_to) if row.applied_to else None,"created_at":row.created_at,
            "created_by":{"id":row.created_by_id,"name":row.visible_creator_name} if row.visible_creator_name is not None else None}

    def payment_list(self):
        return {**self.meta("PayrollPayment.date, not salary period or completion time", "payment"),
            **self.page(self.payment_queryset(),self.payment_record,sort=self.p.get("sort","-date"))}

    def advance_list(self):
        return {**self.meta("SalaryAdvance.date; Applied is linkage, not proof of recovery", "advance"),
            **self.page(self.advance_queryset(),self.advance_record,sort=self.p.get("sort","-date"))}

    def creator(self, identity):
        person = self.roster.filter(pk=identity).only("id","name").first() if identity else None
        return self.ref(person) if person else None

    def payment_details(self):
        row = self.choose(self.payment_queryset(dates=False), "payment")
        return {**self.meta("PayrollPayment.date", "payment"),"payment":self.payment_record(row),
            "reference":row.reference_number if self.p.get("include_private") else None,
            "notes":row.notes if self.p.get("include_private") else None,"created_by":self.creator(row.created_by_id),"updated_at":row.updated_at}

    def advance_details(self):
        row = self.choose(self.advance_queryset(dates=False),"advance")
        return {**self.meta("SalaryAdvance.date", "advance"),"advance":self.advance_record(row),
            "notes":row.notes if self.p.get("include_private") else None,"created_by":self.creator(row.created_by_id)}

    def payment_totals(self, qs):
        row=qs.aggregate(record_count=Count("pk"),amount=total("amount"),employee_count=Count("staff_id",distinct=True),payroll_count=Count("payroll_id",distinct=True))
        row["amount"]=money(row["amount"])
        return row

    def advance_totals(self, qs):
        row=qs.aggregate(record_count=Count("pk"),open_count=Count("pk",filter=Q(applied_to__isnull=True)),
            open_amount=total("amount",Q(applied_to__isnull=True)),applied_count=Count("pk",filter=Q(applied_to__isnull=False)),
            applied_amount=total("amount",Q(applied_to__isnull=False)),amount=total("amount"))
        return {key:money(value) if isinstance(value,Decimal) else value for key,value in row.items()}

    def activity_groups(self, qs, fields, page_key="page"):
        rows=qs.values(*fields).annotate(record_count=Count("pk"),amount=total("amount"))
        return self.page(rows,lambda row:{"label":" / ".join(str(row[field]) for field in fields),
            "id":row[fields[0]] if fields[0].endswith("_id") else None,"record_count":row["record_count"],"amount":money(row["amount"])},page_key,tuple(fields))

    def payment_summary(self):
        qs=self.payment_queryset()
        return {**self.meta("PayrollPayment.date; individual recorded disbursements, not extra expense", "payment"), "totals":self.payment_totals(qs),
            "employees":self.activity_groups(qs,("staff_id","staff__name")),"methods":self.activity_groups(qs,("payment_method",),"methods_page"),
            "trends":self.activity_groups(qs,("date",),"trends_page")}

    def advance_summary(self):
        qs=self.advance_queryset()
        return {**self.meta("SalaryAdvance.date; open/applied link state is current", "advance"),"totals":self.advance_totals(qs),
            "employees":self.activity_groups(qs,("staff_id","staff__name")),"trends":self.activity_groups(qs,("date",),"trends_page")}

    def staff_payroll_summary(self):
        person=self.choose(self.people().filter(pk__in=self.assigned_people.values("pk")),"employee")
        self.p={**self.p,"employee_id":person.pk}
        return {**self.meta("Payroll salary-period cohort; payment/advance activity separately covers ALL dates within authorized branches", "payroll","payment","advance"),
            "employee":self.ref(person),"payroll":self.payroll_summary(),
            "all_date_payments":self.payment_totals(self.payments.filter(staff=person)),
            "all_date_advances":self.advance_totals(self.advances.filter(staff=person))}

    def dashboard(self):
        today=timezone.localdate(timezone=KABUL)
        recognized=payroll_values(self.payrolls.filter(status__in=RECOGNIZED))
        approved=payroll_values(self.payrolls.filter(status="approved"))
        enabled=self.people().filter(is_payroll_active=True,pk__in=self.assigned_people.values("pk"))
        return {**self.meta("Current dashboard snapshot; month/year LOWER bounds on period_end/advance date have no upper bound", "payroll","payment","advance"),
            "today":today,"payroll_cost_this_month":self.payroll_totals(recognized.filter(period_end__gte=today.replace(day=1)))["recognized_expense"],
            "payroll_cost_this_year":self.payroll_totals(recognized.filter(period_end__gte=today.replace(month=1,day=1)))["recognized_expense"],
            "pending_payroll":self.payroll_totals(approved)["approved_outstanding"],"payroll_enabled_profiles":enabled.count(),
            "advances_dashboard_figure":money(self.advances.filter(date__gte=today.replace(day=1)).aggregate(amount=total("amount"))["amount"]),
            "awaiting_payroll_record_count":approved.count(),"awaiting_distinct_employee_count":approved.values("staff_id").distinct().count(),
            "awaiting_records":self.page(approved.select_related("staff","branch"),self.payroll_record,"page","period_end"),
            "recent_payments":self.page(self.payments.select_related("staff","payroll","branch"),self.payment_record,"payments_page","-date"),
            "upcoming_profiles":self.page(enabled,self.configuration,"profiles_page",("payment_day","name"))}

    def recovery(self):
        qs=self.payroll_queryset()
        advances=self.people_filter(self.advances)
        linked=advances.filter(applied_to_id=OuterRef("pk")).order_by().values("applied_to_id").annotate(amount=total("amount"))
        qs=qs.annotate(linked_advance_amount=Coalesce(Subquery(linked.values("amount")[:1]),Value(ZERO),output_field=MONEY),
            effective_net_reduction=F("earned_cost")-F("net_salary"), excess_deductions=Greatest(F("advance_deductions")-F("earned_cost"),Value(ZERO),output_field=MONEY))
        row=qs.aggregate(payroll_count=Count("pk"),linked_advance_amount=total("linked_advance_amount"),
            stored_advance_deductions=total("advance_deductions"),effective_net_reduction=total("effective_net_reduction"),
            excess_deductions=total("excess_deductions"))
        def record(payroll):
            return {"payroll":self.payroll_ref(payroll),"employee":self.ref(payroll.staff),"linked_advance_amount":money(payroll.linked_advance_amount),
                "stored_advance_deductions":payroll.advance_deductions,"effective_net_reduction":money(payroll.effective_net_reduction),
                "linked_minus_effective":money(payroll.linked_advance_amount-payroll.effective_net_reduction),"excess_deductions":money(payroll.excess_deductions)}
        return {**self.meta("Payroll period cohort; issued/open advances separately cover ALL dates; modeled net reductions are not cash recovery", "payroll","advance"),
            "payroll_totals":{key:money(value) if isinstance(value,Decimal) else value for key,value in row.items()},
            "all_date_advances":self.advance_totals(advances),"payrolls":self.page(qs,record)}
