# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

"""The tests' own employees on a site where another app demands more of them."""

from unittest import SkipTest
from unittest.mock import patch

import frappe

try:
	from frappe.tests import IntegrationTestCase
except ImportError:  # frappe < v16
	from frappe.tests.utils import FrappeTestCase as IntegrationTestCase

from timeclock.tests.test_api import _make_employee

HOOK = "timeclock_test_employee"


def complete_employee(employee):
	employee.employee_number = "from-the-hook"


class TestEmployeeSetup(IntegrationTestCase):
	def test_another_app_completes_the_test_employee(self):
		get_hooks = frappe.get_hooks

		def with_hook(hook=None, *args, **kwargs):
			if hook == HOOK:
				return [*get_hooks(hook, *args, **kwargs), f"{__name__}.complete_employee"]
			return get_hooks(hook, *args, **kwargs)

		with patch("frappe.get_hooks", side_effect=with_hook):
			self.assertEqual(_make_employee("Hooked").employee_number, "from-the-hook")

	def test_an_unmet_demand_skips_and_says_why(self):
		def demand(*args, **kwargs):
			frappe.throw("An employee must be linked to a person.")

		with patch("erpnext.setup.doctype.employee.employee.Employee.validate", demand):
			with self.assertRaises(SkipTest) as skipped:
				_make_employee("Demanding")
		self.assertIn("linked to a person", str(skipped.exception))
		self.assertIn(HOOK, str(skipped.exception))
