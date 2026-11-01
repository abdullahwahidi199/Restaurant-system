"""Dedicated HR/payroll authorization and financial regression suite."""
import hashlib
import json
import time
from dataclasses import replace
from datetime import date, datetime, time as clock_time, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.permissions import BasePermission
from rest_framework.test import APIClient
from ai_assistant.testing import ScriptedProvider
from ai_assistant.errors import AssistantError
from ai_assistant.audit_payloads import read_blob
from business_analyst.config import Limits
from business_analyst.context import ToolContext, principal_for
from business_analyst.errors import OperationError
from business_analyst.executor import BatchExecutor
from business_analyst.models import TurnAudit
from business_analyst.registry import json_bytes, production_registry
from business_analyst.service import ConversationService
from business_analyst.tools import definitions, hr_payroll_definitions
from users.models import Attendance, Payroll, PayrollPayment, SalaryAdvance, Shift, Staff
from users.payroll_services import salary_base_for_period
from users.selectors import HRPayrollQueries, HRQueryError
from menu.selectors import KABUL
from .helpers import DatabaseFixture, batch, final, invocation
from .stage4_metadata import is_stage4_metadata_change

NOW=datetime(2026,11,1,10,0,tzinfo=KABUL)


class Denied(BasePermission):
    def has_permission(self,request,view): return False


class ObjectDenied(BasePermission):
    def has_permission(self,request,view): return True
    def has_object_permission(self,request,view,obj): return False


class HRPayrollFixture(DatabaseFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.finance=cls.staff_user("hr-finance","FinanceManager","0713330001")
        cls.operations=cls.staff_user("hr-operations","OperationsManager","0713330002")
        cls.branch_admin_two=cls.staff_user("hr-admin-two","BranchAdmin","0713330003")
        admin_two=cls.branch_admin_two.staff_profile
        admin_two.branches.set([cls.second_branch])
        Staff.objects.filter(pk=admin_two.pk).update(active_branch=cls.second_branch)
        cls.finance.staff_profile.branches.add(cls.second_branch)
        cls.waiter.staff_profile.branches.add(cls.second_branch)
        cls.operations.staff_profile.branches.add(cls.second_branch)
        Staff.objects.all().update(is_payroll_active=False)
        cls.root=User.objects.create_user("hr-platform",is_superuser=True)
        cls.fake_root=cls.staff_user("hr-role-only","SuperAdmin","0713330004")
        Staff.objects.filter(user=cls.fake_root).update(is_payroll_active=False)
        cls.morning=Shift.objects.create(restaurant=cls.restaurant,branch=cls.branch,shift_type="Morning",start_time=clock_time(8),end_time=clock_time(16))
        cls.night=Shift.objects.create(restaurant=cls.restaurant,branch=cls.branch,shift_type="Night",start_time=clock_time(22),end_time=clock_time(6))
        cls.shift_two=Shift.objects.create(restaurant=cls.restaurant,branch=cls.second_branch,shift_type="PRIVATE_SHIFT_A2",start_time=clock_time(9),end_time=clock_time(17))
        cls.shift_foreign=Shift.objects.create(restaurant=cls.foreign_restaurant,branch=cls.foreign_branch,shift_type="FOREIGN_SHIFT",start_time=clock_time(9),end_time=clock_time(17))
        def employee(name,number,branch=None,restaurant=None,status="Active",enabled=True,salary_type="monthly",shift=None):
            person=Staff.objects.create(restaurant=restaurant or cls.restaurant,active_branch=branch or cls.branch,name=name,
                email=f"hr-{number}@example.invalid",phone="072333"+str(number).zfill(4),role="Waiter",status=status,
                is_payroll_active=enabled,salary_type=salary_type,payroll_base_salary=100,payroll_notes="PRIVATE_SALARY_NOTE",hire_date=date(2025,1,1),shift=shift)
            person.branches.add(branch or cls.branch)
            return person
        cls.ahmad=employee("Ahmad",1,shift=cls.morning)
        cls.ahmad.branches.add(cls.second_branch)
        cls.beth=employee("Beth",2,salary_type="weekly",shift=cls.night)
        cls.inactive=employee("Inactive Worker",3,status="Inactive",salary_type="daily")
        cls.resigned=employee("Resigned Worker",4,status="Resigned")
        cls.hourly=employee("Hourly Worker",5,salary_type="hourly")
        cls.disabled=employee("Disabled Payroll",6,enabled=False)
        cls.private=employee("PRIVATE_EMPLOYEE_A2",7,branch=cls.second_branch)
        cls.foreign=employee("FOREIGN_EMPLOYEE",8,branch=cls.foreign_branch,restaurant=cls.foreign_restaurant)
        def payroll(person,branch,start,end,base,status="approved",deductions=0,advances=0,**extra):
            row=Payroll.objects.create(restaurant=person.restaurant,branch=branch,staff=person,period_start=date.fromisoformat(start),period_end=date.fromisoformat(end),
                base_salary=base,status=status,deductions=deductions,advance_deductions=advances,**extra)
            Payroll.objects.filter(pk=row.pk).update(approved_at=datetime(2026,10,20,12,tzinfo=KABUL) if status!="draft" else None)
            return row
        cls.pay_a=payroll(cls.ahmad,cls.branch,"2026-10-01","2026-10-31",15000,deductions=1000,advances=2000)
        cls.pay_b=payroll(cls.ahmad,cls.second_branch,"2026-10-15","2026-11-14",20000,deductions=500)
        cls.draft=payroll(cls.beth,cls.branch,"2026-10-01","2026-10-07",5000,status="draft",period_type="weekly",allowances=200,bonuses=100,overtime_hours="1.50",overtime_rate=100,deductions=50)
        cls.zero=payroll(cls.beth,cls.branch,"2026-09-15","2026-09-21",1000,advances=2000)
        cls.paid=payroll(cls.inactive,cls.branch,"2026-10-08","2026-10-14",3000)
        cls.future=payroll(cls.ahmad,cls.branch,"2027-02-01","2027-02-28",800)
        cls.private_pay=payroll(cls.private,cls.second_branch,"2026-10-01","2026-10-31",999999)
        cls.foreign_pay=payroll(cls.foreign,cls.foreign_branch,"2026-10-01","2026-10-31",888888)
        cls.payment_a=PayrollPayment.objects.create(restaurant=cls.restaurant,branch=cls.branch,staff=cls.ahmad,payroll=cls.pay_a,date=date(2026,11,5),amount=3000,
            reference_number="PRIVATE_BANK_REFERENCE",notes="PRIVATE_PAYMENT_NOTE",created_by=cls.admin.staff_profile)
        cls.payment_b=PayrollPayment.objects.create(restaurant=cls.restaurant,branch=cls.second_branch,staff=cls.ahmad,payroll=cls.pay_b,date=date(2026,10,15),amount=1000)
        PayrollPayment.objects.create(restaurant=cls.restaurant,branch=cls.branch,staff=cls.inactive,payroll=cls.paid,date=date(2026,10,25),amount=3000)
        def advance(person,branch,amount,when,linked=None):
            return SalaryAdvance.objects.create(restaurant=person.restaurant,branch=branch,staff=person,date=date.fromisoformat(when),amount=amount,reason="Recorded advance",
                applied_to=linked,notes="PRIVATE_ADVANCE_NOTE",created_by=cls.admin.staff_profile if person.restaurant_id==cls.restaurant.pk else None)
        cls.advance_a=advance(cls.ahmad,cls.branch,2000,"2026-09-01",cls.pay_a)
        cls.advance_b=advance(cls.ahmad,cls.second_branch,1900,"2026-10-01")
        cls.advance_zero=advance(cls.beth,cls.branch,2000,"2026-09-01",cls.zero)
        cls.open_advance=advance(cls.ahmad,cls.branch,700,"2026-10-08")
        cls.future_advance=advance(cls.ahmad,cls.branch,900,"2027-02-01")
        cls.foreign_advance=advance(cls.foreign,cls.foreign_branch,777777,"2026-10-01")
        for person,branch,shift,day,status in ((cls.ahmad,cls.branch,cls.morning,1,"Present"),(cls.ahmad,cls.branch,cls.night,1,"Absent"),
                (cls.ahmad,cls.branch,cls.morning,2,"Leave"),(cls.beth,cls.branch,cls.night,1,"Present"),
                (cls.ahmad,cls.second_branch,cls.shift_two,3,"Present"),(cls.foreign,cls.foreign_branch,cls.shift_foreign,1,"Absent")):
            Attendance.objects.create(restaurant=person.restaurant,branch=branch,staff=person,shift=shift,date=date(2026,10,day),status=status)

    def setUp(self):
        super().setUp()
        self.registry=production_registry(self.documents)
        self.clock=patch("django.utils.timezone.now",return_value=NOW)
        self.clock.start(); self.addCleanup(self.clock.stop)

    def call(self,identity,user=None,**parameters):
        tool=self.registry.get(identity)
        p=self.registry.validate_parameters(tool,parameters)
        context=ToolContext(principal_for(user or self.admin),time.monotonic()+180)
        value=tool.handler(context,p)
        self.registry.validate_output(tool,value)
        return value

    def execute(self,calls,user=None,documents=()):
        user=user or self.admin
        return BatchExecutor(self.documents,self.registry,Limits()).execute({"document_ids":list(documents),"tools":calls},
            user=user,binding=principal_for(user).binding,deadline=time.monotonic()+180)

    def calls(self):
        args={"get_staff_profile":{"employee_id":self.ahmad.pk},"get_staff_payroll_configuration":{"employee_name":"Ahmad"},
            "get_shift_details":{"shift_id":self.night.pk},"get_staff_attendance_summary":{"employee_id":self.ahmad.pk},
            "get_payroll_record_details":{"payroll_id":self.pay_a.pk},"get_staff_payroll_summary":{"employee_name":"Ahmad"},
            "get_salary_advance_details":{"advance_id":self.advance_a.pk},"get_payroll_payment_details":{"payment_id":self.payment_a.pk}}
        return [invocation(t.id,"hr"+str(n),**args.get(t.id,{})) for n,t in enumerate(hr_payroll_definitions())]


class HRPayrollToolsTests(HRPayrollFixture):
    def test_all_26_contracts_validate_and_previous_113_unchanged(self):
        self.assertEqual(len(hr_payroll_definitions()),26); self.assertEqual(len(definitions()),139)
        self.assertEqual(sum(t.domain=="hr" for t in hr_payroll_definitions()),11)
        baseline=json.loads(Path(__file__).with_name("fixtures").joinpath("hr_payroll_previous_contracts.sha256.json").read_text(encoding="utf-8"))
        self.assertEqual(len(baseline),113)
        for identity,fields in baseline.items():
            tool=self.registry.get(identity)
            for key,expected in fields.items():
                if is_stage4_metadata_change(identity,key):
                    continue
                value=list(tool.knowledge_ids) if key=="knowledge_ids" else getattr(tool,key)
                self.assertEqual(hashlib.sha256(json_bytes(value)).hexdigest(),expected,(identity,key))
        entries={t["id"]:t for d in self.documents.map["domains"] for t in d["tools"]}
        for call in self.calls():
            with self.subTest(tool=call["tool_id"]):
                self.call(call["tool_id"],**call["parameters"])
                self.assertNotIn("output",entries[call["tool_id"]])
                self.assertEqual(entries[call["tool_id"]]["parameters"],self.registry.get(call["tool_id"]).parameters)

    def test_all_26_actual_batches_are_read_only(self):
        with CaptureQueriesContext(connection) as queries:
            results=[]
            for start in range(0,26,10): results+=self.execute(self.calls()[start:start+10])["results"]
        self.assertEqual([{r["id"]:r.get("error")} for r in results if not r["ok"]],[])
        self.assertFalse([q for q in queries if q["sql"].lstrip().upper().startswith(("INSERT","UPDATE","DELETE"))])

    def test_multibranch_employee_financial_records_are_branch_bound(self):
        for viewer in (self.admin,self.branch_admin,self.finance):
            row=self.call("get_staff_payroll_summary",user=viewer,employee_name="Ahmad",date="2026-10-20")
            self.assertEqual(Decimal(row["payroll"]["totals"]["recognized_expense"]),14000)
            self.assertEqual(Decimal(row["payroll"]["totals"]["approved_outstanding"]),9000)
            self.assertEqual(Decimal(row["all_date_payments"]["amount"]),3000)
            self.assertNotIn(str(self.pay_b.pk),{str(r["id"]) for r in self.call("list_payroll_records",user=viewer,employee_id=self.ahmad.pk)["results"]})

    def test_authorized_scope_switch_and_all_branches_do_not_write_active_branch(self):
        before=Staff.objects.get(user=self.finance).active_branch_id
        row=self.call("get_staff_payroll_summary",user=self.finance,employee_id=self.ahmad.pk,requested_branch_id=self.second_branch.pk,date="2026-10-20")
        self.assertEqual(Decimal(row["payroll"]["totals"]["recognized_expense"]),19500)
        self.assertEqual(Staff.objects.get(user=self.finance).active_branch_id,before)
        all_branches=self.call("get_staff_payroll_summary",employee_id=self.ahmad.pk,all_branches=True,date="2026-10-20")
        self.assertEqual(Decimal(all_branches["payroll"]["totals"]["recognized_expense"]),33500)
        self.assertEqual(all_branches["scope"]["mode"],"all_authorized_branches")

    def test_branch_admin_cannot_expand_scope_even_with_multiple_assignments(self):
        self.branch_admin.staff_profile.branches.add(self.second_branch)
        for args in ({"all_branches":True},{"requested_branch_id":self.second_branch.pk},{"requested_branch_id":self.foreign_branch.pk}):
            with self.assertRaises(OperationError): self.call("get_payroll_records_summary",user=self.branch_admin,**args)
        row=self.call("list_payroll_records",user=self.branch_admin_two,employee_id=self.ahmad.pk)
        self.assertEqual({r["id"] for r in row["results"]},{self.pay_b.pk})

    def test_directory_permission_does_not_grant_salary_or_payment_access(self):
        row=self.call("get_staff_profile",user=self.operations,employee_id=self.ahmad.pk)
        self.assertIsNone(row["salary_configuration"])
        self.assertIsNone(row["staff"]["payroll_enabled"])
        self.assertNotIn("15000",json.dumps(row))
        for identity in ("get_staff_payroll_configuration","list_payroll_records","list_payroll_payments","list_salary_advances","get_payroll_eligibility_summary"):
            with self.assertRaises(OperationError): self.call(identity,user=self.operations,employee_id=self.ahmad.pk)
        with self.assertRaises(OperationError): self.call("list_staff",user=self.operations,payroll_enabled=True)

    def test_source_permission_matrix_independently_enforced(self):
        self.call("list_staff",user=self.finance)
        self.call("list_attendance_records",user=self.operations)
        self.call("list_shifts",user=self.operations)
        for identity in ("list_shifts","list_attendance_records"):
            with self.assertRaises(OperationError): self.call(identity,user=self.finance)
        for call in self.calls():
            with self.assertRaises(OperationError): self.call(call["tool_id"],user=self.waiter,**call["parameters"])

    def test_superuser_and_role_string_do_not_grant_unbound_restaurant_access(self):
        for user in (self.root,self.fake_root):
            with self.assertRaises((AssistantError,OperationError)): self.call("get_payroll_records_summary",user=user,all_branches=True)

    def test_direct_ids_search_and_summaries_never_reveal_foreign_records(self):
        for identity,params in (("get_staff_profile",{"employee_id":self.foreign.pk}),("get_payroll_record_details",{"payroll_id":self.foreign_pay.pk}),
                ("get_salary_advance_details",{"advance_id":self.foreign_advance.pk}),("get_shift_details",{"shift_id":self.shift_foreign.pk}),
                ("get_payroll_record_details",{"payroll_id":self.pay_b.pk}),("get_staff_profile",{"employee_id":self.private.pk})):
            with self.assertRaises(OperationError) as error: self.call(identity,user=self.branch_admin,**params)
            self.assertEqual(error.exception.code,"RECORD_NOT_AVAILABLE")
        for identity in ("list_staff","list_payroll_records","get_payroll_records_summary","list_salary_advances","get_payroll_payments_summary"):
            for params in ({"employee_name":"FOREIGN"},{"employee_id":self.foreign.pk},{"employee_name":"PRIVATE_EMPLOYEE_A2"}):
                row=self.call(identity,**params)
                text=json.dumps(row)
                self.assertNotIn("FOREIGN_EMPLOYEE",text); self.assertNotIn("PRIVATE_EMPLOYEE_A2",text)
                self.assertNotIn("888888",text); self.assertNotIn("999999",text)

    def test_branch_admin_directory_hides_other_administrator_profiles(self):
        with self.assertRaises(OperationError): self.call("get_staff_profile",user=self.branch_admin,employee_id=self.admin.staff_profile.pk)
        self.call("get_staff_profile",user=self.branch_admin,employee_id=self.branch_admin.staff_profile.pk)

    def test_salary_calculations_recognition_and_later_payment_distinctions(self):
        row=self.call("get_payroll_record_details",payroll_id=self.pay_a.pk)["payroll"]
        self.assertEqual(Decimal(row["gross_salary"]),15000)
        self.assertEqual(Decimal(row["recognized_expense"]),14000)
        self.assertEqual(Decimal(row["net_salary"]),12000)
        self.assertEqual(Decimal(row["amount_paid"]),3000)
        self.assertEqual(Decimal(row["remaining_balance"]),9000)
        self.assertEqual(self.call("get_payroll_payments_summary",employee_id=self.ahmad.pk,date_from="2026-10-01",date_to="2026-10-31")["totals"]["record_count"],0)
        draft=self.call("get_payroll_record_details",payroll_id=self.draft.pk)["payroll"]
        self.assertEqual(Decimal(draft["overtime_amount"]),150)
        self.assertEqual(Decimal(draft["gross_salary"]),5450)
        self.assertEqual(Decimal(draft["recognized_expense"]),0)

    def test_zero_net_and_advance_excess_are_not_invented_recovery_balances(self):
        row=self.call("get_payroll_record_details",payroll_id=self.zero.pk)["payroll"]
        self.assertEqual(row["status"],"approved"); self.assertEqual(Decimal(row["net_salary"]),0)
        self.assertEqual(Decimal(row["recognized_expense"]),1000)
        recovery=self.call("get_payroll_advance_recovery_summary",payroll_id=self.zero.pk)["payrolls"]["results"][0]
        self.assertEqual(Decimal(recovery["linked_advance_amount"]),2000)
        self.assertEqual(Decimal(recovery["effective_net_reduction"]),1000)
        self.assertEqual(Decimal(recovery["excess_deductions"]),1000)

    def test_attendance_counts_records_not_days_and_missing_entries_unknown(self):
        row=self.call("get_staff_attendance_summary",employee_name="Ahmad",date_from="2026-10-01",date_to="2026-10-31",include_records=True)
        self.assertEqual(row["totals"]["record_count"],3)
        self.assertEqual(row["totals"]["distinct_dates"],2)
        self.assertEqual(Decimal(row["totals"]["present_percentage"]),Decimal("33.33"))
        self.assertEqual(self.call("list_attendance_records",date="2026-10-04")["pagination"]["total"],0)
        self.assertEqual(self.call("get_attendance_summary",date="2026-10-01")["totals"]["record_count"],3)
        with self.assertRaises(OperationError):
            self.call("get_staff_attendance_summary")

    def test_shifts_overnight_and_employment_status_are_not_payable_hours(self):
        row=self.call("get_shift_details",shift_name="Night")["shift"]
        self.assertTrue(row["overnight"]); self.assertEqual(Decimal(row["configured_minutes"]),480)
        self.assertEqual(self.call("list_staff",employment_status="Resigned")["results"][0]["employment_status"],"Resigned")
        self.assertEqual(salary_base_for_period(self.hourly,date(2026,10,1),date(2026,10,31)),0)
        self.assertEqual(salary_base_for_period(self.inactive,date(2026,10,1),date(2026,10,31),regular_days="2.5"),250)

    def test_dashboard_preserves_future_dates_zero_balance_rows_and_enablement(self):
        row=self.call("get_payroll_dashboard_summary")
        self.assertEqual(Decimal(row["payroll_cost_this_month"]),800)
        self.assertEqual(Decimal(row["payroll_cost_this_year"]),18800)
        self.assertEqual(Decimal(row["pending_payroll"]),9800)
        self.assertEqual(Decimal(row["advances_dashboard_figure"]),900)
        self.assertEqual(row["awaiting_payroll_record_count"],3)
        self.assertEqual(row["awaiting_distinct_employee_count"],2)
        self.assertGreater(row["payroll_enabled_profiles"],self.call("get_payroll_eligibility_summary")["eligible_count"])

    def test_no_private_personal_or_bank_fields_by_default(self):
        for call in self.calls():
            text=json.dumps(self.call(call["tool_id"],**call["parameters"]))
            for forbidden in ("PRIVATE_SALARY_NOTE","PRIVATE_BANK_REFERENCE","PRIVATE_PAYMENT_NOTE","PRIVATE_ADVANCE_NOTE","@example.invalid","password","username","0723330001"):
                self.assertNotIn(forbidden,text)
        self.assertEqual(self.call("get_payroll_payment_details",payment_id=self.payment_a.pk,include_private=True)["reference"],"PRIVATE_BANK_REFERENCE")

    def test_all_handlers_revalidate_stale_accounts_and_reject_forged_scope(self):
        principal=principal_for(self.admin)
        self.admin.is_active=False; self.admin.save(update_fields=["is_active"])
        for call in self.calls():
            with self.assertRaises(OperationError): self.registry.get(call["tool_id"]).handler(ToolContext(principal,time.monotonic()+30),call["parameters"])
        with self.assertRaises(HRQueryError): HRPayrollQueries(principal=replace(principal,restaurant_id=str(self.foreign_restaurant.pk)),operation="list_staff",parameters={})
        for tool in hr_payroll_definitions():
            with self.assertRaises(OperationError): self.registry.validate_parameters(tool,{"restaurant_id":self.foreign_restaurant.pk})

    def test_object_permission_and_independent_payment_gate(self):
        with patch("users.views.PayrollDetailsView.permission_classes",[ObjectDenied]):
            with self.assertRaises(OperationError): self.call("get_payroll_record_details",payroll_id=self.pay_a.pk)
        with patch("users.views.payroll_payment_list_create.cls.permission_classes",[Denied]):
            with self.assertRaises(OperationError): self.call("get_payroll_record_details",payroll_id=self.pay_a.pk)

    def test_malicious_dispatches_fail_safely_without_citable_data(self):
        result=self.execute([invocation("get_payroll_record_details","foreign",payroll_id=self.foreign_pay.pk),
            invocation("list_payroll_records","all",all_branches=True),invocation("get_staff_payroll_summary","private",employee_id=self.private.pk)],user=self.branch_admin)
        self.assertTrue(all(not row["ok"] for row in result["results"]))
        self.assertNotIn("888888",json.dumps(result)); self.assertNotIn("PRIVATE_EMPLOYEE_A2",json.dumps(result))

    def test_null_financial_scope_does_not_become_restaurant_wide(self):
        for model,identity,lookup,key in ((Payroll,self.pay_a.pk,"get_payroll_record_details","payroll_id"),
                (SalaryAdvance,self.open_advance.pk,"get_salary_advance_details","advance_id"),
                (PayrollPayment,self.payment_a.pk,"get_payroll_payment_details","payment_id")):
            with self.subTest(model=model.__name__):
                original=model.objects.get(pk=identity)
                model.objects.filter(pk=identity).update(branch=None)
                for args in ({},{"all_branches":True}):
                    with self.assertRaises(OperationError): self.call(lookup,**{key:identity},**args)
                model.objects.filter(pk=identity).update(branch=original.branch)
                model.objects.filter(pk=identity).update(restaurant=None)
                with self.assertRaises(OperationError): self.call(lookup,**{key:identity},all_branches=True)
                model.objects.filter(pk=identity).update(restaurant=original.restaurant)

    def test_inconsistent_payment_taints_parent_and_never_leaks_saved_paid(self):
        PayrollPayment.objects.filter(pk=self.payment_a.pk).update(restaurant=self.foreign_restaurant,amount=777777)
        Payroll.objects.filter(pk=self.pay_a.pk).update(amount_paid=777777)
        with self.assertRaises(OperationError): self.call("get_payroll_record_details",payroll_id=self.pay_a.pk)
        result=self.call("get_payroll_records_summary",employee_id=self.ahmad.pk,date="2026-10-20")
        self.assertEqual(result["totals"]["record_count"],0)
        self.assertEqual(result["excluded_inconsistent_records"]["payroll"],1)
        self.assertNotIn("777777",json.dumps(result))

    def test_cross_branch_advance_link_taints_parent_instead_of_recovering_other_branch_data(self):
        SalaryAdvance.objects.filter(pk=self.advance_b.pk).update(applied_to=self.pay_a)
        with self.assertRaises(OperationError): self.call("get_payroll_record_details",payroll_id=self.pay_a.pk)
        with self.assertRaises(OperationError): self.call("get_salary_advance_details",advance_id=self.advance_b.pk,requested_branch_id=self.second_branch.pk)
        self.assertEqual(self.call("get_payroll_records_summary",payroll_id=self.pay_a.pk)["totals"]["record_count"],0)

    def test_payment_staff_and_payroll_staff_must_match(self):
        PayrollPayment.objects.filter(pk=self.payment_a.pk).update(staff=self.beth)
        with self.assertRaises(OperationError): self.call("get_payroll_payment_details",payment_id=self.payment_a.pk)
        self.assertEqual(self.call("get_payroll_payments_summary",employee_id=self.beth.pk)["totals"]["record_count"],0)

    def test_foreign_employee_or_missing_assignment_cannot_contribute_payroll(self):
        Payroll.objects.filter(pk=self.pay_a.pk).update(staff=self.foreign,period_start=date(2026,9,30))
        with self.assertRaises(OperationError): self.call("get_payroll_record_details",payroll_id=self.pay_a.pk)
        self.assertEqual(self.call("list_payroll_records",employee_name="FOREIGN")["pagination"]["total"],0)
        self.ahmad.branches.remove(self.branch)
        with self.assertRaises(OperationError): self.call("get_staff_payroll_summary",employee_id=self.ahmad.pk)

    def test_attendance_relationship_chain_checks_shift_staff_tenant_and_branch(self):
        record=Attendance.objects.filter(staff=self.ahmad,branch=self.branch,status="Present").get()
        Attendance.objects.filter(pk=record.pk).update(shift=self.shift_foreign)
        result=self.call("get_staff_attendance_summary",employee_id=self.ahmad.pk)
        self.assertEqual(result["totals"]["record_count"],2)
        self.assertEqual(result["excluded_inconsistent_records"]["attendance"],1)
        self.assertNotIn("FOREIGN_SHIFT",json.dumps(result))
        Attendance.objects.filter(pk=record.pk).update(shift=None)
        self.assertEqual(self.call("get_staff_attendance_summary",employee_id=self.ahmad.pk)["totals"]["record_count"],3)
        Attendance.objects.filter(pk=record.pk).update(restaurant=None)
        self.assertEqual(self.call("get_staff_attendance_summary",employee_id=self.ahmad.pk)["totals"]["record_count"],2)

    def test_cross_scope_current_shift_is_withheld_without_exposing_its_name(self):
        Staff.objects.filter(pk=self.ahmad.pk).update(shift=self.shift_two)
        result=self.call("get_staff_profile",employee_id=self.ahmad.pk)
        self.assertIsNone(result["staff"]["shift"])
        self.assertTrue(result["staff"]["shift_reference_withheld"])
        self.assertNotIn("PRIVATE_SHIFT_A2",json.dumps(result))

    def test_finance_recognition_date_differs_from_salary_period_and_fallback(self):
        Payroll.objects.filter(pk=self.pay_a.pk).update(approved_at=datetime(2026,11,1,0,0,tzinfo=KABUL))
        args={"payroll_id":self.pay_a.pk,"date_from":"2026-10-01","date_to":"2026-10-31"}
        self.assertEqual(Decimal(self.call("get_payroll_cost_summary",**args)["totals"]["recognized_expense"]),0)
        self.assertEqual(Decimal(self.call("get_payroll_cost_summary",date_basis="period_end",**args)["totals"]["recognized_expense"]),14000)
        Payroll.objects.filter(pk=self.pay_a.pk).update(approved_at=None)
        self.assertEqual(Decimal(self.call("get_payroll_cost_summary",**args)["totals"]["recognized_expense"]),14000)

    def test_recognized_expense_matches_existing_finance_report_for_consistent_records(self):
        from reports.services.finance import FinanceReportService
        report=FinanceReportService.profit_loss("2026-10-01","2026-10-31",self.restaurant,self.branch)
        value=self.call("get_payroll_cost_summary",date_from="2026-10-01",date_to="2026-10-31")["totals"]["recognized_expense"]
        self.assertEqual(Decimal(value),Decimal(str(report["expenses"]["payroll_expenses"])))

    def test_payroll_summary_scopes_match_their_selection_metadata(self):
        parameters={"date_from":"2026-01-01","date_to":"2027-12-31","page_size":50}
        records=self.call("get_payroll_records_summary",**parameters)
        self.assertEqual(self.call("get_payroll_status_summary",**parameters),records)
        cost=self.call("get_payroll_cost_summary",date_basis="period_overlap",**parameters)
        outstanding=self.call("get_outstanding_salaries_summary",**parameters)
        self.assertEqual(cost["totals"]["draft_count"],0)
        self.assertEqual(cost["totals"]["record_count"],records["totals"]["approved_count"]+records["totals"]["paid_count"])
        self.assertEqual(outstanding["totals"]["record_count"],outstanding["totals"]["outstanding_record_count"])
        self.assertTrue(all(row["label"] == "approved" for row in outstanding["statuses"]["results"]))

    def test_detail_child_pages_are_bounded_and_totals_do_not_use_only_one_page(self):
        one=self.call("get_payroll_records_summary",page_size=1)
        two=self.call("get_payroll_records_summary",page_size=1,page=2)
        self.assertEqual(one["totals"],two["totals"])
        self.assertGreater(one["totals"]["record_count"],len(one["employees"]["results"]))
        profile=self.call("get_staff_profile",employee_id=self.ahmad.pk,all_branches=True,page_size=1,branches_page=2)
        self.assertEqual(profile["staff"]["branches"]["pagination"]["total"],2)
        self.assertEqual(len(profile["staff"]["branches"]["results"]),1)

    def test_private_fields_do_not_leak_through_filter_or_sort_or_raw_scope(self):
        for identity in ("list_payroll_payments","list_salary_advances","list_payroll_records"):
            for params in ({"branch_id":self.second_branch.pk},{"employee_id":self.foreign.pk,"sort":"reference_number"}):
                with self.assertRaises(OperationError): self.call(identity,**params)

    def test_runtime_guard_blocks_mutating_payroll_selector(self):
        def mutate(_self): Payroll.objects.filter(pk=self.pay_a.pk).update(base_salary=9999)
        with patch.object(HRPayrollQueries,"payroll_summary",mutate):
            result=self.execute([invocation("get_payroll_records_summary")])
        self.assertEqual(result["results"][0]["error"]["code"],"READ_ONLY_VIOLATION")
        self.pay_a.refresh_from_db(); self.assertEqual(self.pay_a.base_salary,15000)

    def test_payroll_and_directory_queries_do_not_grow_per_row(self):
        for identity,viewer in (("list_payroll_records",self.admin),("list_staff",self.operations),("list_payroll_payments",self.admin),("list_salary_advances",self.admin)):
            with CaptureQueriesContext(connection) as small: self.call(identity,user=viewer,page_size=1)
            with CaptureQueriesContext(connection) as large: self.call(identity,user=viewer,page_size=50)
            self.assertLessEqual(len(large),len(small)+1)

    def test_audit_payloads_are_encrypted_and_restaurant_admins_cannot_read_them(self):
        provider=ScriptedProvider([batch(["admin_payroll_records"],[invocation("get_payroll_records_summary","salary",employee_id=self.ahmad.pk)]),
            final("Current scoped salary figures are not bank-verified payments.",citations=["b1:1"])])
        result=ConversationService(provider=provider).reply(user=self.admin,question="Show current payroll for Ahmad.")
        turn=TurnAudit.objects.get(pk=result["request_id"])
        event=turn.events.select_related("payload").filter(event_type="tool_result").first()
        self.assertIn("results",read_blob(event.payload)["result"])
        self.assertNotIn("recognized_expense",event.payload.ciphertext)
        client=APIClient()
        for user in (self.admin,self.finance,self.operations):
            client.force_authenticate(user=user)
            self.assertEqual(client.get(reverse("ai_assistant:audit-event",kwargs={"turn_id":turn.pk,"sequence":event.sequence})).status_code,403)
        client.force_authenticate(user=self.root)
        self.assertEqual(client.get(reverse("ai_assistant:audit-event",kwargs={"turn_id":turn.pk,"sequence":event.sequence})).status_code,200)

    def test_all_existing_roles_match_source_functional_permissions(self):
        representatives=("list_staff","list_attendance_records","list_shifts","get_staff_payroll_configuration",
            "list_payroll_records","list_payroll_payments","list_salary_advances","get_payroll_records_summary")
        matrix={"Admin":(1,1,1,1,1,1,1,1),"BranchAdmin":(1,1,1,1,1,1,1,1),
            "FinanceManager":(1,0,0,1,1,1,1,1),"OperationsManager":(1,1,1,0,0,0,0,0)}
        for role,_label in Staff.ROLE_CHOICES:
            Staff.objects.filter(user=self.admin).update(role=role)
            for identity,allowed in zip(representatives,matrix.get(role,(0,)*8)):
                params={"employee_id":self.ahmad.pk} if identity=="get_staff_payroll_configuration" else {"page_size":1}
                with self.subTest(role=role,tool=identity):
                    if allowed: self.call(identity,**params)
                    else:
                        with self.assertRaises((AssistantError,OperationError)): self.call(identity,**params)

    def test_foreign_shift_id_is_not_a_directory_filter_or_count_oracle(self):
        Staff.objects.filter(pk=self.ahmad.pk).update(shift=self.shift_two)
        self.assertEqual(self.call("list_staff",shift_id=self.shift_two.pk)["pagination"]["total"],0)
        self.assertEqual(self.call("get_staff_roster_summary",shift_id=self.shift_two.pk)["staff_count"],0)

    def test_all_salary_types_are_current_agreements_not_generated_payroll(self):
        for person,kind in ((self.ahmad,"monthly"),(self.beth,"weekly"),(self.inactive,"daily"),(self.hourly,"hourly")):
            row=self.call("get_staff_payroll_configuration",employee_id=person.pk)["configuration"]
            self.assertEqual(row["salary_type"],kind)
            self.assertEqual(row["base_rate"],"100.00")
        for person in (self.ahmad,self.beth):
            self.assertEqual(salary_base_for_period(person,date(2026,10,1),date(2026,10,7)),100)
        self.assertEqual(salary_base_for_period(self.hourly,date(2026,10,1),date(2026,10,7),regular_hours="7.25"),725)
        self.assertEqual(self.call("list_payroll_records",run_type="weekly")["results"][0]["id"],self.draft.pk)

    def test_zero_length_shift_and_calendar_input_validation(self):
        Shift.objects.filter(pk=self.morning.pk).update(end_time=self.morning.start_time)
        row=self.call("get_shift_details",shift_id=self.morning.pk)["shift"]
        self.assertEqual(Decimal(row["configured_minutes"]),0)
        self.assertFalse(row["overnight"])
        for identity,args in (("list_staff",{"hire_date_from":"2026-02-31"}),
                ("list_staff",{"hire_date_from":"2026-10-31","hire_date_to":"2026-10-01"}),
                ("list_payroll_records",{"date":"2026-02-31"}),
                ("list_attendance_records",{"date":"2026-10-01","date_to":"2026-10-31"})):
            with self.assertRaises(OperationError) as error: self.call(identity,**args)
            self.assertEqual(error.exception.code,"INVALID_PARAMETERS")

    def test_period_overlap_is_neither_period_end_filter_nor_proration(self):
        args={"requested_branch_id":self.second_branch.pk,"employee_id":self.ahmad.pk,"date_from":"2026-10-20","date_to":"2026-10-25"}
        self.assertEqual(Decimal(self.call("get_payroll_records_summary",**args)["totals"]["recognized_expense"]),19500)
        self.assertEqual(self.call("list_payroll_records",date_basis="period_end",**args)["pagination"]["total"],0)

    def test_linking_an_advance_to_a_draft_is_not_actual_cash_recovery(self):
        advance=SalaryAdvance.objects.create(restaurant=self.restaurant,branch=self.branch,staff=self.beth,date=date(2026,10,3),amount=333,applied_to=self.draft)
        row=self.call("get_salary_advance_details",advance_id=advance.pk)["advance"]
        self.assertTrue(row["applied"])
        recovery=self.call("get_payroll_advance_recovery_summary",payroll_id=self.draft.pk)["payrolls"]["results"][0]
        self.assertEqual(Decimal(recovery["linked_advance_amount"]),333)
        self.assertEqual(Decimal(recovery["stored_advance_deductions"]),0)
        self.assertEqual(Decimal(recovery["effective_net_reduction"]),0)

    def test_global_directory_profile_does_not_allow_salary_flag_filtering(self):
        person=self.other.staff_profile
        person.branches.set([self.second_branch])
        Staff.objects.filter(pk=person.pk).update(is_payroll_active=True)
        self.assertEqual(self.call("list_staff",employee_id=person.pk)["pagination"]["total"],1)
        self.assertEqual(self.call("list_staff",employee_id=person.pk,payroll_enabled=True)["pagination"]["total"],0)

    def test_advance_creator_references_are_scoped_in_lists_and_payroll_children(self):
        row=self.call("list_salary_advances",advance_id=self.advance_a.pk)["results"][0]
        self.assertEqual(row["created_by"]["id"],self.admin.staff_profile.pk)
        SalaryAdvance.objects.filter(pk=self.advance_a.pk).update(created_by=self.foreign)
        for row in (self.call("list_salary_advances",advance_id=self.advance_a.pk)["results"][0],
                self.call("get_payroll_record_details",payroll_id=self.pay_a.pk)["advances"]["results"][0]):
            self.assertIsNone(row["created_by"])
            self.assertNotIn("FOREIGN_EMPLOYEE",json.dumps(row))

    def test_null_attendance_branch_and_foreign_shift_tenant_are_excluded(self):
        row=Attendance.objects.filter(staff=self.ahmad,branch=self.branch,status="Present").get()
        Attendance.objects.filter(pk=row.pk).update(branch=None)
        self.assertEqual(self.call("list_attendance_records",employee_id=self.ahmad.pk,all_branches=True)["pagination"]["total"],3)
        Attendance.objects.filter(pk=row.pk).update(branch=self.branch)
        Shift.objects.filter(pk=self.morning.pk).update(restaurant=self.foreign_restaurant)
        # Both saved Morning entries now reference a foreign-tenant shift.
        self.assertEqual(self.call("get_attendance_summary",employee_id=self.ahmad.pk)["totals"]["record_count"],1)
