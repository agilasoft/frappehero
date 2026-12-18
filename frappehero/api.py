# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

import frappe

from frappehero.catalog import ideas_for
from frappehero.roles import may_open_app


@frappe.whitelist()
def has_app_permission() -> bool:
	return may_open_app(frappe.get_roles())


@frappe.whitelist()
def get_module_ideas(area: str | None = None, text: str | None = None) -> list:
	frappe.only_for(["System Manager", "Accounts Manager"])
	return ideas_for(area, text)
