frappe.ui.form.on("Timeclock Device", {
	refresh(frm) {
		if (frm.is_new() || !frm.perm[0]?.write) return;

		frm.add_custom_button(frm.doc.key_issued_on ? __("New Key") : __("Create Key"), () => {
			const create = () =>
				frappe
					.call("timeclock.api.issue_device_key", { device: frm.doc.name })
					.then((r) => r.message && timeclock_show_key(frm, r.message.url));

			if (frm.doc.key_issued_on) {
				frappe.confirm(
					__(
						"Create a new key? The current one stops working immediately. Punches waiting on the tablet are kept and sent once it has the new start URL."
					),
					create
				);
			} else {
				create();
			}
		});

		if (frm.doc.locked) {
			frm.add_custom_button(__("Unlock"), () =>
				frappe.confirm(
					__(
						"Unlock this device? Its key works again. If somebody else may know the key, create a new one first."
					),
					() =>
						frappe
							.call("timeclock.api.unlock_device", { device: frm.doc.name })
							.then(() => frm.reload_doc())
				)
			);
		} else {
			frm.add_custom_button(__("Lock"), () =>
				frappe.confirm(
					__(
						"Lock this device? It can no longer do anything from its next request on. Punches waiting on it stay there until you unlock it."
					),
					() =>
						frappe
							.call("timeclock.api.lock_device", { device: frm.doc.name })
							.then(() => frm.reload_doc())
				)
			);
		}
	},
});

function timeclock_show_key(frm, url) {
	const dialog = new frappe.ui.Dialog({
		title: __("Start URL for {0}", [frm.doc.label || frm.doc.name]),
		fields: [
			{
				fieldname: "url",
				fieldtype: "Small Text",
				label: __("Start URL"),
				default: url,
				read_only: 1,
			},
			{
				fieldname: "hint",
				fieldtype: "HTML",
				options: `<p class="text-muted">${__(
					"This is shown only once. Enter it as the start URL on the tablet, not in this browser: whoever opens it is signed in as this device."
				)}</p>`,
			},
		],
		primary_action_label: __("Copy"),
		primary_action: () => frappe.utils.copy_to_clipboard(url),
	});
	dialog.onhide = () => frm.reload_doc();
	dialog.show();
}
