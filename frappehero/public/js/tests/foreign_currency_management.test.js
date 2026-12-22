const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(
	path.join(__dirname, "..", "foreign_currency_management.js"),
	"utf8"
);

function flt(value) {
	const number = Number(value);
	return Number.isFinite(number) ? number : 0;
}

function loadForeignCurrency(options = {}) {
	const handlers = {};
	const boot = options.boot || {
		frappehero: {
			foreign_currency: {
				preserve_foreign_currency_amounts: 1,
				doctypes: { "Sales Invoice": 1 },
			},
		},
	};
	let preserving = false;
	const context = {
		flt,
		WeakSet,
		frappe: {
			provide(ns) {
				const parts = ns.split(".");
				let root = context;
				parts.forEach((part) => {
					root[part] = root[part] || {};
					root = root[part];
				});
			},
			boot,
			ui: {
				form: {
					on(doctype, events) {
						handlers[doctype] = events;
					},
				},
			},
		},
		erpnext: {
			stale_rate_allowed() {
				return true;
			},
		},
		frappehero: {},
	};
	vm.runInNewContext(`${source}\nthis.frappehero = frappehero;`, context);
	return { api: context.frappehero.foreign_currency, handlers };
}

test("settings gate respects master switch", () => {
	const on = loadForeignCurrency();
	assert.equal(on.api.settings_for("Sales Invoice"), true);
	const off = loadForeignCurrency({
		boot: { frappehero: { foreign_currency: { preserve_foreign_currency_amounts: 0, doctypes: {} } } },
	});
	assert.equal(off.api.settings_for("Sales Invoice"), false);
});

test("should_preserve blocks company-currency documents", () => {
	const { api } = loadForeignCurrency();
	const frm = { doc: { docstatus: 0, currency: "PHP", conversion_rate: 1, items: [] } };
	const cscript = {
		_doc_currency: "PHP",
		in_apply_price_list: false,
		get_company_currency() {
			return "PHP";
		},
	};
	assert.equal(api.should_preserve(frm, cscript, false), false);
});