# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe

from frappehero.foreign_currency_management_logic import SUPPORTED_DOCTYPES, normalize_settings
from frappehero.roles import has_accounts_staff_role

SETTINGS_DOCTYPE = "Hero Settings"


def _read_settings() -> dict[str, int]:
	if not frappe.db.exists("DocType", SETTINGS_DOCTYPE):
		return normalize_settings(None)
	return normalize_settings(frappe.get_single(SETTINGS_DOCTYPE).as_dict())


def settings_payload() -> dict:
	cfg = _read_settings()
	return {
		"preserve_foreign_currency_amounts": cfg["preserve_foreign_currency_amounts"],
		"doctypes": {
			doctype: cfg[field] if cfg["preserve_foreign_currency_amounts"] else 0
			for doctype, field in SUPPORTED_DOCTYPES.items()
		},
	}


def extend_bootinfo(bootinfo):
	if not has_accounts_staff_role(frappe.get_roles()):
		return
	bootinfo.setdefault("frappehero", {})
	bootinfo["frappehero"]["foreign_currency"] = settings_payload()


@frappe.whitelist()
def get_settings() -> dict:
	if not has_accounts_staff_role(frappe.get_roles()):
		frappe.throw(frappe._("Not permitted"), frappe.PermissionError)
	return settings_payload()