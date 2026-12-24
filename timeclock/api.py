import uuid

import frappe
from frappe import _
from frappe.utils import now_datetime, time_diff_in_seconds

from timeclock import __version__, device_access, offline, throttle, undo
from timeclock.throttle import LOCKOUT_SECONDS, MAX_PIN_ATTEMPTS

UNDO_WINDOW_SECONDS = 30


@frappe.whitelist(allow_guest=True, methods=["POST"])
def device_login(key: str, pending: int | None = None):
	"""Sign a terminal in with its own key. `pending` lets a locked one say how
	many punches still wait on it."""
	return device_access.sign_in(key, pending)


@frappe.whitelist()
def get_kiosk_config(device_id: str | None = None):
	"""Kiosk behaviour flags from Timeclock Settings (single)."""
	device_access.current_device(device_id)
	settings = frappe.get_cached_doc("Timeclock Settings")
	# non-zero defaults for never-saved Singles are seeded in install.setup()
	return {
		"show_camera_preview": bool(settings.show_camera_preview),
		"show_presence": bool(settings.get("show_presence")),
		"play_sounds": bool(settings.play_sounds),
		"language": settings.get("kiosk_language") or "de",
		# site-timezone wall clock — the kiosk display syncs to this so the big
		# clock always shows the same time that punches are recorded with
		# (punch timestamps are server-side anyway, see _insert_checkin)
		"server_time": str(now_datetime()),
		"offline_enabled": bool(settings.get("offline_enabled")),
		"version": __version__,
		# a kiosk that booted from its offline cache holds a stale token —
		# this GET hands it a fresh one before it POSTs anything
		"csrf_token": frappe.sessions.get_csrf_token(),
	}


@frappe.whitelist()
def get_kiosk_employees(device_id: str | None = None):
	"""Employees shown on the kiosk grid, with a suggested direction from their last
	log. A terminal hangs in a hallway: it gets what the page needs and no more."""
	device_access.current_device(device_id)
	settings = frappe.get_cached_doc("Timeclock Settings")

	employees = frappe.get_all(
		"Employee",
		filters={"status": "Active", "timeclock_enabled": 1},
		fields=["name", "employee_name", "timeclock_badge_id"],
		order_by="employee_name asc",
	)
	if not employees:
		return []

	last_logs = frappe.db.sql(
		"""
		SELECT employee, log_type, time FROM (
			SELECT employee, log_type, time,
				ROW_NUMBER() OVER (PARTITION BY employee ORDER BY time DESC) AS rn
			FROM `tabEmployee Checkin`
			WHERE employee IN %(employees)s AND timeclock_undone_on IS NULL
		) ranked
		WHERE rn = 1
		""",
		{"employees": [e.name for e in employees]},
		as_dict=True,
	)
	by_employee = {row.employee: row for row in last_logs}

	for emp in employees:
		badge = emp.pop("timeclock_badge_id", None)
		if settings.get("offline_enabled"):
			# the kiosk's offline cache only needs to recognise a badge, never to own one
			emp["badge_hash"] = offline.badge_hash(badge) if badge else None
		last = by_employee.get(emp.name)
		if settings.get("show_presence"):
			emp["last_log_type"] = last.log_type if last else None
			emp["last_time"] = last.time if last else None
		emp["suggested_log_type"] = "OUT" if last and last.log_type == "IN" else "IN"

	return employees


@frappe.whitelist(methods=["POST"])
def punch(employee: str, log_type: str, pin: str, device_id: str | None = None):
	"""Validate the employee's PIN server-side and create an Employee Checkin."""
	device, source = device_access.current_device(device_id)

	if log_type not in ("IN", "OUT"):
		frappe.throw(_("Invalid log type"))

	emp = frappe.db.get_value(
		"Employee",
		employee,
		["name", "employee_name", "status", "timeclock_enabled"],
		as_dict=True,
	)
	if not emp or emp.status != "Active" or not emp.timeclock_enabled:
		frappe.throw(_("Employee is not enabled for the time clock"))

	if problem := throttle.pin_problem(emp.name, pin, source):
		frappe.throw(problem)
	return _insert_checkin(emp, log_type, device)


@frappe.whitelist(methods=["POST"])
def punch_badge(badge_id: str, device_id: str | None = None):
	"""QR badge scan: resolve the badge, toggle the direction from the last log
	and create an Employee Checkin. The badge is a possession factor (random
	UUID), so no PIN is required — the PIN path stays available in parallel."""
	device, _source = device_access.current_device(device_id)

	if not badge_id:
		frappe.throw(_("Missing badge"))

	attempts = ("badge_fail", f"{frappe.session.user}:{device}")
	if throttle.count(*attempts, LOCKOUT_SECONDS) > MAX_PIN_ATTEMPTS:
		frappe.throw(_("Too many unknown badges. Please wait a minute and try again."))

	emp = frappe.db.get_value(
		"Employee",
		{"timeclock_badge_id": badge_id.strip()},
		["name", "employee_name", "status", "timeclock_enabled"],
		as_dict=True,
	)
	if not emp or emp.status != "Active" or not emp.timeclock_enabled:
		frappe.throw(_("Unknown badge"))

	throttle.reset(*attempts)

	last_log_type = frappe.db.get_value(
		"Employee Checkin",
		{"employee": emp.name, "timeclock_undone_on": ("is", "not set")},
		"log_type",
		order_by="time desc",
	)
	log_type = "OUT" if last_log_type == "IN" else "IN"
	return _insert_checkin(emp, log_type, device)


@frappe.whitelist(methods=["POST"])
def undo_punch(checkin: str, device_id: str | None = None):
	"""Undo a punch right after it happened (badge scans have no confirmation step).
	Only the same kiosk device may undo, and only within the undo window."""
	device, _source = device_access.current_device(device_id)

	doc = frappe.get_doc("Employee Checkin", checkin, for_update=True)
	if (doc.device_id or "kiosk") != device:
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if time_diff_in_seconds(now_datetime(), doc.creation) > UNDO_WINDOW_SECONDS:
		frappe.throw(_("Undo window has expired"))

	if not doc.timeclock_undone_on:
		undo.undo_checkin(doc, device)
	return {"undone": checkin}


@frappe.whitelist(methods=["POST"])
def heartbeat(
	device_id: str | None = None,
	version: str | None = None,
	build: str | None = None,
	pending: int = 0,
):
	"""Every 30 s from each kiosk: registers the device, records version and the
	number of punches still waiting on it. The answer tells an outdated kiosk to
	reload (FreeKiosk never reloads on its own) and refreshes its clock offset."""
	device, _source = device_access.current_device(device_id)
	return offline.record_heartbeat(device, version, build, pending)


@frappe.whitelist(methods=["POST"])
def sync_offline_punches(punches, device_id: str | None = None):
	"""Punches the kiosk stored while it could not reach the server. Each one is
	verified here and either booked as Employee Checkin or held in quarantine.
	Idempotent per client_uuid — a retried sync never books twice.

	The answer says that a punch arrived, not how it was judged: otherwise a queue
	would be a way to find out which PIN is right."""
	device, source = device_access.current_device(device_id)
	return [
		{
			"client_uuid": result["client_uuid"],
			"status": "Error" if result["status"] == "Error" else "Received",
		}
		for result in offline.sync_punches(device, punches, source)
	]


@frappe.whitelist(methods=["POST"])
def issue_device_key(device: str):
	"""HR: create a (new) key for a terminal. The start URL is shown this once."""
	return device_access.issue_key(device)


@frappe.whitelist(methods=["POST"])
def lock_device(device: str):
	"""HR: keep a terminal out, effective with its next request."""
	device_access.lock(device)


@frappe.whitelist(methods=["POST"])
def unlock_device(device: str):
	"""HR: let a locked terminal back in with the key it has."""
	device_access.unlock(device)


@frappe.whitelist(methods=["POST"])
def book_queued_punch(name: str, employee: str | None = None, log_type: str | None = None):
	"""HR: book a quarantined punch after review."""
	return offline.book_quarantined(name, employee, log_type)


@frappe.whitelist(methods=["POST"])
def discard_queued_punch(name: str):
	"""HR: close a quarantined punch without booking it."""
	return offline.discard_quarantined(name)


@frappe.whitelist()
def get_badge_qr(employee: str):
	"""Badge QR as inline SVG for the Employee form's Time Clock tab."""
	if not frappe.has_permission("Employee", "read", doc=employee):
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	from timeclock.badge import timeclock_badge_qr_svg

	return timeclock_badge_qr_svg(employee)


@frappe.whitelist()
def generate_badge(employee: str):
	"""HR action on the Employee form: (re)issue the badge UUID. Regenerating
	invalidates the previous badge immediately (lost card scenario)."""
	if not frappe.has_permission("Employee", "write", doc=employee):
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	badge_id = uuid.uuid4().hex
	frappe.db.set_value("Employee", employee, "timeclock_badge_id", badge_id)
	return badge_id


def _insert_checkin(emp, log_type: str, device_id: str):
	checkin = frappe.get_doc(
		{
			"doctype": "Employee Checkin",
			"employee": emp.name,
			"log_type": log_type,
			"time": now_datetime(),
			"device_id": device_id,
		}
	)
	checkin.insert(ignore_permissions=True)

	return {
		"name": checkin.name,
		"employee_name": emp.employee_name,
		"log_type": log_type,
		"time": checkin.time,
	}
