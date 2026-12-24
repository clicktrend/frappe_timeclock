# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

from frappe.model.document import Document

from timeclock.offline import clean_device_id

# only timeclock.device_access changes these — a saved form or an API update never does
ACCESS_FIELDS = (
	"access",
	"key_id",
	"key_hash",
	"key_issued_on",
	"key_first_used",
	"own_key_only",
	"locked",
	"locked_from",
	"locked_until",
	"last_refused",
)


class TimeclockDevice(Document):
	def validate(self):
		self.device_id = clean_device_id(self.device_id)
		before = self.get_doc_before_save()
		for field in ACCESS_FIELDS:
			self.set(field, before.get(field) if before else self.meta.get_field(field).default)
