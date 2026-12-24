# Copyright (c) 2026, Adomio · Yücel & Tirgil GbR and contributors
# For license information, please see license.txt

import frappe


def execute():
	"""Existing installations keep working exactly as before: terminals without a key
	of their own stay connected, and the grid keeps showing who is in. New
	installations start with both off.

	Runs before the model sync and only where nothing is stored yet, so there is no
	moment in which a running terminal is refused. Written directly to Singles: the
	fields do not exist yet."""
	singles = frappe.qb.DocType("Singles")
	for field in ("allow_shared_access", "show_presence"):
		stored = frappe.db.get_value(
			"Singles", {"doctype": "Timeclock Settings", "field": field}, "value", order_by=None
		)
		if stored is None:
			(
				frappe.qb.into(singles)
				.columns(singles.doctype, singles.field, singles.value)
				.insert("Timeclock Settings", field, "1")
			).run()
	frappe.clear_document_cache("Timeclock Settings", "Timeclock Settings")
