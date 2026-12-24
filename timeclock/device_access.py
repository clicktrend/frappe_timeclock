# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

"""Which terminal is talking to us, and may it?

Every terminal can have its own key. Signing in with it starts a session of the
kiosk user that carries the key's public half; from then on the device follows
from the session, never from what a request claims. The guard runs on every
request, so locking a device or renewing its key takes effect immediately.

Shared access (one token or login for all terminals, the device name taken from
the URL) stays available for installations that still use it, until an admin
switches it off. It can never speak for a device that already uses its own key.
"""

import hashlib
import hmac
import secrets
from datetime import timedelta

import frappe
from frappe import _
from frappe.sessions import delete_session
from frappe.utils import cint, get_datetime, get_url, now_datetime

from timeclock import throttle
from timeclock.install import KIOSK_ROLE

SESSION_KEY = "timeclock_key_id"
# counts as one source for the guessing limits: the name behind it is only claimed
SHARED = "shared access"

# all a session signed in with a device key can reach
DEVICE_PATHS = {
	"/kiosk",
	"/kiosk-sw.js",
	"/api/method/logout",
	*(
		f"/api/method/timeclock.api.{method}"
		for method in (
			"device_login",
			"get_kiosk_config",
			"get_kiosk_employees",
			"punch",
			"punch_badge",
			"undo_punch",
			"heartbeat",
			"sync_offline_punches",
		)
	),
}

DEVICE_FIELDS = ["name", "locked", "own_key_only", "key_hash", "key_id", "key_first_used"]


class DeviceRefused(frappe.PermissionError):
	"""The terminal itself is not (or no longer) allowed — the kiosk page tells this
	apart from every other error by the name of this class."""


def _refuse():
	frappe.throw(_("This terminal is not authorized."), DeviceRefused)


# ---------------------------------------------------------------------------
# keys
# ---------------------------------------------------------------------------


def _hash(secret: str) -> str:
	# the secret is 160 random bits — nothing a slow password hash would add
	return hashlib.sha256(secret.encode()).hexdigest()


def key_id_of(key) -> str:
	return str(key or "").partition(".")[0]


def device_for_key(key):
	"""The device a key belongs to — locked or not — or None."""
	key_id, _dot, secret = str(key or "").partition(".")
	if not (key_id and secret):
		return None
	device = frappe.db.get_value("Timeclock Device", {"key_id": key_id}, DEVICE_FIELDS, as_dict=True)
	if device and hmac.compare_digest(device.key_hash or "", _hash(secret)):
		return device
	return None


def kiosk_user() -> str | None:
	"""The account terminals work under — never one that can do more than punch."""
	user = frappe.get_cached_doc("Timeclock Settings").get("kiosk_autologin_user")
	if not user or not frappe.db.get_value("User", user, "enabled"):
		return None
	roles = frappe.get_roles(user)
	return user if KIOSK_ROLE in roles and "System Manager" not in roles else None


def issue_key(device: str) -> dict:
	doc = _managed(device)
	if not kiosk_user():
		frappe.throw(_("Set the Kiosk Auto-Login User in Timeclock Settings first."))
	key_id, secret = secrets.token_hex(8), secrets.token_hex(20)
	doc.db_set(
		{
			"key_id": key_id,
			"key_hash": _hash(secret),
			"key_issued_on": now_datetime(),
			"key_first_used": None,
		}
	)
	_note(doc, _("New key created"))
	# in the fragment: browsers never send that part, so the key stays out of server and proxy logs
	return {"url": get_url(f"/kiosk#key={key_id}.{secret}")}


def mark_key_used(device: str):
	"""From its first own sign-in on, a device is no longer served through shared access."""
	frappe.db.set_value("Timeclock Device", device, {"key_first_used": now_datetime(), "own_key_only": 1})
	_refresh_state(device)


# ---------------------------------------------------------------------------
# locking
# ---------------------------------------------------------------------------


def lock(device: str):
	doc = _managed(device)
	if doc.locked:
		return
	now = now_datetime().replace(microsecond=0)
	max_age = timedelta(hours=cint(frappe.get_cached_doc("Timeclock Settings").offline_max_age_hours) or 72)
	# punches from an earlier lock may still wait on the tablet — keep that period under review
	recent = doc.locked_from and doc.locked_until and get_datetime(doc.locked_until) > now - max_age
	doc.db_set({"locked": 1, "locked_from": doc.locked_from if recent else now, "locked_until": None})
	_note(doc, _("Locked"))
	if not doc.own_key_only and shared_access_allowed():
		frappe.msgprint(
			_(
				"This device never used a key of its own, so it still knows the shared access. To keep it out "
				"for good, change the Kiosk Auto-Login Token or switch shared access off in Timeclock Settings."
			),
			indicator="orange",
		)


def unlock(device: str):
	doc = _managed(device)
	if not doc.locked:
		return
	doc.db_set({"locked": 0, "locked_until": now_datetime()})
	_note(doc, _("Unlocked"))


def taken_while_locked(device: str, claimed) -> bool:
	period = frappe.db.get_value("Timeclock Device", device, ["locked_from", "locked_until"], as_dict=True)
	return bool(
		period
		and period.locked_from
		and period.locked_until
		and period.locked_from <= get_datetime(claimed) <= period.locked_until
	)


def _managed(device: str):
	doc = frappe.get_doc("Timeclock Device", device)
	doc.check_permission("write")
	return doc


def _note(doc, text: str):
	"""Who did it and when, in the timeline of the device."""
	_refresh_state(doc.name)
	doc.add_comment("Info", text)


def _refresh_state(device: str):
	row = frappe.db.get_value("Timeclock Device", device, DEVICE_FIELDS, as_dict=True)
	if row.locked:
		state = "Locked"
	elif not row.key_hash:
		state = "No Own Key"
	else:
		state = "Own Key" if row.key_first_used else "Key Not Used Yet"
	frappe.db.set_value("Timeclock Device", device, "access", state)


def devices_without_own_key() -> list[str]:
	"""Terminals that would stop working if shared access ended now."""
	return frappe.get_all(
		"Timeclock Device",
		filters={"access": ("in", ("No Own Key", "Key Not Used Yet"))},
		pluck="name",
		order_by="name",
	)


# ---------------------------------------------------------------------------
# requests
# ---------------------------------------------------------------------------


def shared_access_allowed() -> bool:
	return bool(cint(frappe.get_cached_doc("Timeclock Settings").get("allow_shared_access")))


def current_device(claimed: str | None = None) -> tuple[str, str]:
	"""Returns (device name, source for the guessing limits) or refuses the request.
	The name comes from the sign-in; `claimed` only counts for shared access."""
	roles = frappe.get_roles()
	if KIOSK_ROLE not in roles and "System Manager" not in roles:
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	if key_id := frappe.session.data.get(SESSION_KEY):
		device = _active_device(key_id)
		if not device:
			_refuse()
		return device, device

	if not shared_access_allowed() and "System Manager" not in roles:
		_refuse()
	claimed = (claimed or "").strip() or "kiosk"
	known = frappe.db.get_value("Timeclock Device", claimed, DEVICE_FIELDS, as_dict=True)
	if known and (known.locked or known.own_key_only):
		_refuse()
	return (known.name if known else claimed), SHARED


def _active_device(key_id: str) -> str | None:
	return frappe.db.get_value("Timeclock Device", {"key_id": key_id, "locked": 0}, "name")


def sign_in(key: str, pending: int | None = None) -> dict:
	address = getattr(frappe.local, "request_ip", None) or "local"
	if throttle.current("key_fail", address) >= throttle.KEY_LIMIT:
		frappe.throw(_("Too many attempts. Please try again later."), frappe.TooManyRequestsError)

	device = device_for_key(key)
	if not device:
		throttle.count("key_fail", address, throttle.KEY_SECONDS)
		_refuse()
	if device.locked:
		_record_refusal(device.name, pending)
		_refuse()
	user = kiosk_user()
	if not user:
		_refuse()

	if frappe.session.user == user:
		# the tablet's previous session (shared access, or an older key) ends here
		delete_session(frappe.session.sid, user=user, reason="Signed in with a device key")
	log_in(user)
	frappe.session.data[SESSION_KEY] = device.key_id
	frappe.local.session_obj.update(force=True)
	if not device.key_first_used:
		mark_key_used(device.name)
	for extra in ("home_page", "full_name", "redirect_to"):
		frappe.local.response.pop(extra, None)
	return {"csrf_token": frappe.sessions.get_csrf_token()}


def log_in(user: str):
	frappe.local.login_manager.login_as(user)
	# if the request came with the cookie of a session that is gone, frappe has already
	# queued "delete the sid cookie" — that would throw the new session away as well
	frappe.local.cookie_manager.to_delete.clear()


def _record_refusal(device: str, pending: int | None = None):
	"""Shows HR that a locked tablet came by, and how many punches still wait on it."""
	if frappe.flags.read_only:
		return
	values = {"last_refused": now_datetime()}
	if pending is not None:
		values["pending_punches"] = max(cint(pending), 0)
	frappe.db.set_value("Timeclock Device", device, values, update_modified=False)
	# the refusal that follows rolls the request back
	frappe.db.commit()  # nosemgrep


def guard_request():
	"""before_request: a session signed in with a device key reaches the kiosk and
	nothing else, and only while that key is valid."""
	key_id = frappe.session.data.get(SESSION_KEY) if frappe.session else None
	if not key_id:
		return
	if not _active_device(key_id):
		if device := frappe.db.get_value("Timeclock Device", {"key_id": key_id}, "name"):
			_record_refusal(device)
		# go on as a guest: the page still loads, says so and keeps its waiting punches
		frappe.local.login_manager.logout()
	elif frappe.form_dict.cmd or frappe.request.path not in DEVICE_PATHS:
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def end_shared_sessions(users):
	"""Sign out every terminal that came in through shared access. Terminals with
	their own key stay."""
	sessions = frappe.qb.DocType("Sessions")
	rows = (
		frappe.qb.from_(sessions)
		.select(sessions.sid, sessions.sessiondata)
		.where(sessions.user.isin(list(users)))
		.run()
	)
	for sid, data in rows:
		if not (frappe.parse_json(data or "{}") or {}).get(SESSION_KEY):
			delete_session(sid_hash=sid, reason="Shared kiosk access changed")
