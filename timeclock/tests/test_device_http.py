# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

"""Device access through the real WSGI application: cookies, sessions and the
request guard only exist there."""

from threading import Thread
from unittest.mock import patch

import frappe
from frappe.utils import get_test_client

try:
	from frappe.tests import IntegrationTestCase
except ImportError:  # frappe < v16
	from frappe.tests.utils import FrappeTestCase as IntegrationTestCase

from timeclock import api
from timeclock.tests.test_api import PIN, _make_employee
from timeclock.tests.utils import key_from, make_device, make_kiosk_user

FRONT, BACK = "test-http-front", "test-http-back"
SHARED_TOKEN = "test-only-shared-token-0123456789"
METHOD = "/api/method/timeclock.api."


class Tablet:
	"""A browser with its own cookie jar."""

	def __init__(self):
		self.client = get_test_client()
		self.csrf = None

	def _request(self, method, path, **kwargs):
		site, answer = frappe.local.site, []

		def run():
			with patch("frappe.app.get_site_name", return_value=site):
				answer.append(getattr(self.client, method)(path, **kwargs))

		thread = Thread(target=run)
		thread.start()
		thread.join()
		# other tests must see what the request committed
		frappe.db.rollback()
		return answer[0]

	def get(self, path):
		return self._request("get", path, headers={"Accept": "application/json"})

	def post(self, method, **data):
		headers = {"Accept": "application/json"}
		if self.csrf:
			headers["X-Frappe-CSRF-Token"] = self.csrf
		return self._request("post", METHOD + method, json=data, headers=headers)

	def sign_in(self, key, **data):
		answer = self.post("device_login", key=key, **data)
		if answer.status_code == 200:
			self.csrf = answer.json["message"]["csrf_token"]
		return answer


class TestDeviceHttp(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.saved = {
			f: frappe.db.get_single_value("Timeclock Settings", f)
			for f in ("kiosk_autologin_user", "kiosk_autologin_token", "allow_shared_access")
		}
		cls.emp = _make_employee("Http", enabled=True, pin=PIN)
		cls._settings(
			kiosk_autologin_user=make_kiosk_user(), kiosk_autologin_token=SHARED_TOKEN, allow_shared_access=1
		)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete("Employee Checkin", {"employee": cls.emp.name})
		frappe.delete_doc("Employee", cls.emp.name, force=True)
		frappe.db.delete("Timeclock Device", {"name": ("in", (FRONT, BACK))})
		cls._settings(**cls.saved)
		frappe.db.commit()
		super().tearDownClass()

	@classmethod
	def _settings(cls, **values):
		for field, value in values.items():
			frappe.db.set_single_value("Timeclock Settings", field, value)
		frappe.clear_document_cache("Timeclock Settings", "Timeclock Settings")

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Timeclock Device", {"name": ("in", (FRONT, BACK))})
		frappe.db.delete("Employee Checkin", {"employee": self.emp.name})
		self.keys = {device: key_from(api.issue_device_key(make_device(device))) for device in (FRONT, BACK)}
		self._settings(allow_shared_access=1)
		frappe.cache.delete_keys("timeclock_")
		frappe.db.commit()

	def assertRefused(self, answer, what=None):
		# 401 while the browser still sends the cookie of the ended session, 403 afterwards
		self.assertIn(answer.status_code, (401, 403), what)

	def _signed_in(self, device):
		tablet = Tablet()
		self.assertEqual(tablet.sign_in(self.keys[device]).status_code, 200)
		return tablet

	def _punch(self, tablet, log_type="IN", **data):
		return tablet.post("punch", employee=self.emp.name, log_type=log_type, pin=PIN, **data)

	def _lock(self, device):
		api.lock_device(device)
		frappe.db.commit()

	def test_two_devices_one_locked(self):
		front, back = self._signed_in(FRONT), self._signed_in(BACK)
		punched = self._punch(front, device_id=BACK)
		self.assertEqual(punched.status_code, 200)
		name = punched.json["message"]["name"]
		self.assertEqual(frappe.db.get_value("Employee Checkin", name, "device_id"), FRONT)
		self.assertEqual(back.post("undo_punch", checkin=name, device_id=FRONT).status_code, 403)

		self._lock(FRONT)
		for path in (
			METHOD + "get_kiosk_config",
			METHOD + "get_kiosk_employees",
			"/api/method/frappe.auth.get_logged_user",
			"/api/resource/Employee",
			"/api/v2/document/Employee",
			"/api/method/frappe.client.get_list?doctype=Employee",
		):
			self.assertRefused(front.get(path), path)
		for method, data in (
			("undo_punch", {"checkin": name}),
			("heartbeat", {}),
			("sync_offline_punches", {"punches": []}),
		):
			self.assertRefused(front.post(method, **data), method)
		self.assertRefused(self._punch(front, "OUT"))
		refused = front.sign_in(self.keys[FRONT], pending=7)
		self.assertEqual((refused.status_code, refused.json["exc_type"]), (403, "DeviceRefused"))
		self.assertEqual(frappe.db.get_value("Timeclock Device", FRONT, "pending_punches"), 7)
		self.assertTrue(frappe.db.get_value("Timeclock Device", FRONT, "last_refused"))
		self.assertEqual(self._punch(back, "OUT").status_code, 200)

	def test_running_session_ends_with_a_new_key(self):
		front = self._signed_in(FRONT)
		new = key_from(api.issue_device_key(FRONT))
		frappe.db.commit()
		self.assertRefused(front.get(METHOD + "get_kiosk_config"))
		self.assertEqual(front.sign_in(self.keys[FRONT]).status_code, 403)
		self.assertEqual(front.sign_in(new).status_code, 200)
		self.assertEqual(self._punch(front).status_code, 200)

	def test_device_session_reaches_only_the_kiosk(self):
		front = self._signed_in(FRONT)
		self.assertEqual(front.get(METHOD + "get_kiosk_config").status_code, 200)
		self.assertEqual(front.get("/kiosk").status_code, 200)
		for path in (
			"/api/method/frappe.auth.get_logged_user",
			"/api/resource/User",
			"/api/v2/method/timeclock.api.get_kiosk_config",
			"/?cmd=frappe.auth.get_logged_user",
			"/me",
		):
			self.assertRefused(front.get(path), path)

	def test_moving_an_old_terminal_over(self):
		tablet = Tablet()
		self.assertEqual(tablet.get(f"/kiosk?device={FRONT}&token={SHARED_TOKEN}").status_code, 200)
		config = tablet.get(METHOD + "get_kiosk_config")
		self.assertEqual(config.status_code, 200)
		tablet.csrf = config.json["message"]["csrf_token"]
		self.assertEqual(self._punch(tablet, device_id=FRONT).status_code, 200)

		self.assertEqual(tablet.sign_in(self.keys[FRONT]).status_code, 200)
		self.assertEqual(self._punch(tablet, "OUT", device_id=BACK).status_code, 200)
		left_behind = Tablet()
		left_behind.get(f"/kiosk?device={BACK}&token={SHARED_TOKEN}")
		left_behind.csrf = left_behind.get(METHOD + "get_kiosk_config").json["message"]["csrf_token"]
		self.assertEqual(self._punch(left_behind, "IN", device_id=FRONT).status_code, 403)

		settings = frappe.get_doc("Timeclock Settings")
		settings.allow_shared_access = 0
		settings.save()
		frappe.db.commit()
		self.assertRefused(left_behind.get(METHOD + "get_kiosk_config"))
		again = Tablet()
		again.get(f"/kiosk?device={BACK}&token={SHARED_TOKEN}")
		self.assertRefused(again.get(METHOD + "get_kiosk_config"))
		self.assertEqual(tablet.get(METHOD + "get_kiosk_config").status_code, 200)

	def test_changed_shared_token_ends_running_shared_sessions(self):
		old = Tablet()
		old.get(f"/kiosk?token={SHARED_TOKEN}")
		device = self._signed_in(FRONT)
		self.assertEqual(old.get(METHOD + "get_kiosk_config").status_code, 200)
		settings = frappe.get_doc("Timeclock Settings")
		settings.kiosk_autologin_token = SHARED_TOKEN + "-changed"
		settings.save()
		frappe.db.commit()
		try:
			self.assertRefused(old.get(METHOD + "get_kiosk_config"))
			self.assertEqual(device.get(METHOD + "get_kiosk_config").status_code, 200)
		finally:
			self._settings(kiosk_autologin_token=SHARED_TOKEN)
			frappe.db.commit()

	def test_key_works_as_token_for_browsers_that_drop_the_fragment(self):
		tablet = Tablet()
		self.assertEqual(tablet.get(f"/kiosk?token={self.keys[FRONT]}").status_code, 200)
		config = tablet.get(METHOD + "get_kiosk_config")
		tablet.csrf = config.json["message"]["csrf_token"]
		name = self._punch(tablet, device_id=BACK).json["message"]["name"]
		self.assertEqual(frappe.db.get_value("Employee Checkin", name, "device_id"), FRONT)

	def test_shared_token_signs_in_again_after_the_session_expired(self):
		tablet = Tablet()
		tablet.get(f"/kiosk?token={SHARED_TOKEN}")
		frappe.sessions.clear_sessions(make_kiosk_user(), force=True)
		tablet.get(f"/kiosk?token={SHARED_TOKEN}")
		self.assertEqual(tablet.get(METHOD + "get_kiosk_config").status_code, 200)

	def test_guessing_keys_is_slowed_down(self):
		tablet = Tablet()
		codes = {tablet.sign_in(f"{i:010x}.{'0' * 40}").status_code for i in range(25)}
		self.assertEqual(codes, {403, 429})

	def test_guest_gets_the_page_but_no_data(self):
		tablet = Tablet()
		self.assertEqual(tablet.get("/kiosk").status_code, 200)
		self.assertRefused(tablet.get(METHOD + "get_kiosk_employees"))

	def test_punches_are_not_accepted_as_get(self):
		front = self._signed_in(FRONT)
		answer = front.get(METHOD + f"punch?employee={self.emp.name}&log_type=IN&pin={PIN}")
		self.assertNotEqual(answer.status_code, 200)
