# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Pure helpers for Hero Action Log payloads (tested without a site)."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def chain_totals(chains: list[dict] | None) -> dict[str, int]:
	chains = chains or []
	applied = sum(1 for row in chains if row.get("status") == "applied")
	rolled = sum(1 for row in chains if row.get("status") == "rolled_back")
	return {"applied": applied, "rolled_back": rolled, "total": len(chains)}


def finance_apply_payload(
	action_type: str,
	company: str | None,
	signature: Any,
	result: dict,
) -> dict:
	"""Compact JSON-safe summary for an apply result."""
	chains = result.get("chains")
	payload = {
		"action_type": action_type,
		"company": company or "",
		"signature": signature if isinstance(signature, (dict, list)) else str(signature or ""),
		"counts": {
			key: result.get(key)
			for key in (
				"applied_invoices",
				"applied_payments",
				"created",
				"updated",
			)
			if key in result
		},
		"chains": chain_totals(chains if isinstance(chains, list) else None),
	}
	if action_type == "BSP Rates Apply":
		payload["counts"].update(
			{
				key: result.get(key)
				for key in ("from_date", "to_date", "listed", "fetched")
				if key in result
			}
		)
		payload["rate_counts"] = result.get("counts")
	return payload


def defaults_apply_payload(company: str | None, result: dict) -> dict:
	parties = result.get("parties") or []
	return {
		"action_type": "Receivable Defaults Apply",
		"company": company or "",
		"company_default": result.get("company_default"),
		"parties_updated": len(parties) if isinstance(parties, list) else 0,
	}


def fingerprint(payload: dict) -> str:
	raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
	return hashlib.sha256(raw.encode()).hexdigest()[:32]