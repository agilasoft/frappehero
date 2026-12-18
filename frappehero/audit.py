# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Persist high-risk apply actions for auditors and support."""

from __future__ import annotations

import json
from typing import Any

import frappe

from frappehero.audit_logic import defaults_apply_payload, finance_apply_payload, fingerprint


def record_action(action_type: str, company: str | None, signature: Any, result: dict) -> str | None:
	if not frappe.db.exists("DocType", "Hero Action Log"):
		return None
	if action_type == "Receivable Defaults Apply":
		details = defaults_apply_payload(company, result)
	else:
		details = finance_apply_payload(action_type, company, signature, result)
	doc = frappe.get_doc(
		{
			"doctype": "Hero Action Log",
			"action_type": action_type,
			"company": company,
			"preview_signature": _signature_text(signature),
			"summary_hash": fingerprint(details),
			"details": json.dumps(details, sort_keys=True, default=str),
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _signature_text(signature: Any) -> str:
	if signature is None:
		return ""
	if isinstance(signature, (dict, list)):
		return json.dumps(signature, sort_keys=True, default=str)
	return str(signature)[:140]