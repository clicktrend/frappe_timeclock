# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

"""Dashboard board and number cards under different role setups.

Role permissions are changed here the way a site or another app does it: in the Role
Permission Manager and with User Permissions."""

import random
from unittest import SkipTest

import frappe
from frappe.permissions import add_permission, add_user_permission, update_permission_property
from frappe.utils import add_days, now_datetime, today

try:
	from frappe.tests import IntegrationTestCase
except ImportError:  # frappe < v16
	from frappe.tests.utils import FrappeTestCase as IntegrationTestCase

from timeclock import dashboard
from timeclock.tests.test_api import _make_employee

FIGURES = ("present_now", "checkins_today", "missing_out", "absent_today")


class TestDashboardRights(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		conditions = frappe.get_hooks("permission_query_conditions")
		for doctype in ("Employee", "Employee Checkin", "Attendance"):
			readers = {p.role for p in frappe.get_meta(doctype).permissions if p.read}
			if conditions.get(doctype) or "HR Manager" not in readers:
				reason = f"These tests assume the standard rights on {doctype}, this site has its own."
				print(reason)
				raise SkipTest(reason)

	def setUp(self):
		frappe.set_user("Administrator")
		# three employees of one company, each present, one forgotten and one absent
		self.present = self._employee("Present", hours_ago=0)
		self.other = self._employee("Other", hours_ago=0)
		self.forgot = self._employee("Forgot", hours_ago=48)
		for emp in (self.present, self.forgot):
			frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": emp.name,
					"attendance_date": today(),
					"status": "Absent",
					"company": emp.company,
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.clear_cache()

	def _employee(self, first_name, hours_ago):
		emp = _make_employee(first_name)
		time = add_days(now_datetime().replace(microsecond=0), -(hours_ago // 24))
		frappe.get_doc(
			{"doctype": "Employee Checkin", "employee": emp.name, "log_type": "IN", "time": time}
		).insert(ignore_permissions=True)
		return emp

	def _account(self, *roles):
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"tc-board-{frappe.generate_hash(length=8)}@example.com",
				"first_name": "Board",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)
		user.add_roles(*roles)
		return user.name

	def _forbid(self, doctype, role="HR Manager"):
		add_permission(doctype, role, 0)
		update_permission_property(doctype, role, 0, "read", 0, validate=False)
		update_permission_property(doctype, role, 0, "select", 0, validate=False)
		frappe.clear_cache(doctype=doctype)

	def _board(self):
		names = {e.employee_name for e in (self.present, self.other, self.forgot)}
		return {r["employee_name"] for r in dashboard.get_present_board()} & names

	def _figures(self):
		return {name: getattr(dashboard, name)() for name in FIGURES}

	def _assert_refused(self, *functions):
		for name in functions:
			with self.subTest(name), self.assertRaises(frappe.PermissionError):
				getattr(dashboard, name)()

	# ---- unchanged for the standard roles ----

	def test_standard_roles_see_everybody(self):
		everything = self._figures()
		for roles in (("HR Manager",), ("System Manager",), ("System Manager", "HR Manager")):
			with self.subTest(roles):
				frappe.set_user("Administrator")
				frappe.set_user(self._account(*roles))
				self.assertEqual(self._board(), {self.present.employee_name, self.other.employee_name})
				self.assertEqual(self._figures(), everything)

	# ---- with other role permissions and User Permissions ----

	def test_employee_rights_apply(self):
		self._forbid("Employee")
		frappe.set_user(self._account("HR Manager"))
		self._assert_refused(
			"get_present_board", "present_now", "checkins_today", "missing_out", "absent_today"
		)

	def test_checkin_rights_apply(self):
		self._forbid("Employee Checkin")
		frappe.set_user(self._account("HR Manager"))
		self._assert_refused("get_present_board", "present_now", "checkins_today", "missing_out")

	def test_attendance_rights_apply(self):
		self._forbid("Attendance")
		frappe.set_user(self._account("HR Manager"))
		self._assert_refused("absent_today")

	def _assert_only_present(self, user):
		"""`user` may read `present` only."""
		frappe.set_user(user)
		self.assertEqual(self._board(), {self.present.employee_name})
		self.assertEqual(
			self._figures(),
			{"present_now": 1, "checkins_today": 1, "missing_out": 0, "absent_today": 1},
		)

	def test_user_permission_on_one_employee(self):
		user = self._account("HR Manager")
		add_user_permission("Employee", self.present.name, user, ignore_permissions=True)
		self._assert_only_present(user)

	def test_system_manager_with_a_user_permission(self):
		user = self._account("System Manager")
		add_user_permission("Employee", self.present.name, user, ignore_permissions=True)
		frappe.set_user(user)
		self._assert_refused(
			"get_present_board", "present_now", "checkins_today", "missing_out", "absent_today"
		)

	def test_user_permission_on_a_company(self):
		company = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "Timeclock Board Test Co",
				"abbr": "TCBT",
				"default_currency": "EUR",
				"country": "Germany",
			}
		).insert(ignore_permissions=True)
		elsewhere = self._employee("Elsewhere", hours_ago=0)
		frappe.db.set_value("Employee", elsewhere.name, "company", company.name)
		user = self._account("HR Manager")
		add_user_permission("Company", company.name, user, ignore_permissions=True)

		frappe.set_user(user)
		self.assertEqual(
			[r["employee_name"] for r in dashboard.get_present_board()], [elsewhere.employee_name]
		)
		self.assertEqual(
			self._figures(),
			{"present_now": 1, "checkins_today": 1, "missing_out": 0, "absent_today": 0},
		)

	def test_random_user_permissions(self):
		rng = random.Random(5148)
		employees = [self.present, self.other, self.forgot]
		for round_ in range(6):
			allowed = rng.sample(employees, rng.randint(1, 2))
			with self.subTest(round_, allowed=[e.first_name for e in allowed]):
				frappe.set_user("Administrator")
				user = self._account("HR Manager")
				for emp in allowed:
					add_user_permission("Employee", emp.name, user, ignore_permissions=True)
				frappe.set_user(user)
				expected = {e.employee_name for e in allowed} - {self.forgot.employee_name}
				self.assertEqual(self._board(), expected)
				self.assertEqual(dashboard.present_now(), len(expected))
				self.assertEqual(dashboard.checkins_today(), len(expected))
				self.assertEqual(dashboard.missing_out(), int(self.forgot in allowed))
