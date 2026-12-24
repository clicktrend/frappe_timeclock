# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

"""Taking a punch back without losing it.

The Employee Checkin stays. HRMS' own "Skip Auto Attendance" flag takes it out of
the evaluation, three fields say who undid it, when and at which device, and the
version trail of Employee Checkin records the change."""

import frappe
from frappe import _
from frappe.utils import now_datetime

from timeclock import offline


def undo_checkin(doc, device: str):
	attendance = doc.attendance
	reopened = not attendance or _reopen(attendance, doc.name)
	if reopened:
		doc.attendance = None
	doc.update(
		{
			"skip_auto_attendance": 1,
			"timeclock_undone_on": now_datetime(),
			"timeclock_undone_by": frappe.session.user,
			"timeclock_undone_device": device,
		}
	)
	doc.flags.ignore_permissions = True
	# nothing about the punch itself changes — HRMS' checks belong to creating it
	doc.flags.ignore_validate = True
	doc.save()
	if not reopened:
		offline.notify_undo_after_attendance(doc, attendance)


def _reopen(name: str, checkin: str) -> bool:
	"""The shift was already evaluated with this punch. Cancelling the attendance
	releases its other punches, and the next Auto Attendance run evaluates them
	again. An attendance that also carries a leave or a request is HR's call."""
	attendance = frappe.get_doc("Attendance", name)
	if attendance.docstatus == 2:
		return True
	if attendance.docstatus != 1 or any(
		attendance.get(field) for field in ("leave_type", "leave_application", "attendance_request")
	):
		return False

	frappe.db.savepoint("timeclock_reopen")
	try:
		attendance.flags.ignore_permissions = True
		attendance.cancel()
		attendance.add_comment(
			"Info",
			_("Cancelled because punch {0} was undone. Auto Attendance marks the day again.").format(checkin),
		)
	except Exception:
		frappe.db.rollback(save_point="timeclock_reopen")
		frappe.log_error(title="Timeclock: could not reopen attendance after undo")
		return False
	finally:
		frappe.clear_messages()
	return True
