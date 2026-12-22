# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""Foreign-currency preserve rules and amount helpers (offline-testable)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

SUPPORTED_DOCTYPES: dict[str, str] = {
	"Quotation": "preserve_currency_quotation",
	"Sales Order": "preserve_currency_sales_order",
	"Delivery Note": "preserve_currency_delivery_note",
	"Sales Invoice": "preserve_currency_sales_invoice",
	"Supplier Quotation": "preserve_currency_supplier_quotation",
	"Purchase Order": "preserve_currency_purchase_order",
	"Purchase Receipt": "preserve_currency_purchase_receipt",
	"Purchase Invoice": "preserve_currency_purchase_invoice",
}

DEFAULT_SETTINGS: dict[str, int] = {
	"preserve_foreign_currency_amounts": 0,
	**{field: 1 for field in SUPPORTED_DOCTYPES.values()},
}

ITEM_TRANSACTION_FIELDS = (
	"rate",
	"amount",
	"net_rate",
	"net_amount",
	"price_list_rate",
	"base_rate",
	"base_amount",
	"base_net_rate",
	"base_net_amount",
)

TAX_TRANSACTION_FIELDS = ("tax_amount",)
TAX_BASE_FIELDS = ("base_tax_amount",)


def normalize_settings(settings: Mapping[str, Any] | None) -> dict[str, int]:
	payload = dict(DEFAULT_SETTINGS)
	if settings:
		for key in payload:
			if key in settings:
				payload[key] = 1 if settings.get(key) else 0
	return payload


def is_enabled_for_doctype(settings: Mapping[str, Any] | None, doctype: str) -> bool:
	cfg = normalize_settings(settings)
	if not cfg["preserve_foreign_currency_amounts"]:
		return False
	field = SUPPORTED_DOCTYPES.get(doctype)
	if not field:
		return False
	return bool(cfg.get(field, 1))


def _decimal(value: Any) -> Decimal:
	if value in (None, ""):
		return Decimal(0)
	return Decimal(str(value))


def money(value: Any, precision: int = 2) -> float:
	quant = Decimal(10) ** -precision
	return float(_decimal(value).quantize(quant, rounding=ROUND_HALF_UP))


def has_established_items(items: Iterable[Mapping[str, Any]] | None) -> bool:
	for row in items or []:
		if not row.get("item_code"):
			continue
		qty = _decimal(row.get("qty"))
		if qty <= 0:
			continue
		if _decimal(row.get("rate")) or _decimal(row.get("price_list_rate")):
			return True
	return False


def should_preserve_foreign_currency(
	*,
	enabled: bool,
	docstatus: int,
	transaction_currency: str,
	company_currency: str,
	tracked_currency: str,
	conversion_rate: Any,
	tracked_conversion_rate: Any,
	items: Iterable[Mapping[str, Any]] | None,
	in_apply_price_list: bool = False,
	repricing_event: bool = False,
) -> bool:
	if not enabled:
		return False
	if docstatus != 0:
		return False
	if repricing_event:
		return False
	if in_apply_price_list:
		return False
	if not transaction_currency or not company_currency:
		return False
	if transaction_currency == company_currency:
		return False
	if transaction_currency != tracked_currency:
		return False
	if _decimal(conversion_rate) <= 0:
		return False
	if not has_established_items(items):
		return False
	if _decimal(conversion_rate) == _decimal(tracked_conversion_rate):
		# A refresh with the same rate still skips repricing when amounts are already set.
		return True
	return True


def should_sync_plc_with_conversion_rate(
	price_list_currency: str | None,
	transaction_currency: str | None,
) -> bool:
	return bool(
		price_list_currency and transaction_currency and price_list_currency == transaction_currency
	)


def preserve_item_base_amounts(
	items: list[dict[str, Any]],
	conversion_rate: Any,
	precision: int = 2,
) -> None:
	rate = _decimal(conversion_rate)
	for row in items:
		for txn_field, base_field in (
			("rate", "base_rate"),
			("amount", "base_amount"),
			("net_rate", "base_net_rate"),
			("net_amount", "base_net_amount"),
		):
			if txn_field in row:
				row[base_field] = money(_decimal(row.get(txn_field)) * rate, precision)


def preserve_tax_base_amounts(
	taxes: list[dict[str, Any]],
	conversion_rate: Any,
	precision: int = 2,
) -> None:
	rate = _decimal(conversion_rate)
	for row in taxes:
		if "tax_amount" in row:
			row["base_tax_amount"] = money(_decimal(row.get("tax_amount")) * rate, precision)


def recalculate_header_base_totals(
	doc: dict[str, Any],
	conversion_rate: Any,
	precision: int = 2,
) -> dict[str, float]:
	rate = _decimal(conversion_rate)
	grand_total = _decimal(doc.get("grand_total"))
	net_total = _decimal(doc.get("net_total"))
	total_taxes = _decimal(doc.get("total_taxes_and_charges"))
	base_grand = money(grand_total * rate, precision)
	base_net = money(net_total * rate, precision)
	base_tax = money(total_taxes * rate, precision)
	doc["base_grand_total"] = base_grand
	doc["base_net_total"] = base_net
	doc["base_total_taxes_and_charges"] = base_tax
	doc["conversion_rate"] = float(rate)
	return {
		"grand_total": money(grand_total, precision),
		"base_grand_total": base_grand,
		"base_net_total": base_net,
		"base_total_taxes_and_charges": base_tax,
	}


def apply_preserve_recalculation(
	doc: dict[str, Any],
	conversion_rate: Any,
	precision: int = 2,
) -> dict[str, float]:
	items = doc.setdefault("items", [])
	taxes = doc.setdefault("taxes", [])
	preserve_item_base_amounts(items, conversion_rate, precision=precision)
	preserve_tax_base_amounts(taxes, conversion_rate, precision=precision)
	return recalculate_header_base_totals(doc, conversion_rate, precision=precision)


def regression_asl_mnl_totals(
	foreign_grand_total: float = 1462.71,
	rates: Iterable[float] = (60.0, 64.20, 65.0, 66.0),
	precision: int = 2,
) -> list[tuple[float, float]]:
	"""ASL-MNL-INV-0000000497 company-currency totals at published rates."""
	out = []
	for rate in rates:
		doc = {
			"grand_total": foreign_grand_total,
			"net_total": foreign_grand_total,
			"total_taxes_and_charges": 0,
			"items": [],
			"taxes": [],
		}
		totals = apply_preserve_recalculation(doc, rate, precision=precision)
		out.append((rate, totals["base_grand_total"]))
	return out