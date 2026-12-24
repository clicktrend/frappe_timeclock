import hmac

import frappe

from timeclock import device_access, throttle

no_cache = 1


def get_context(context):
	token = frappe.form_dict.get("token")
	if token:
		_try_token_login(str(token))

	context.csrf_token = frappe.sessions.get_csrf_token()
	# The page itself holds no data, so a guest gets it too: a terminal keeps its key
	# in the URL fragment, which only the page can read, and signs in from there.
	# Everyone else is sent to the login by the page.
	context.boot = {
		"timeclock_session": {
			"signed_in": frappe.session.user != "Guest",
			"key_id": frappe.session.data.get(device_access.SESSION_KEY),
		}
	}
	return context


def _try_token_login(token: str):
	"""Kiosk auto-login by /kiosk?token=<secret>, so wall-mounted terminals survive
	reboots and session expiry without anyone typing credentials. Takes the shared
	token from Timeclock Settings while shared access is on, or a device key (for
	kiosk browsers that drop the #key=... part). Only ever logs into a locked-down
	kiosk account — users with System Manager or without the Timeclock Kiosk role
	are refused."""
	if device_access.device_for_key(token):
		if frappe.session.data.get(device_access.SESSION_KEY) != device_access.key_id_of(token):
			try:
				device_access.sign_in(token)
			except (device_access.DeviceRefused, frappe.TooManyRequestsError):
				frappe.clear_messages()
		return

	if frappe.session.user != "Guest":
		return
	address = getattr(frappe.local, "request_ip", None) or "local"
	if throttle.current("key_fail", address) >= throttle.KEY_LIMIT:
		return
	stored = str(frappe.get_cached_doc("Timeclock Settings").get("kiosk_autologin_token") or "")
	if len(stored) < 20 or not hmac.compare_digest(token.encode(), stored.encode()):
		throttle.count("key_fail", address, throttle.KEY_SECONDS)
		return
	user = device_access.kiosk_user()
	if user and device_access.shared_access_allowed():
		frappe.local.login_manager.login_as(user)
