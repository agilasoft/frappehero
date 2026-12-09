# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

"""One bank amount allocated across accounts and invoice currencies.

Pure functions. The desk document calls these, and the tests run without a site.
Journal Entry posts an invoice row at the invoice conversion rate, so the party
line uses the booked rate and the rate difference is its own line.

Calculation order, which does not feed a later step back into an earlier one:

1. Invoice allocations: historical account value, settlement value, bank amount.
2. Manual deductions, ignoring rows marked ``is_exchange_gain_loss``.
3. Taxes, on the company-currency settlement of those allocations.
4. The gross bank amount. A blank amount becomes the allocated bank total adjusted
for included taxes and deductions. Exclusive taxes do not change it.
5. A genuine advance, only when that gross bank amount exceeds the adjusted total.
6. Exchange gain or loss: bank value, minus historical value, minus the advance,
minus the included-tax and deduction adjustment. Conversion residue stays here.
7. Ledger rows: party, advance, exchange, taxes, deductions, then the gross bank.

Exclusive taxes also post an offset on the bank, so the entered bank amount stays
the gross amount and a second save does not withhold the tax again. Included taxes
do not offset the bank. Add and Deduct follow Payment Entry: on a receipt, Deduct
debits the tax account and credits the bank.
"""

from decimal import ROUND_HALF_UP, Decimal

from frappehero.flags import clean_text

CUSTOMER = "Customer"
SUPPLIER = "Supplier"
SALES_INVOICE = "Sales Invoice"
PURCHASE_INVOICE = "Purchase Invoice"
_PARTY_REFERENCE = {
	CUSTOMER: SALES_INVOICE,
	SUPPLIER: PURCHASE_INVOICE,
}


class MultiCurrencyPaymentError(ValueError):
	"""A multi-currency payment cannot be posted as entered."""


def payment_type_for(party_type) -> str:
	"""Customer receipts credit the receivable. Supplier payments debit the payable."""
	party_type = clean_text(party_type)
	if party_type == CUSTOMER:
		return "Receive"
	if party_type == SUPPLIER:
		return "Pay"
	raise MultiCurrencyPaymentError("Party type must be Customer or Supplier.")


def prepare_payment(payment, allocations, precision=2) -> dict:
	"""Build the bank, party, advance, and gain/loss rows for one payment.

	``paid_amount`` may be omitted. The bank amount is then the allocated total.
	A larger paid amount is an advance. A smaller one is rejected. Rates are
	company currency for one unit of the other currency.
	"""
	precision = int(precision)
	party_type = clean_text((payment or {}).get("party_type"))
	payment_type = payment_type_for(party_type)
	party = _required(payment, "party", "Party is required.")
	bank_account = _required(payment, "bank_account", "Bank account is required.")
	company_currency = _required(payment, "company_currency", "Company currency is required.")
	payment_currency = _required(payment, "payment_currency", "Payment currency is required.")
	if payment_currency == company_currency:
		payment_rate = Decimal(1)
	else:
		payment_rate = _rate(payment.get("payment_exchange_rate"), "the bank currency")
	gain_loss_account = clean_text((payment or {}).get("gain_loss_account"))
	cost_center = clean_text((payment or {}).get("cost_center"))

	active = []
	seen = set()
	for source in allocations or []:
		row = _allocation_row(
			source,
			party_type,
			payment_currency,
			company_currency,
			payment_rate,
			precision,
		)
		if row is None:
			continue
		key = (row["reference_doctype"], row["reference_name"])
		if key in seen:
			raise MultiCurrencyPaymentError(
				f"{row['reference_doctype']} {row['reference_name']} is already on this payment."
			)
		seen.add(key)
		active.append(row)
	if not active:
		raise MultiCurrencyPaymentError("Allocate at least one invoice.")

	allocated_amount = _quantize(sum((row["payment_amount_dec"] for row in active), Decimal(0)), precision)
	settlement_base = _quantize(sum((row["payment_base_dec"] for row in active), Decimal(0)), precision)
	party_base = sum((row["booked_base_dec"] for row in active), Decimal(0))
	deduction_rows = _deduction_rows(
		(payment or {}).get("deductions"), company_currency, cost_center, precision
	)
	deduction_sum = _quantize(sum((row["amount_dec"] for row in deduction_rows), Decimal(0)), precision)
	tax_rows = calculate_taxes(
		(payment or {}).get("taxes"), settlement_base, company_currency, cost_center, precision
	)
	included_signed = _quantize(
		sum((row["signed_dec"] for row in tax_rows if row["included"]), Decimal(0)), precision
	)
	exclusive_signed = _quantize(
		sum((row["signed_dec"] for row in tax_rows if not row["included"]), Decimal(0)), precision
	)
	if payment_type == "Receive":
		adjustment_base = _quantize(included_signed - deduction_sum, precision)
	else:
		adjustment_base = _quantize(included_signed + deduction_sum, precision)
	required_bank = _quantize(allocated_amount + (adjustment_base / payment_rate), precision)
	if required_bank < 0:
		raise MultiCurrencyPaymentError("Taxes and deductions are larger than the invoice settlement.")
	paid_amount = _paid_amount(payment, required_bank, payment_currency, precision)
	unallocated = _quantize(paid_amount - required_bank, precision)
	if unallocated < 0:
		if required_bank == allocated_amount:
			message = (
				f"Paid amount {_show(paid_amount)} {payment_currency} is less than the allocated total "
				f"{_show(allocated_amount)} {payment_currency}."
			)
			if exclusive_signed:
				message += (
					" Exclusive taxes are applied to this amount, so enter the amount before the tax."
				)
			raise MultiCurrencyPaymentError(message)
		raise MultiCurrencyPaymentError(
			f"Paid amount {_show(paid_amount)} {payment_currency} is less than "
			f"{_show(required_bank)} {payment_currency} required after taxes and deductions."
		)

	advance = _advance(payment, unallocated, payment_currency, payment_rate, company_currency, precision)
	advance_base = advance["base_dec"] if advance else Decimal(0)
	bank_base = _quantize(paid_amount * payment_rate, precision)
	# Included taxes and deductions are their own lines. Subtracting them here
	# keeps them out of the exchange account. What remains is the rate difference
	# plus the rounding from converting the bank amount.
	gap = _quantize(bank_base - party_base - advance_base - adjustment_base, precision)

	party_side = "debit" if payment_type == "Pay" else "credit"
	bank_side = "credit" if payment_type == "Pay" else "debit"
	accounts = [_party_line(row, party_type, party, party_side) for row in active]
	if advance:
		accounts.append(_advance_line(advance, party_type, party, party_side))
	gain_loss = _gain_loss_line(
		gap, payment_type, gain_loss_account, cost_center, company_currency, precision
	)
	if gain_loss:
		accounts.append(gain_loss)
	_append_tax_lines(
		accounts,
		tax_rows,
		payment_type,
		bank_account,
		payment_currency,
		payment_rate,
		company_currency,
		precision,
	)
	_append_deduction_lines(accounts, deduction_rows, company_currency)
	bank_line = _money_line(
		bank_account,
		paid_amount,
		payment_rate,
		bank_base,
		bank_side,
	)
	bank_line["account_currency"] = payment_currency
	bank_line["row_type"] = "bank"
	accounts.append(bank_line)
	_require_balance(accounts, precision)

	if payment_type == "Pay":
		exchange_gain_loss = _quantize(-gap, precision)
	else:
		exchange_gain_loss = gap
	exchange_deduction_amount = _quantize(-exchange_gain_loss, precision)
	base_taxes = _quantize(sum((row["signed_dec"] for row in tax_rows), Decimal(0)), precision)
	currencies = {payment_currency, company_currency}
	currencies.update(row["account_currency"] for row in active)
	if advance:
		currencies.add(advance["account_currency"])

	return {
		"payment_type": payment_type,
		"multi_currency": 0 if currencies == {company_currency} else 1,
		"paid_amount": _show(paid_amount),
		"allocated_amount": _show(allocated_amount),
		"unallocated_amount": _show(unallocated),
		"base_paid_amount": _show(bank_base),
		"exchange_gain_loss": _show(exchange_gain_loss),
		"exchange_deduction_amount": _show(exchange_deduction_amount) if exchange_deduction_amount else 0,
		"gain_loss_account": gain_loss_account,
		"cost_center": cost_center,
		"difference_amount": 0,
		"base_total_taxes_and_charges": _show(base_taxes),
		"exclusive_tax_base": _show(exclusive_signed),
		"taxes": [_public_tax(row) for row in tax_rows],
		"deductions": [_public_deduction(row) for row in deduction_rows],
		"allocations": [_public_row(row) for row in active],
		"advance": _public_advance(advance),
		"accounts": accounts,
	}


def _allocation_row(source, party_type, payment_currency, company_currency, payment_rate, precision):
	source = source or {}
	reference_name = clean_text(source.get("reference_name"))
	reference_doctype = clean_text(source.get("reference_doctype"))
	if (
		_invoice_allocation(source, precision) == 0
		and _entered_account_amount(source, precision) == 0
		and not reference_name
		and not reference_doctype
	):
		return None
	expected = _PARTY_REFERENCE[party_type]
	label = f"{reference_doctype or 'Invoice'} {reference_name}".strip()
	if not reference_doctype or not reference_name:
		raise MultiCurrencyPaymentError(f"Each allocated row needs an invoice. {label} does not have one.")
	if reference_doctype != expected:
		kind = "customer receipt" if party_type == CUSTOMER else "supplier payment"
		raise MultiCurrencyPaymentError(
			f"A {kind} allocates {expected}s. {reference_name} is a {reference_doctype}."
		)
	account = clean_text(source.get("account"))
	if not account:
		raise MultiCurrencyPaymentError(
			f"Each allocated row needs an account. {reference_name} does not have one."
		)
	account_currency = clean_text(source.get("account_currency"))
	invoice_currency = clean_text(source.get("invoice_currency"))
	if not account_currency or not invoice_currency:
		raise MultiCurrencyPaymentError(
			f"{reference_doctype} {reference_name} needs an account currency and an invoice currency."
		)
	if invoice_currency == company_currency:
		invoice_booked_rate = Decimal(1)
		invoice_payment_rate = Decimal(1)
	else:
		invoice_booked_rate = _rate(source.get("booked_rate"), f"the booked rate on {reference_name}")
		invoice_payment_rate = _rate(source.get("payment_rate"), f"the payment rate on {reference_name}")
	typed_payment = None
	if _uses_payment_basis(source):
		typed_payment = _amount(source.get("payment_amount"), precision)
		if typed_payment < 0:
			raise MultiCurrencyPaymentError(
				f"Allocated amount for {reference_doctype} {reference_name} cannot be negative."
			)
		if invoice_currency == payment_currency:
			derived_invoice = typed_payment
		else:
			derived_invoice = _quantize(typed_payment * payment_rate / invoice_payment_rate, precision)
		source = dict(source)
		source["allocation_basis"] = "Invoice"
		source["allocated_invoice_amount"] = derived_invoice
	invoice_amount, account_amount, account_rate, party_amount = _resolve_amounts(
		source,
		invoice_currency,
		account_currency,
		company_currency,
		invoice_booked_rate,
		reference_name,
		precision,
	)
	outstanding = _amount(source.get("outstanding_amount"), precision)
	if invoice_amount == 0:
		raise MultiCurrencyPaymentError(
			f"Enter the allocated amount for {reference_doctype} {reference_name}."
		)
	if invoice_amount < 0 or account_amount < 0:
		raise MultiCurrencyPaymentError(
			f"Allocated amount for {reference_doctype} {reference_name} cannot be negative."
		)
	if invoice_amount > outstanding:
		raise MultiCurrencyPaymentError(
			f"Allocated amount for {reference_doctype} {reference_name} cannot be greater than "
			f"outstanding {_show(outstanding)}."
		)
	booked_base = _quantize(account_amount * account_rate, precision)
	if typed_payment is not None:
		bank_amount = typed_payment
		payment_base = _quantize(typed_payment * payment_rate, precision)
	else:
		payment_base = _quantize(invoice_amount * invoice_payment_rate, precision)
		if invoice_currency == payment_currency:
			bank_amount = invoice_amount
		else:
			bank_amount = _quantize(payment_base / payment_rate, precision)
	return {
		"account": account,
		"account_currency": account_currency,
		"reference_doctype": reference_doctype,
		"reference_name": reference_name,
		"invoice_currency": invoice_currency,
		"outstanding_amount": outstanding,
		"allocated_invoice_amount": invoice_amount,
		"allocated_amount": account_amount,
		"party_amount": party_amount,
		"booked_rate": account_rate,
		"invoice_booked_rate": invoice_booked_rate,
		"payment_rate": invoice_payment_rate,
		"booked_base_dec": booked_base,
		"payment_base_dec": payment_base,
		"payment_amount_dec": bank_amount,
	}


def _invoice_allocation(source, precision):
	"""Amount being paid, in the invoice currency.

	``allocated_invoice_amount`` is that figure. A blank value falls back to
	``allocated_amount``, which is the same number when the account uses the
	invoice currency.
	"""
	raw = source.get("allocated_invoice_amount", None)
	if raw is None or raw is False or (isinstance(raw, str) and not raw.strip()):
		raw = source.get("allocated_amount")
	return _amount(raw, precision)


def _entered_account_amount(source, precision):
	"""Allocated Amount typed in the account currency."""
	return _amount(source.get("allocated_amount"), precision)


def _uses_account_basis(source) -> bool:
	return clean_text(source.get("allocation_basis")).lower() == "account"


def _uses_payment_basis(source) -> bool:
	"""The user typed the bank amount. The invoice amount is converted from it."""
	return clean_text(source.get("allocation_basis")).lower() == "payment"


def _resolve_amounts(
	source,
	invoice_currency,
	account_currency,
	company_currency,
	invoice_booked_rate,
	reference_name,
	precision,
):
	"""Convert whichever amount the user typed into the other currency.

	``allocated_amount`` is the party-account amount shown on Allocated when
	``party_currency`` differs from the row account. Otherwise it is the
	account-currency amount.
	"""
	account_rate = _account_rate(
		invoice_currency,
		account_currency,
		company_currency,
		invoice_booked_rate,
		source.get("account_exchange_rate"),
		reference_name,
		"the account",
	)
	party_currency = clean_text(source.get("party_currency")) or account_currency
	separate_party = party_currency != account_currency
	if _uses_account_basis(source) and separate_party:
		party_amount = _entered_account_amount(source, precision)
		party_rate = _account_rate(
			invoice_currency,
			party_currency,
			company_currency,
			invoice_booked_rate,
			source.get("party_exchange_rate"),
			reference_name,
			"the party account",
		)
		invoice_amount = _invoice_from_account(
			party_amount,
			invoice_currency,
			party_currency,
			invoice_booked_rate,
			party_rate,
			precision,
		)
		account_amount = _account_from_invoice(
			invoice_amount,
			invoice_currency,
			account_currency,
			invoice_booked_rate,
			account_rate,
			reference_name,
			precision,
		)
		return invoice_amount, account_amount, account_rate, party_amount
	if _uses_account_basis(source):
		account_amount = _entered_account_amount(source, precision)
		invoice_amount = _invoice_from_account(
			account_amount,
			invoice_currency,
			account_currency,
			invoice_booked_rate,
			account_rate,
			precision,
		)
		return invoice_amount, account_amount, account_rate, account_amount
	invoice_amount = _invoice_allocation(source, precision)
	account_amount = _account_from_invoice(
		invoice_amount,
		invoice_currency,
		account_currency,
		invoice_booked_rate,
		account_rate,
		reference_name,
		precision,
	)
	if not separate_party:
		return invoice_amount, account_amount, account_rate, account_amount
	party_rate = _account_rate(
		invoice_currency,
		party_currency,
		company_currency,
		invoice_booked_rate,
		source.get("party_exchange_rate"),
		reference_name,
		"the party account",
	)
	party_amount = _account_from_invoice(
		invoice_amount,
		invoice_currency,
		party_currency,
		invoice_booked_rate,
		party_rate,
		reference_name,
		precision,
	)
	return invoice_amount, account_amount, account_rate, party_amount


def _account_rate(
	invoice_currency,
	account_currency,
	company_currency,
	invoice_booked_rate,
	account_exchange_rate,
	reference_name,
	label,
):
	if account_currency == invoice_currency:
		return invoice_booked_rate
	if account_currency == company_currency:
		return Decimal(1)
	return _rate(account_exchange_rate, f"{label} on {reference_name}")


def _account_from_invoice(
	invoice_amount,
	invoice_currency,
	account_currency,
	invoice_booked_rate,
	account_rate,
	reference_name,
	precision,
):
	if account_currency == invoice_currency:
		return invoice_amount
	if account_currency != invoice_currency and account_rate == 1:
		return _quantize(invoice_amount * invoice_booked_rate, precision)
	invoice_base = _quantize(invoice_amount * invoice_booked_rate, precision)
	account_amount = _quantize(invoice_base / account_rate, precision)
	if invoice_amount > 0 and account_amount <= 0:
		raise MultiCurrencyPaymentError(
			f"The allocated amount for {reference_name} is too small to post in {account_currency}."
		)
	return account_amount


def _invoice_from_account(
	account_amount,
	invoice_currency,
	account_currency,
	invoice_booked_rate,
	account_rate,
	precision,
):
	if account_currency == invoice_currency or (invoice_booked_rate == 1 and account_rate == 1):
		return account_amount
	if account_rate == 1:
		return _quantize(account_amount / invoice_booked_rate, precision)
	return _quantize((account_amount * account_rate) / invoice_booked_rate, precision)


def _paid_amount(payment, allocated_amount, payment_currency, precision):
	raw = (payment or {}).get("paid_amount")
	if raw is None or raw is False or (isinstance(raw, str) and not raw.strip()):
		if allocated_amount < 0:
			raise MultiCurrencyPaymentError(f"Enter the paid amount in {payment_currency}.")
		return allocated_amount
	paid = _amount(raw, precision)
	if paid <= 0:
		raise MultiCurrencyPaymentError(f"Enter the paid amount in {payment_currency}.")
	return paid


_CHARGE_TYPES = {
	"Actual",
	"On Paid Amount",
	"On Net Total",
	"On Previous Row Amount",
	"On Previous Row Total",
}
_PREVIOUS_ROW = {"On Previous Row Amount", "On Previous Row Total"}


def calculate_taxes(taxes, base_amount, company_currency, cost_center, precision=2):
	"""Company-currency tax rows, using Payment Entry's charge types.

	``base_amount`` is the company-currency settlement of the allocated invoices.
	Percentage charges use that settlement. Included charges are treated as
	already inside it. Actual amounts are the amounts entered. The result does
	not read the bank amount, so an advance cannot change the tax.
	"""
	precision = int(precision)
	company_currency = clean_text(company_currency)
	base_amount = _quantize(_decimal(base_amount), precision)
	rows = []
	for index, source in enumerate(taxes or [], start=1):
		source = source or {}
		charge = clean_text(source.get("charge_type")) or "Actual"
		if charge not in _CHARGE_TYPES:
			raise MultiCurrencyPaymentError(
				"Charge type must be Actual, On Paid Amount, On Previous Row Amount, "
				"or On Previous Row Total."
			)
		account = clean_text(source.get("account") or source.get("account_head"))
		currency = clean_text(source.get("account_currency")) or company_currency
		if account and currency != company_currency:
			raise MultiCurrencyPaymentError(f"Currency for {account} must be {company_currency}.")
		add_deduct = clean_text(source.get("add_deduct_tax")) or "Add"
		if add_deduct not in ("Add", "Deduct"):
			raise MultiCurrencyPaymentError("Each tax row must add or deduct.")
		rows.append(
			{
				"idx": _optional_int(source.get("idx")) or index,
				"charge": charge,
				"account": account,
				"add_deduct": add_deduct,
				"included": _flag(source.get("included_in_paid_amount")),
				"rate": _decimal(source.get("rate")),
				"entered": _amount(source.get("tax_amount"), precision),
				"row_id": _optional_int(source.get("row_id")),
				"cost_center": clean_text(source.get("cost_center")) or clean_text(cost_center),
				"project": clean_text(source.get("project")),
				"branch": clean_text(source.get("branch")),
				"fraction": Decimal(0),
				"grand_fraction": Decimal(1),
			}
		)
	if not rows:
		return []
	rows.sort(key=lambda row: row["idx"])
	paid_after = base_amount
	if any(row["included"] for row in rows):
		cumulated = Decimal(0)
		for index, row in enumerate(rows):
			fraction = _tax_fraction(row, rows)
			row["fraction"] = fraction
			if index == 0:
				row["grand_fraction"] = Decimal(1) + fraction
			else:
				row["grand_fraction"] = rows[index - 1]["grand_fraction"] + fraction
			cumulated += fraction
		denominator = Decimal(1) + cumulated
		if denominator == 0:
			raise MultiCurrencyPaymentError("Included taxes cancel the paid amount.")
		paid_after = _quantize(base_amount / denominator, precision)
	running = paid_after
	for row in rows:
		current = _current_tax_amount(row, rows, paid_after, precision)
		if current < 0:
			raise MultiCurrencyPaymentError(
				"Enter a tax amount as a positive number and choose Add or Deduct."
			)
		if current and not row["account"]:
			raise MultiCurrencyPaymentError("Each tax row needs an account.")
		if current and not row["cost_center"]:
			raise MultiCurrencyPaymentError(f"{row['account']} needs a cost center.")
		signed = current if row["add_deduct"] == "Add" else -current
		running = _quantize(running + signed, precision)
		row["tax_amount_dec"] = current
		row["tax_amount"] = _show(current)
		row["signed_dec"] = signed
		row["total_dec"] = running
	return rows


def amount_after_exclusive_tax(amount, exclusive_company, rate, precision=2):
	"""Move a currency amount by an exclusive tax converted at ``rate``."""
	rate = _decimal(rate)
	if rate <= 0:
		rate = Decimal(1)
	adjusted = _decimal(amount) + (_decimal(exclusive_company) / rate)
	return _show(_quantize(adjusted, int(precision)))


def _deduction_rows(sources, company_currency, cost_center, precision):
	rows = []
	for source in sources or []:
		source = source or {}
		if _flag(source.get("is_exchange_gain_loss")):
			continue
		account = clean_text(source.get("account"))
		amount = _amount(source.get("amount"), precision)
		if not account and amount == 0:
			continue
		if not account:
			raise MultiCurrencyPaymentError("Each deduction needs an account.")
		currency = clean_text(source.get("account_currency")) or company_currency
		if currency != company_currency:
			raise MultiCurrencyPaymentError(f"Currency for {account} must be {company_currency}.")
		center = clean_text(source.get("cost_center")) or clean_text(cost_center)
		if amount and not center:
			raise MultiCurrencyPaymentError(f"{account} needs a cost center.")
		rows.append(
			{
				"account": account,
				"amount_dec": amount,
				"cost_center": center,
				"project": clean_text(source.get("project")),
				"branch": clean_text(source.get("branch")),
			}
		)
	return rows


def _append_tax_lines(
	accounts,
	tax_rows,
	payment_type,
	bank_account,
	payment_currency,
	payment_rate,
	company_currency,
	precision,
):
	for row in tax_rows:
		if row["tax_amount_dec"] == 0:
			continue
		side = _tax_side(payment_type, row["add_deduct"])
		line = _money_line(row["account"], row["tax_amount_dec"], Decimal(1), row["tax_amount_dec"], side)
		line["account_currency"] = company_currency
		line["cost_center"] = row["cost_center"]
		line["row_type"] = "tax"
		_copy_place(line, row)
		accounts.append(line)
		if row["included"]:
			continue
		bank_amount = _quantize(row["tax_amount_dec"] / payment_rate, precision)
		if bank_amount <= 0:
			raise MultiCurrencyPaymentError(
				f"The tax on {row['account']} is too small to post in {payment_currency}."
			)
		offset_rate = payment_rate
		if payment_currency != company_currency:
			offset_rate = _quantize(row["tax_amount_dec"] / bank_amount, 9)
		offset = _money_line(
			bank_account,
			bank_amount,
			offset_rate,
			row["tax_amount_dec"],
			"debit" if side == "credit" else "credit",
		)
		offset["account_currency"] = payment_currency
		offset["cost_center"] = row["cost_center"]
		offset["row_type"] = "tax_bank"
		accounts.append(offset)


def _append_deduction_lines(accounts, rows, company_currency):
	for row in rows:
		if row["amount_dec"] == 0:
			continue
		side = "debit" if row["amount_dec"] > 0 else "credit"
		amount = abs(row["amount_dec"])
		line = _money_line(row["account"], amount, Decimal(1), amount, side)
		line["account_currency"] = company_currency
		line["cost_center"] = row["cost_center"]
		line["row_type"] = "deduction"
		_copy_place(line, row)
		accounts.append(line)


def _tax_side(payment_type, add_deduct):
	if payment_type == "Receive":
		return "credit" if add_deduct == "Add" else "debit"
	return "debit" if add_deduct == "Add" else "credit"


def _tax_fraction(row, rows):
	if not row["included"]:
		return Decimal(0)
	if row["charge"] == "On Paid Amount" or row["charge"] == "On Net Total":
		fraction = row["rate"] / Decimal(100)
	elif row["charge"] in _PREVIOUS_ROW:
		previous = _previous_tax(row, rows)
		key = "fraction" if row["charge"] == "On Previous Row Amount" else "grand_fraction"
		fraction = (row["rate"] / Decimal(100)) * previous[key]
	else:
		return Decimal(0)
	if row["add_deduct"] == "Deduct":
		fraction *= -1
	return fraction


def _current_tax_amount(row, rows, paid_after, precision):
	if row["charge"] == "Actual":
		return row["entered"]
	if row["charge"] in ("On Paid Amount", "On Net Total"):
		return _quantize((row["rate"] / Decimal(100)) * paid_after, precision)
	previous = _previous_tax(row, rows)
	if row["charge"] == "On Previous Row Amount":
		base = previous.get("tax_amount_dec", previous.get("entered", Decimal(0)))
	else:
		base = previous.get("total_dec", Decimal(0))
	return _quantize((row["rate"] / Decimal(100)) * base, precision)


def _previous_tax(row, rows):
	earlier = [item for item in rows if item["idx"] < row["idx"]]
	if not earlier:
		raise MultiCurrencyPaymentError(
			"Cannot select charge type as 'On Previous Row Amount' or 'On Previous Row Total' for first row"
		)
	target = row["row_id"] or max(item["idx"] for item in earlier)
	found = next((item for item in earlier if item["idx"] == target), None)
	if found is None:
		raise MultiCurrencyPaymentError(f"Tax row {row['idx']} does not point at an earlier tax row.")
	return found


def _copy_place(line, row):
	if row.get("project"):
		line["project"] = row["project"]
	if row.get("branch"):
		line["branch"] = row["branch"]


def _public_tax(row):
	return {
		"idx": row["idx"],
		"account": row["account"],
		"charge_type": row["charge"],
		"add_deduct_tax": row["add_deduct"],
		"included_in_paid_amount": 1 if row["included"] else 0,
		"tax_amount": _show(row["tax_amount_dec"]),
		"base_tax_amount": _show(row["tax_amount_dec"]),
		"total": _show(row["total_dec"]),
		"base_total": _show(row["total_dec"]),
		"cost_center": row["cost_center"],
	}


def _public_deduction(row):
	return {
		"account": row["account"],
		"amount": _show(row["amount_dec"]),
		"cost_center": row["cost_center"],
		"is_exchange_gain_loss": 0,
	}


def _flag(value):
	return value not in (None, False, "", 0, "0")


def _optional_int(value):
	if value in (None, False, ""):
		return None
	try:
		return int(value)
	except (TypeError, ValueError):
		return None


def _advance(payment, unallocated, payment_currency, payment_rate, company_currency, precision):
	if unallocated == 0:
		return None
	account = clean_text((payment or {}).get("advance_account"))
	if not account:
		raise MultiCurrencyPaymentError(
			f"Paid amount is {_show(unallocated)} {payment_currency} above the allocated total. "
			"Choose an advance account."
		)
	currency = clean_text((payment or {}).get("advance_account_currency"))
	if not currency:
		raise MultiCurrencyPaymentError("Advance account currency is required.")
	if currency == payment_currency:
		amount = unallocated
		rate = Decimal(1) if currency == company_currency else payment_rate
	elif currency == company_currency:
		amount = _quantize(unallocated * payment_rate, precision)
		rate = Decimal(1)
	else:
		rate = _rate((payment or {}).get("advance_exchange_rate"), "the advance account")
		amount = _quantize((unallocated * payment_rate) / rate, precision)
	if amount <= 0:
		raise MultiCurrencyPaymentError(f"The unallocated amount is too small to post on {account}.")
	base = _quantize(amount * rate, precision)
	return {
		"account": account,
		"account_currency": currency,
		"amount_dec": amount,
		"rate_dec": rate,
		"base_dec": base,
	}


def _gain_loss_line(gap, payment_type, account, cost_center, company_currency, precision):
	gap = _quantize(gap, precision)
	if gap == 0:
		return None
	if not account or not cost_center:
		raise MultiCurrencyPaymentError(
			"Set the exchange gain/loss account and cost center on the company before posting a rate difference."
		)
	if payment_type == "Pay":
		side = "debit" if gap > 0 else "credit"
	else:
		side = "credit" if gap > 0 else "debit"
	line = _money_line(account, abs(gap), Decimal(1), abs(gap), side)
	line["cost_center"] = cost_center
	line["account_currency"] = company_currency
	return line


def _party_line(row, party_type, party, side):
	line = _money_line(
		row["account"],
		row["allocated_amount"],
		row["booked_rate"],
		row["booked_base_dec"],
		side,
	)
	line.update(
		{
			"party_type": party_type,
			"party": party,
			"reference_type": row["reference_doctype"],
			"reference_name": row["reference_name"],
			"account_currency": row["account_currency"],
		}
	)
	return line


def _advance_line(advance, party_type, party, side):
	line = _money_line(
		advance["account"],
		advance["amount_dec"],
		advance["rate_dec"],
		advance["base_dec"],
		side,
	)
	line.update(
		{
			"party_type": party_type,
			"party": party,
			"is_advance": "Yes",
			"account_currency": advance["account_currency"],
		}
	)
	return line


def _money_line(account, amount, rate, base, side):
	amount = _show(amount)
	base = _show(base)
	rate = _show(rate)
	return {
		"account": account,
		"party_type": "",
		"party": "",
		"account_currency": "",
		"exchange_rate": rate,
		"debit_in_account_currency": amount if side == "debit" else 0.0,
		"credit_in_account_currency": amount if side == "credit" else 0.0,
		"debit": base if side == "debit" else 0.0,
		"credit": base if side == "credit" else 0.0,
		"reference_type": "",
		"reference_name": "",
		"is_advance": "No",
		"cost_center": "",
	}


def _public_row(row):
	return {
		"account": row["account"],
		"account_currency": row["account_currency"],
		"reference_doctype": row["reference_doctype"],
		"reference_name": row["reference_name"],
		"invoice_currency": row["invoice_currency"],
		"outstanding_amount": _show(row["outstanding_amount"]),
		"allocated_invoice_amount": _show(row["allocated_invoice_amount"]),
		"allocated_amount": _show(row["allocated_amount"]),
		"party_amount": _show(row["party_amount"]),
		"booked_rate": _show(row["booked_rate"]),
		"invoice_booked_rate": _show(row["invoice_booked_rate"]),
		"payment_rate": _show(row["payment_rate"]),
		"booked_base": _show(row["booked_base_dec"]),
		"payment_base": _show(row["payment_base_dec"]),
		"payment_amount": _show(row["payment_amount_dec"]),
	}


def _public_advance(advance):
	if not advance:
		return None
	return {
		"account": advance["account"],
		"account_currency": advance["account_currency"],
		"amount": _show(advance["amount_dec"]),
		"exchange_rate": _show(advance["rate_dec"]),
		"base": _show(advance["base_dec"]),
	}


def _require_balance(accounts, precision):
	debit = sum((_decimal(row["debit"]) for row in accounts), Decimal(0))
	credit = sum((_decimal(row["credit"]) for row in accounts), Decimal(0))
	if _quantize(debit - credit, precision) != 0:
		raise MultiCurrencyPaymentError("The journal does not balance.")


def _required(payment, key, message):
	value = clean_text((payment or {}).get(key))
	if not value:
		raise MultiCurrencyPaymentError(message)
	return value


def _rate(value, label):
	try:
		number = _decimal(value)
	except MultiCurrencyPaymentError:
		number = Decimal(0)
	if number <= 0:
		raise MultiCurrencyPaymentError(f"Exchange rate for {label} has to be greater than zero.")
	return number


def _amount(value, precision):
	return _quantize(_decimal(value), precision)


def _decimal(value):
	if isinstance(value, Decimal):
		return value
	if value is None or value is False or value == "":
		return Decimal(0)
	try:
		return Decimal(str(value).strip())
	except Exception:
		raise MultiCurrencyPaymentError("Enter amounts and rates as numbers.") from None


def _quantize(value, precision):
	quant = Decimal(1).scaleb(-precision)
	return _decimal(value).quantize(quant, rounding=ROUND_HALF_UP)


def _show(value):
	number = _decimal(value)
	text = format(number, "f")
	if "." in text:
		text = text.rstrip("0").rstrip(".")
	return float(text) if text else 0.0


def spans_accounts(party_account, accounts) -> bool:
	"""True when the references are not all on the single party account."""
	names = {clean_text(account) for account in accounts or [] if clean_text(account)}
	if len(names) > 1:
		return True
	party_account = clean_text(party_account)
	return bool(names and party_account and names != {party_account})


def header_account(party_account, accounts):
	"""Keep the party account when one of the rows uses it, otherwise the first row."""
	party_account = clean_text(party_account)
	ordered = [clean_text(account) for account in accounts or [] if clean_text(account)]
	if party_account and party_account in ordered:
		return party_account
	return ordered[0] if ordered else party_account


def party_side_amount(account, allocations, advance=None) -> float:
	"""Invoice-currency total posted to one party account, including its advance."""
	account = clean_text(account)
	total = Decimal(0)
	for row in allocations or []:
		if clean_text((row or {}).get("account")) == account:
			total += _decimal((row or {}).get("allocated_amount"))
	if advance and clean_text(advance.get("account")) == account:
		total += _decimal(advance.get("amount"))
	return _show(total)


def paid_and_received(payment_type, bank_amount, bank_currency, party_currency, party_amount):
	"""Map the bank amount onto Paid Amount and Received Amount.

	Those two fields are the same number when the bank and the header party
	account share a currency, because Payment Entry rejects a received amount
	above the paid amount in that case. Otherwise the bank field keeps the
	bank amount and the party field keeps that account's own total.
	"""
	bank_amount = _show(_decimal(bank_amount))
	party_amount = _show(_decimal(party_amount))
	if clean_text(bank_currency) == clean_text(party_currency):
		return bank_amount, bank_amount
	if clean_text(payment_type) == "Pay":
		return bank_amount, party_amount
	return party_amount, bank_amount
