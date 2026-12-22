# Preserve foreign currency amounts on exchange rate change

Frappe Hero adds configurable behavior for draft selling and buying transactions in ERPNext. When you change only the exchange rate, billing amounts in the **transaction currency** stay as entered and company-currency totals refresh using the new rate.

## Why this exists

ERPNext’s standard `conversion_rate` handler on transaction forms calls `apply_price_list()`. If the price list is in company currency but the invoice is in a foreign currency, item rates in the transaction currency can change when you adjust the exchange rate—even with **Ignore Pricing Rule** enabled. That breaks agreements that are fixed in the transaction currency (for example USD billing with a PHP price list).

## Enable the feature

1. Open **Hero Settings** (Frappe Hero workspace).
2. Under **Foreign Currency Management**, turn on **Preserve Foreign Currency Amounts**.
3. Choose which transaction types should use the behavior (Quotation through Purchase Invoice). Each per-doctype option appears only when the master setting is on.
4. Reload any open transaction form after changing settings.

Only **System Manager** and **Accounts Manager** can edit Hero Settings.

## Exchange rate vs transaction currency

| You change | Expected behavior |
|------------|-------------------|
| **Conversion rate only** (draft, foreign currency) | Transaction-currency rates, amounts, discounts, and tax amounts stay fixed; `base_*` and header company totals recalculate. |
| **Transaction currency** | Standard ERPNext repricing applies. |
| **Price list, qty, UOM, new items** | Standard ERPNext pricing applies. |
| **Submitted document** | Standard ERPNext rules; preserve does not run. |

## Selling and buying

The same rules apply to Quotations, Sales Orders, Delivery Notes, Sales Invoices, Supplier Quotations, Purchase Orders, Purchase Receipts, and Purchase Invoices when enabled for that type.

## Migrate from legacy Client Scripts

If you previously used custom Client Scripts named **Preserve Foreign Currency on Exchange Rate Change** on Sales Invoice and Purchase Invoice:

1. Enable Frappe Hero settings and test on a copy of a real draft invoice.
2. Change only the exchange rate and confirm transaction-currency line amounts do not move.
3. After verification on each site, open **Client Script** list, filter by those names, and disable the scripts (do not delete unrelated scripts).
4. Keep a screenshot or export of the old script until the next upgrade window closes.

Frappe Hero does not auto-disable legacy Client Scripts.

## Limitations

- Applies on the **desk form** where ERPNext’s transaction controller runs; bulk API updates that repricing server logic may behave differently until saved through the form.
- Does not replace ERPNext’s tax engine; it skips `apply_price_list()` and calls standard `calculate_taxes_and_totals()`.
- Payment Entry and other non-transaction DocTypes are out of scope.

## Upgrades and rollback

After upgrading Frappe Hero: `bench build --app frappehero`, `bench --site <site> migrate`, reload the desk.

To roll back: clear **Preserve Foreign Currency Amounts** in Hero Settings and disable the feature per DocType. Re-enable legacy Client Scripts if you still rely on them.

## Support example (ASL-MNL-INV-0000000497)

With USD grand total **1,462.71**, company-currency grand total should be:

| Exchange rate | PHP grand total |
|---------------|-----------------|
| 60.00 | 87,762.60 |
| 64.20 | 93,905.98 |
| 65.00 | 95,076.15 |
| 66.00 | 96,538.86 |

USD total stays **1,462.71** at each rate when only the exchange rate changes.