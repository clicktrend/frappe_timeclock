frappe.listview_settings["Timeclock Device"] = {
	add_fields: ["status", "outdated", "pending_punches", "locked"],
	get_indicator(doc) {
		if (doc.locked) return [__("Locked"), "darkgrey", "locked,=,1"];
		if (doc.status === "Offline") return [__("Offline"), "red", "status,=,Offline"];
		if (doc.pending_punches > 0) return [__("Syncing"), "orange", "status,=,Online"];
		if (doc.outdated) return [__("Outdated"), "yellow", "outdated,=,1"];
		return [__("Online"), "green", "status,=,Online"];
	},
};
