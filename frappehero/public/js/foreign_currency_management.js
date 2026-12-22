// Copyright (c) 2026, Agilasoft and contributors
// For license information, please see license.txt

frappe.provide("frappehero.foreign_currency");

const SUPPORTED_DOCTYPES = [
	"Quotation",
	"Sales Order",
	"Delivery Note",
	"Sales Invoice",
	"Supplier Quotation",
	"Purchase Order",
	"Purchase Receipt",
	"Purchase Invoice",
];

const WRAPPED = new WeakSet();

frappehero.foreign_currency._preserving = false;

frappehero.foreign_currency.settings_for = function (doctype) {
	const boot = frappe.boot?.frappehero?.foreign_currency;
	if (!boot || !boot.preserve_foreign_currency_amounts) {
		return false;
	}
	return !!boot.doctypes?.[doctype];
};

frappehero.foreign_currency.has_established_items = function (frm) {
	return (frm.doc.items || []).some(
		(row) =>
			row.item_code &&
			flt(row.qty) > 0 &&
			(flt(row.rate) || flt(row.price_list_rate))
	);
};

frappehero.foreign_currency.should_preserve = function (frm, cscript, repricing_event) {
	if (!frappehero.foreign_currency.settings_for(frm.doctype)) {
		return false;
	}
	if (frm.doc.docstatus !== 0) {
		return false;
	}
	if (repricing_event) {
		return false;
	}
	if (cscript.in_apply_price_list) {
		return false;
	}
	const company_currency = cscript.get_company_currency();
	if (frm.doc.currency === company_currency) {
		return false;
	}
	if (frm.doc.currency !== cscript._doc_currency) {
		return false;
	}
	if (flt(frm.doc.conversion_rate) <= 0) {
		return false;
	}
	if (!frappehero.foreign_currency.has_established_items(frm)) {
		return false;
	}
	return true;
};

frappehero.foreign_currency.sync_plc_conversion_rate = function (frm) {
	if (frm.doc.currency !== frm.doc.price_list_currency) {
		return Promise.resolve();
	}
	if (flt(frm.doc.plc_conversion_rate) === flt(frm.doc.conversion_rate)) {
		return Promise.resolve();
	}
	frappehero.foreign_currency._preserving = true;
	return frm.set_value("plc_conversion_rate", frm.doc.conversion_rate).finally(() => {
		frappehero.foreign_currency._preserving = false;
	});
};

frappehero.foreign_currency.preserve_and_recalculate = function (frm, cscript) {
	const finish = () => {
		if (frm.doc.currency === cscript._doc_currency) {
			cscript._doc_conversion_rate = flt(frm.doc.conversion_rate);
		}
		cscript.calculate_taxes_and_totals();
		frm.set_df_property(
			"conversion_rate",
			"read_only",
			erpnext.stale_rate_allowed() ? 0 : 1
		);
	};

	if (flt(frm.doc.conversion_rate) <= 0) {
		return;
	}
	frappehero.foreign_currency._preserving = true;
	return frappehero.foreign_currency
		.sync_plc_conversion_rate(frm)
		.then(finish)
		.finally(() => {
			frappehero.foreign_currency._preserving = false;
		});
};

frappehero.foreign_currency.wrap_controller = function (frm) {
	const cscript = frm.cscript;
	if (!cscript || WRAPPED.has(cscript) || typeof cscript.conversion_rate !== "function") {
		return false;
	}
	if (!SUPPORTED_DOCTYPES.includes(frm.doctype)) {
		return false;
	}

	const original_conversion_rate = cscript.conversion_rate.bind(cscript);
	const original_plc_conversion_rate =
		typeof cscript.plc_conversion_rate === "function"
			? cscript.plc_conversion_rate.bind(cscript)
			: null;

	cscript.conversion_rate = function () {
		if (frappehero.foreign_currency._preserving) {
			return;
		}
		if (frappehero.foreign_currency.should_preserve(frm, cscript, false)) {
			return frappehero.foreign_currency.preserve_and_recalculate(frm, cscript);
		}
		return original_conversion_rate();
	};

	if (original_plc_conversion_rate) {
		cscript.plc_conversion_rate = function () {
			if (frappehero.foreign_currency._preserving) {
				return;
			}
			const repricing =
				frm.doc.price_list_currency !== frm.doc.currency &&
				flt(frm.doc.plc_conversion_rate) !== flt(frm.doc.conversion_rate);
			if (frappehero.foreign_currency.should_preserve(frm, cscript, repricing)) {
				return frappehero.foreign_currency.preserve_and_recalculate(frm, cscript);
			}
			return original_plc_conversion_rate();
		};
	}

	WRAPPED.add(cscript);
	return true;
};

frappehero.foreign_currency.attach = function (frm) {
	if (!SUPPORTED_DOCTYPES.includes(frm.doctype)) {
		return;
	}
	frappehero.foreign_currency.wrap_controller(frm);
};

SUPPORTED_DOCTYPES.forEach((doctype) => {
	frappe.ui.form.on(doctype, {
		onload(frm) {
			frappehero.foreign_currency.attach(frm);
		},
		refresh(frm) {
			frappehero.foreign_currency.attach(frm);
		},
	});
});