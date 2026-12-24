# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

from contextlib import contextmanager

import frappe

KIOSK_USER = "timeclock-test-kiosk@example.com"


def before_tests():
	"""Bootstrap a bare test site (CI): the ERPNext setup wizard has never run
	there, so Company creation would fail on missing fixtures (warehouse types,
	fiscal year, ...). frappe only pulls before_tests hooks from the app under
	test — so timeclock wires this itself and delegates to HRMS, which completes
	the wizard and seeds HR defaults. On an already set-up site (local dev
	bench) this is a deliberate no-op to leave real data untouched."""
	if frappe.get_all("Company", limit=1):
		return

	from hrms.tests.test_utils import before_tests as hrms_before_tests

	hrms_before_tests()


def make_kiosk_user() -> str:
	"""The shared account every terminal works under."""
	from timeclock.install import KIOSK_ROLE

	if not frappe.db.exists("User", KIOSK_USER):
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": KIOSK_USER,
				"first_name": "Test Kiosk",
				"user_type": "Website User",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)
		user.add_roles(KIOSK_ROLE)
	return KIOSK_USER


def make_device(device_id: str) -> str:
	if not frappe.db.exists("Timeclock Device", device_id):
		frappe.get_doc({"doctype": "Timeclock Device", "device_id": device_id}).insert(
			ignore_permissions=True
		)
	return device_id


def key_from(issued: dict) -> str:
	return issued["url"].split("#key=")[1]


@contextmanager
def terminal(key: str | None = None):
	"""Act as a kiosk: signed in with a device's own key, or (without one) through
	the shared access every terminal used before."""
	previous = frappe.session.user
	frappe.set_user(KIOSK_USER)
	if key:
		frappe.session.data.timeclock_key_id = key.split(".")[0]
	try:
		yield
	finally:
		frappe.set_user(previous)
