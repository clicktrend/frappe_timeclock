# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

"""Limits for guessing PINs, badges and device keys.

Every attempt is counted BEFORE it is checked and in one Redis transaction, so
parallel requests cannot slip in between "how many so far" and "one more"."""

import hmac

import frappe
from frappe import _
from frappe.utils.password import get_decrypted_password

# wrong PINs for one employee, across all terminals: a short pause for typos ...
MAX_PIN_ATTEMPTS = 5
LOCKOUT_SECONDS = 60
# ... and a long one, so that waiting out the short pause does not pay off
PIN_LONG_LIMIT = 20
PIN_LONG_SECONDS = 6 * 3600
# wrong PINs on one terminal, across all employees
PIN_DEVICE_LIMIT = 40
PIN_DEVICE_SECONDS = 3600
# wrong keys from one address
KEY_LIMIT = 20
KEY_SECONDS = 60


def _key(kind: str, subject: str):
	return frappe.cache.make_key(f"timeclock_{kind}:{subject}")


def count(kind: str, subject: str, seconds: int) -> int:
	"""Count one attempt and return the total within the running window."""
	key = _key(kind, subject)
	pipe = frappe.cache.pipeline()
	pipe.set(key, 0, ex=seconds, nx=True)
	pipe.incr(key)
	return pipe.execute()[1]


def uncount(kind: str, subject: str):
	"""Take back an attempt that turned out to be right."""
	frappe.cache.decr(_key(kind, subject))


def current(kind: str, subject: str) -> int:
	return int(frappe.cache.get(_key(kind, subject)) or 0)


def reset(kind: str, subject: str):
	frappe.cache.delete(_key(kind, subject))


def pin_problem(employee: str, pin, source: str) -> str | None:
	"""Check a PIN, online or from an offline queue. Returns the reason to refuse
	it, or None if it is right. `source` is the terminal the attempt came from."""
	stored = get_decrypted_password("Employee", employee, "timeclock_pin", raise_exception=False)
	if not stored:
		return _("No PIN is set for this employee. Please contact HR.")

	if count("pin_fail", employee, LOCKOUT_SECONDS) > MAX_PIN_ATTEMPTS:
		return _("Too many wrong attempts. Please wait a minute and try again.")
	if count("pin_fail_long", employee, PIN_LONG_SECONDS) > PIN_LONG_LIMIT:
		return _("Too many wrong PINs for this employee. Please use the badge or contact HR.")
	on_device = count("pin_fail_device", source, PIN_DEVICE_SECONDS)
	if on_device > PIN_DEVICE_LIMIT:
		uncount("pin_fail_long", employee)
		if on_device == PIN_DEVICE_LIMIT + 1:
			# a job, because the refusal rolls back whatever this request writes
			frappe.enqueue("timeclock.offline.notify_guessing", source=source)
		return _("Too many wrong PINs on this terminal. Please use a badge or try again later.")

	if not hmac.compare_digest(str(stored).encode(), str(pin or "").encode()):
		return _("Wrong PIN")

	reset("pin_fail", employee)
	uncount("pin_fail_long", employee)
	uncount("pin_fail_device", source)
	return None
