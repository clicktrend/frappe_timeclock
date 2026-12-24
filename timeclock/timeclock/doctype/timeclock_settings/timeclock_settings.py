# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from timeclock import device_access


class TimeclockSettings(Document):
	def validate(self):
		if self.kiosk_autologin_token and len(self.kiosk_autologin_token) < 20:
			frappe.throw(_("Kiosk Auto-Login Token must be at least 20 characters long"))
		if self.kiosk_autologin_user:
			roles = frappe.get_roles(self.kiosk_autologin_user)
			if "System Manager" in roles:
				frappe.throw(_("The kiosk auto-login user must not be a System Manager"))
			if "Timeclock Kiosk" not in roles:
				frappe.throw(_("The kiosk auto-login user needs the Timeclock Kiosk role"))

	def on_update(self):
		before = self.get_doc_before_save()
		if not before:
			return
		switched_off = before.allow_shared_access and not self.allow_shared_access
		if switched_off and (missing := device_access.devices_without_own_key()):
			frappe.msgprint(
				_("These devices do not use a key of their own yet and can no longer connect: {0}").format(
					", ".join(frappe.utils.escape_html(name) for name in missing)
				),
				indicator="orange",
			)
		if (
			switched_off
			or before.kiosk_autologin_token != self.kiosk_autologin_token
			or before.kiosk_autologin_user != self.kiosk_autologin_user
		):
			users = {before.kiosk_autologin_user, self.kiosk_autologin_user} - {None, ""}
			if users:
				# ending a session commits, so not in the middle of this save
				frappe.db.after_commit.add(lambda: device_access.end_shared_sessions(users))
