# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

import uuid
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

try:
	from frappe.tests import IntegrationTestCase
except ImportError:  # frappe < v16
	from frappe.tests.utils import FrappeTestCase as IntegrationTestCase

from timeclock import api, dashboard, device_access, offline, throttle
from timeclock.tests.test_api import PIN, _make_employee
from timeclock.tests.utils import key_from, make_device, make_kiosk_user, terminal

FRONT, BACK = "test-front", "test-back"


def _fmt(dt):
	return dt.strftime("%Y-%m-%d %H:%M:%S")


class DeviceTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.emp = _make_employee("Device", enabled=True, pin=PIN)
		cls.other = _make_employee("Neighbour", enabled=True, pin="8642")
		make_kiosk_user()

	def setUp(self):
		frappe.set_user("Administrator")
		self._settings(
			kiosk_autologin_user=make_kiosk_user(), allow_shared_access=1, show_presence=1, offline_enabled=1
		)
		for device in (FRONT, BACK):
			frappe.db.delete("Timeclock Device", {"name": device})
			make_device(device)
			throttle.reset("pin_fail_device", device)
		throttle.reset("pin_fail_device", device_access.SHARED)
		for emp in (self.emp, self.other):
			throttle.reset("pin_fail", emp.name)
			throttle.reset("pin_fail_long", emp.name)
			frappe.db.delete("Employee Checkin", {"employee": emp.name})
			frappe.db.delete("Attendance", {"employee": emp.name})

	def _settings(self, **values):
		for field, value in values.items():
			frappe.db.set_single_value("Timeclock Settings", field, value)
		frappe.clear_document_cache("Timeclock Settings", "Timeclock Settings")

	_tick = now_datetime()

	def _punch(self, **overrides):
		type(self)._tick += timedelta(seconds=2)
		kwargs = {"employee": self.emp.name, "log_type": "IN", "pin": PIN} | overrides
		with patch("timeclock.api.now_datetime", return_value=self._tick):
			return api.punch(**kwargs)

	def _own_key(self, device):
		"""Issue a key and use it once, like a tablet that was moved over."""
		key = key_from(api.issue_device_key(device))
		device_access.mark_key_used(device)
		return key

	def _queued(self, claimed, **overrides):
		return {
			"client_uuid": uuid.uuid4().hex,
			"method": "PIN",
			"employee": self.emp.name,
			"pin": PIN,
			"log_type": "IN",
			"claimed_time": _fmt(claimed),
			"device_time": _fmt(claimed),
			"clock_offset_ms": 0,
			"clock_synced_at": _fmt(claimed),
		} | overrides

	def _held(self, punch):
		return frappe.db.get_value(
			"Timeclock Queued Punch",
			{"client_uuid": punch["client_uuid"]},
			["status", "reason", "device", "checkin"],
			as_dict=True,
		)


class TestDeviceKeys(DeviceTestCase):
	def test_key_is_shown_once_and_stored_as_hash(self):
		key = key_from(api.issue_device_key(FRONT))
		doc = frappe.get_doc("Timeclock Device", FRONT)
		self.assertNotIn(key.split(".")[1], frappe.as_json(doc.as_dict()))
		self.assertEqual(doc.access, "Key Not Used Yet")

	def test_key_identifies_its_device(self):
		front, back = self._own_key(FRONT), self._own_key(BACK)
		self.assertEqual(device_access.device_for_key(front).name, FRONT)
		self.assertEqual(device_access.device_for_key(back).name, BACK)
		mixed = front.split(".")[0] + "." + back.split(".")[1]
		for wrong in (mixed, front + "x", front.split(".")[0], ".", "", "ü.ü"):
			self.assertIsNone(device_access.device_for_key(wrong))

	def test_renewed_key_replaces_the_old_one(self):
		old = self._own_key(FRONT)
		new = key_from(api.issue_device_key(FRONT))
		self.assertIsNone(device_access.device_for_key(old))
		with terminal(old), self.assertRaises(device_access.DeviceRefused):
			api.get_kiosk_config()
		with terminal(new):
			api.get_kiosk_config()

	def test_only_admins_manage_keys(self):
		with terminal():
			for call in (api.issue_device_key, api.lock_device, api.unlock_device):
				with self.assertRaises(frappe.PermissionError):
					call(FRONT)

	def test_key_needs_a_kiosk_user(self):
		self._settings(kiosk_autologin_user=None)
		with self.assertRaises(frappe.ValidationError):
			api.issue_device_key(FRONT)

	def test_saving_the_form_never_touches_access(self):
		self._own_key(FRONT)
		api.lock_device(FRONT)
		doc = frappe.get_doc("Timeclock Device", FRONT)
		doc.update({"label": "Entrance", "locked": 0, "own_key_only": 0, "key_hash": "x"})
		doc.save()
		doc.reload()
		self.assertEqual((doc.label, doc.locked, doc.own_key_only), ("Entrance", 1, 1))
		self.assertNotEqual(doc.key_hash, "x")


class TestDeviceIdentity(DeviceTestCase):
	def test_punch_follows_the_sign_in_not_the_claim(self):
		with terminal(self._own_key(FRONT)):
			result = self._punch(device_id=BACK)
		self.assertEqual(frappe.db.get_value("Employee Checkin", result["name"], "device_id"), FRONT)

	def test_badge_follows_the_sign_in(self):
		badge = api.generate_badge(self.emp.name)
		with terminal(self._own_key(FRONT)):
			result = api.punch_badge(badge_id=badge, device_id=BACK)
		self.assertEqual(frappe.db.get_value("Employee Checkin", result["name"], "device_id"), FRONT)

	def test_undo_only_from_the_signed_in_device(self):
		front, back = self._own_key(FRONT), self._own_key(BACK)
		with terminal(front):
			result = self._punch()
		with terminal(back), self.assertRaises(frappe.PermissionError):
			api.undo_punch(checkin=result["name"], device_id=FRONT)
		with terminal(front):
			api.undo_punch(checkin=result["name"])

	def test_heartbeat_and_sync_follow_the_sign_in(self):
		punch = self._queued(now_datetime() - timedelta(hours=1))
		with terminal(self._own_key(FRONT)):
			api.heartbeat(device_id=BACK, version="t", build="t", pending=4)
			api.sync_offline_punches(device_id=BACK, punches=[punch])
		self.assertEqual(frappe.db.get_value("Timeclock Device", FRONT, "pending_punches"), 4)
		self.assertFalse(frappe.db.get_value("Timeclock Device", BACK, "last_seen"))
		self.assertEqual(self._held(punch).device, FRONT)

	def test_shared_access_cannot_speak_for_a_device_with_its_own_key(self):
		self._own_key(FRONT)
		with terminal():
			for claim in (FRONT, FRONT.upper(), f" {FRONT} "):
				with self.assertRaises(device_access.DeviceRefused):
					self._punch(device_id=claim)
			with self.assertRaises(device_access.DeviceRefused):
				api.heartbeat(device_id=FRONT)
			with self.assertRaises(device_access.DeviceRefused):
				api.sync_offline_punches(device_id=FRONT, punches=[])


class TestLockedDevice(DeviceTestCase):
	def test_locked_device_reaches_nothing_the_other_goes_on(self):
		front, back = self._own_key(FRONT), self._own_key(BACK)
		badge = api.generate_badge(self.emp.name)
		with terminal(front):
			mine = self._punch()
		api.lock_device(FRONT)
		calls = (
			lambda: api.get_kiosk_config(),
			lambda: api.get_kiosk_employees(),
			lambda: self._punch(),
			lambda: api.punch_badge(badge_id=badge),
			lambda: api.undo_punch(checkin=mine["name"]),
			lambda: api.heartbeat(),
			lambda: api.sync_offline_punches(punches=[self._queued(now_datetime())]),
		)
		with terminal(front):
			for call in calls:
				with self.assertRaises(device_access.DeviceRefused):
					call()
		with terminal(back):
			self._punch()

	def test_locked_name_is_refused_for_shared_access_too(self):
		api.lock_device(FRONT)
		with terminal(), self.assertRaises(device_access.DeviceRefused):
			self._punch(device_id=FRONT)

	def test_unlocking_restores_the_same_key(self):
		key = self._own_key(FRONT)
		api.lock_device(FRONT)
		self.assertEqual(frappe.db.get_value("Timeclock Device", FRONT, "access"), "Locked")
		api.unlock_device(FRONT)
		with terminal(key):
			self._punch()
		self.assertEqual(frappe.db.get_value("Timeclock Device", FRONT, "access"), "Own Key")

	def test_locked_device_raises_no_offline_alert(self):
		self._settings(
			device_alert_minutes=15,
			device_alert_recipients="hr@example.com",
			device_alert_from="00:00:00",
			device_alert_to="23:59:59",
			device_alert_weekends=1,
		)
		frappe.db.delete("Timeclock Device", {"name": ("!=", FRONT)})
		values = {"status": "Online", "last_seen": now_datetime() - timedelta(hours=1)}
		frappe.db.set_value("Timeclock Device", FRONT, values)
		api.lock_device(FRONT)
		with patch("timeclock.offline.frappe.sendmail") as sendmail:
			offline.check_devices()
		sendmail.assert_not_called()

	def test_queue_before_during_and_after_a_lock(self):
		key = self._own_key(FRONT)
		now = now_datetime()
		before, during, after = (
			self._queued(now - timedelta(hours=5)),
			self._queued(now - timedelta(hours=3), log_type="OUT"),
			self._queued(now - timedelta(hours=1)),
		)
		with patch("timeclock.device_access.now_datetime", return_value=now - timedelta(hours=4)):
			api.lock_device(FRONT)
		with terminal(key), self.assertRaises(device_access.DeviceRefused):
			api.sync_offline_punches(punches=[before, during, after])
		with patch("timeclock.device_access.now_datetime", return_value=now - timedelta(hours=2)):
			api.unlock_device(FRONT)
		with terminal(key):
			answers = api.sync_offline_punches(punches=[before, during, after])
		self.assertEqual({a["status"] for a in answers}, {"Received"})
		self.assertEqual(self._held(before).status, "Booked")
		self.assertEqual(self._held(during).status, "Quarantine")
		self.assertEqual(self._held(after).status, "Booked")

	def test_second_lock_keeps_the_first_period_under_review(self):
		key = self._own_key(FRONT)
		now = now_datetime()
		for hours, call in (
			(9, api.lock_device),
			(8, api.unlock_device),
			(4, api.lock_device),
			(3, api.unlock_device),
		):
			with patch("timeclock.device_access.now_datetime", return_value=now - timedelta(hours=hours)):
				call(FRONT)
		punch = self._queued(now - timedelta(hours=8, minutes=30))
		with terminal(key):
			api.sync_offline_punches(punches=[punch])
		self.assertEqual(self._held(punch).status, "Quarantine")

	def test_queue_survives_a_new_key(self):
		self._own_key(FRONT)
		punch = self._queued(now_datetime() - timedelta(hours=1))
		new = key_from(api.issue_device_key(FRONT))
		with terminal(new):
			api.sync_offline_punches(punches=[punch])
		self.assertEqual(self._held(punch).status, "Booked")


class TestSharedAccess(DeviceTestCase):
	def test_old_terminal_goes_on_until_its_own_key_was_used(self):
		with terminal():
			self._punch(device_id=FRONT)
		key = key_from(api.issue_device_key(FRONT))
		with terminal():
			self._punch(device_id=FRONT)
		device_access.mark_key_used(FRONT)
		with terminal(), self.assertRaises(device_access.DeviceRefused):
			self._punch(device_id=FRONT)
		with terminal(key):
			self._punch()

	def test_old_terminal_with_a_free_form_name_goes_on(self):
		with terminal():
			result = self._punch(device_id="Front door (left)")
		self.assertEqual(
			frappe.db.get_value("Employee Checkin", result["name"], "device_id"), "Front door (left)"
		)

	def test_shared_access_can_be_switched_off(self):
		key = self._own_key(FRONT)
		self._settings(allow_shared_access=0)
		with terminal():
			for call in (api.get_kiosk_config, api.get_kiosk_employees, lambda: self._punch(device_id=BACK)):
				with self.assertRaises(device_access.DeviceRefused):
					call()
		with terminal(key):
			self._punch()
		# an admin previewing the kiosk from the desk is not a terminal
		api.get_kiosk_config()

	def test_overview_names_the_devices_still_missing(self):
		self._own_key(FRONT)
		api.issue_device_key(BACK)
		missing = device_access.devices_without_own_key()
		self.assertNotIn(FRONT, missing)
		self.assertIn(BACK, missing)

	def test_update_keeps_the_old_behaviour(self):
		from timeclock.patches import keep_shared_access

		fields = ("allow_shared_access", "show_presence")
		frappe.db.delete("Singles", {"doctype": "Timeclock Settings", "field": ("in", fields)})
		keep_shared_access.execute()
		for field in fields:
			self.assertEqual(frappe.db.get_single_value("Timeclock Settings", field, cache=False), 1)
		# a second run respects what the admin decided since
		self._settings(allow_shared_access=0)
		keep_shared_access.execute()
		self.assertEqual(
			frappe.db.get_single_value("Timeclock Settings", "allow_shared_access", cache=False), 0
		)


class TestAnswers(DeviceTestCase):
	def _entry(self):
		return next(e for e in api.get_kiosk_employees() if e["name"] == self.emp.name)

	def test_grid_without_presence(self):
		self._punch()
		self._settings(show_presence=0)
		self.assertEqual(set(self._entry()), {"name", "employee_name", "badge_hash", "suggested_log_type"})
		self.assertEqual(self._entry()["suggested_log_type"], "OUT")

	def test_grid_with_presence(self):
		self._punch()
		self.assertEqual(self._entry()["last_log_type"], "IN")
		self.assertTrue(self._entry()["last_time"])

	def test_config_tells_the_page_to_hide_presence(self):
		self._settings(show_presence=0)
		self.assertIs(api.get_kiosk_config().get("show_presence"), False)

	def test_config_tells_the_page_to_show_presence(self):
		self._settings(show_presence=1)
		self.assertIs(api.get_kiosk_config().get("show_presence"), True)

	def test_badge_hash_only_for_offline_mode(self):
		self._settings(offline_enabled=0)
		self.assertNotIn("badge_hash", self._entry())

	def test_punch_answer_holds_only_what_the_screen_shows(self):
		self.assertEqual(set(self._punch()), {"name", "employee_name", "log_type", "time"})

	def test_sync_answer_does_not_tell_how_a_punch_was_judged(self):
		good = self._queued(now_datetime() - timedelta(hours=2))
		bad = self._queued(now_datetime() - timedelta(hours=1), pin="0000")
		answers = api.sync_offline_punches(device_id=FRONT, punches=[good, bad])
		self.assertEqual({a["status"] for a in answers}, {"Received"})
		self.assertEqual({frozenset(a) for a in answers}, {frozenset(("client_uuid", "status"))})


class TestUndo(DeviceTestCase):
	def _undone(self, **punch):
		result = self._punch(device_id=FRONT, **punch)
		api.undo_punch(checkin=result["name"], device_id=FRONT)
		return frappe.get_doc("Employee Checkin", result["name"])

	def test_undone_punch_stays_with_its_trail(self):
		doc = self._undone()
		self.assertEqual(doc.skip_auto_attendance, 1)
		self.assertTrue(doc.timeclock_undone_on)
		self.assertEqual(doc.timeclock_undone_by, "Administrator")
		self.assertEqual(doc.timeclock_undone_device, FRONT)

	def test_undone_punch_counts_nowhere(self):
		badge = api.generate_badge(self.emp.name)
		present, today = dashboard.present_now(), dashboard.checkins_today()
		self._undone()
		self.assertEqual(dashboard.present_now(), present)
		self.assertEqual(dashboard.checkins_today(), today)
		entry = next(e for e in api.get_kiosk_employees() if e["name"] == self.emp.name)
		self.assertEqual(entry["suggested_log_type"], "IN")
		self.assertEqual(api.punch_badge(badge_id=badge, device_id=FRONT)["log_type"], "IN")

	def test_undone_punch_does_not_block_the_same_punch_offline(self):
		undone = self._undone()
		punch = self._queued(undone.time - timedelta(seconds=30))
		api.sync_offline_punches(device_id=FRONT, punches=[punch])
		self.assertEqual(self._held(punch).status, "Booked")

	def test_undoing_twice_changes_nothing(self):
		doc = self._undone()
		api.undo_punch(checkin=doc.name, device_id=FRONT)
		doc.reload()
		self.assertTrue(doc.timeclock_undone_on)

	def _shift(self):
		name = "Timeclock Test Shift"
		if not frappe.db.exists("Shift Type", name):
			frappe.get_doc(
				{
					"doctype": "Shift Type",
					"name": name,
					"start_time": "08:00:00",
					"end_time": "16:00:00",
					"enable_auto_attendance": 1,
					"determine_check_in_and_check_out": "Strictly based on Log Type in Employee Checkin",
					"working_hours_calculation_based_on": "First Check-in and Last Check-out",
					"allow_check_out_after_shift_end_time": 60,
					"process_attendance_after": frappe.utils.add_days(None, -5),
				}
			).insert(ignore_permissions=True)
		frappe.db.set_value("Shift Type", name, "last_sync_of_checkin", now_datetime())
		frappe.db.set_value("Employee", self.emp.name, "default_shift", name)
		frappe.clear_document_cache("Employee", self.emp.name)
		return frappe.get_doc("Shift Type", name)

	def _day_with_attendance(self):
		"""Yesterday 08:00 to 12:00 and a mistaken OUT at 16:00, already evaluated."""
		shift = self._shift()
		day = frappe.utils.get_datetime(frappe.utils.add_days(frappe.utils.nowdate(), -1))
		names = []
		for hour, log_type in ((8, "IN"), (12, "OUT"), (16, "OUT")):
			with patch("timeclock.api.now_datetime", return_value=day + timedelta(hours=hour)):
				names.append(api.punch(self.emp.name, log_type, PIN, FRONT)["name"])
		logs = shift.get_employee_checkins()
		shift._process(logs)
		attendance = frappe.db.get_value("Employee Checkin", names[-1], "attendance")
		self.assertTrue(attendance)
		self.assertEqual(frappe.db.get_value("Attendance", attendance, "working_hours"), 8)
		return shift, names, attendance

	def test_undo_after_attendance_was_created(self):
		shift, names, attendance = self._day_with_attendance()
		api.undo_punch(checkin=names[-1], device_id=FRONT)
		self.assertEqual(frappe.db.get_value("Attendance", attendance, "docstatus"), 2)

		shift._process(shift.get_employee_checkins())
		again = frappe.db.get_value("Employee Checkin", names[0], "attendance")
		self.assertNotEqual(again, attendance)
		self.assertEqual(frappe.db.get_value("Attendance", again, "working_hours"), 4)
		self.assertFalse(frappe.db.get_value("Employee Checkin", names[-1], "attendance"))
		self.assertTrue(frappe.db.exists("Employee Checkin", names[-1]))

	def test_attendance_that_cannot_be_reopened_is_reported(self):
		_shift, names, attendance = self._day_with_attendance()
		frappe.db.set_value("Attendance", attendance, "leave_type", "Test Leave")
		with patch("timeclock.offline.notify_undo_after_attendance") as notify:
			api.undo_punch(checkin=names[-1], device_id=FRONT)
		notify.assert_called_once()
		self.assertEqual(frappe.db.get_value("Attendance", attendance, "docstatus"), 1)
		self.assertTrue(frappe.db.get_value("Employee Checkin", names[-1], "timeclock_undone_on"))


class TestGuessing(DeviceTestCase):
	def _wrong(self, **overrides):
		with self.assertRaises(frappe.ValidationError):
			self._punch(pin="0000", **overrides)

	def test_pin_attempts_count_across_devices(self):
		front, back = self._own_key(FRONT), self._own_key(BACK)
		for i in range(api.MAX_PIN_ATTEMPTS):
			with terminal(front if i % 2 else back):
				self._wrong()
		with terminal(front), self.assertRaises(frappe.ValidationError):
			self._punch()

	def test_pin_attempts_add_up_over_the_minutes(self):
		for _i in range(throttle.PIN_LONG_LIMIT):
			throttle.reset("pin_fail", self.emp.name)
			self._wrong()
		throttle.reset("pin_fail", self.emp.name)
		throttle.reset("pin_fail_device", device_access.SHARED)
		with self.assertRaises(frappe.ValidationError):
			self._punch()

	def test_one_device_cannot_try_many_employees(self):
		with patch.object(throttle, "PIN_DEVICE_LIMIT", 3), patch("frappe.enqueue") as enqueue:
			for name in ("a", "b", "c"):
				throttle.reset("pin_fail", name)
				throttle.count("pin_fail_device", FRONT, 60)
			with terminal(self._own_key(FRONT)):
				for _i in range(2):
					with self.assertRaises(frappe.ValidationError):
						self._punch()
			enqueue.assert_called_once()
			with terminal(self._own_key(BACK)):
				self._punch()

	def test_right_pin_is_not_counted(self):
		for _i in range(3):
			self._punch()
		self.assertEqual(throttle.current("pin_fail_long", self.emp.name), 0)
		self.assertEqual(throttle.current("pin_fail_device", device_access.SHARED), 0)

	def test_offline_queue_is_no_way_around_the_limit(self):
		start = now_datetime() - timedelta(hours=20)
		wrong = [
			self._queued(start + timedelta(minutes=10 * i), pin="0000") for i in range(api.MAX_PIN_ATTEMPTS)
		]
		right = self._queued(start + timedelta(hours=10))
		api.sync_offline_punches(device_id=FRONT, punches=[*wrong, right])
		held = self._held(right)
		self.assertEqual(held.status, "Quarantine")
		self.assertFalse(held.checkin)

	def test_non_ascii_pin_is_just_wrong(self):
		with self.assertRaises(frappe.ValidationError):
			self._punch(pin="äöü€")
