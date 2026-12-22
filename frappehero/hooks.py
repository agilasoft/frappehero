app_name = "frappehero"
app_title = "Frappe Hero"
app_publisher = "Agilasoft"
app_description = "Group users and the documents they may use, map accounts, and review access, defaults, shares, dimensions, tax, opening entries, credit notes, debit notes, receivable repair, AR/AP accounts, invoice disputes, collection calls, multi-currency payments, BSP exchange rates, cheque leaves, and proof of payment."
app_email = "dev@agilasoft.com"
app_license = "mit"

required_apps = ["erpnext"]

app_logo_url = "/assets/frappehero/images/logo.svg"
app_color = "#2490ef"
app_home = "/desk/frappe-hero"

add_to_apps_screen = [
	{
		"name": "frappehero",
		"logo": app_logo_url,
		"title": "Frappe Hero",
		"route": app_home,
		"has_permission": "frappehero.api.has_app_permission",
		"sequence_id": 50,
	}
]

app_include_css = "/assets/frappehero/css/frappehero.css"
app_include_js = [
	"/assets/frappehero/js/frappehero.js",
	"/assets/frappehero/js/opening_invoice_creation_tool.js",
	"/assets/frappehero/js/document_status.js",
]

doctype_list_js = {
	"Hero Permission Group": "public/js/hero_permission_group_list.js",
}

boot_session = "frappehero.foreign_currency_management.extend_bootinfo"

_TRANSACTION_FORMS = [
	"Quotation",
	"Sales Order",
	"Delivery Note",
	"Sales Invoice",
	"Supplier Quotation",
	"Purchase Order",
	"Purchase Receipt",
	"Purchase Invoice",
]

_FOREIGN_CURRENCY_JS = "public/js/foreign_currency_management.js"

doctype_js = {
	"Sales Invoice": [
		_FOREIGN_CURRENCY_JS,
		"public/js/sales_invoice_dispute.js",
	],
	"Payment Entry": [
		"public/js/payment_entry_cheque.js",
		"public/js/payment_entry_references.js",
		"public/js/payment_entry_multi.js",
	],
	"Opening Invoice Creation Tool": "public/js/opening_invoice_creation_tool.js",
}
for _transaction_doctype in _TRANSACTION_FORMS:
	if _transaction_doctype == "Sales Invoice":
		continue
	doctype_js[_transaction_doctype] = _FOREIGN_CURRENCY_JS

# Credit Note uploads a return Sales Invoice. Debit Note uploads a return
# Purchase Invoice. ERPNext's own class still builds Sales and Purchase.
override_doctype_class = {
	"Opening Invoice Creation Tool": "frappehero.finance_desk.opening_invoice.OpeningInvoiceCreationTool",
	"Payment Entry": "frappehero.finance_desk.payment_entry.PaymentEntry",
}

after_install = "frappehero.install.after_install"
after_migrate = "frappehero.install.after_migrate"

doc_events = {
	"User Permission": {
		"validate": "frappehero.permissions.lock_hero_fields",
	},
	"GL Entry": {
		"validate": "frappehero.finance_desk.gl.apply_dimension_defaults",
	},
	"Currency Exchange": {
		"validate": "frappehero.finance_desk.sync.lock_bsp_rate",
	},
	"ToDo": {
		"after_insert": "frappehero.access_desk.assign.share_assignment",
	},
	"DocShare": {
		"before_save": "frappehero.access_desk.assign.keep_assignment_share",
	},
	"Payment Entry": {
		"before_validate": [
			"frappehero.finance_desk.payment_reference.set_invoice_currency",
			"frappehero.finance_desk.cheque.validate_payment",
			"frappehero.finance_desk.multi_currency_payment.apply_to_payment",
		],
		"validate": [
			"frappehero.finance_desk.cheque.validate_payment",
			"frappehero.finance_desk.proof.stamp_proof",
		],
		"on_submit": "frappehero.finance_desk.cheque.submit_payment",
		"on_cancel": "frappehero.finance_desk.cheque.cancel_payment",
		"on_trash": "frappehero.finance_desk.cheque.trash_payment",
	},
}

scheduler_events = {
	"daily": [
		"frappehero.access_desk.tasks.daily",
		"frappehero.finance_desk.tasks.daily_rates",
	],
}

# Permission Studio writes User Permissions. The ownership fields are read-only
# in the desk and are restored on validate unless the sync flag is set.
# BSP rates do the same for the BSP Rate check on Currency Exchange.
# Cheque Leaf reserves a number on a Pay or Internal Transfer before ERPNext
# asks for the bank reference, then marks it used, void, or free as the
# payment moves. An Internal Transfer draws that number from the Bank Account
# on Account Paid From. Migrate marks numbers already stored on an Internal
# Transfer so those cheques are not issued again.
# Payment references show the invoice currency and the invoice total in
# that currency. The transaction row also shows Allocated Amount and
# Exchange Rate. Grand Total and Outstanding stay off that grid. Allocated
# Amount stays in the party account currency.
# Payment Entry allocates one bank amount across several party accounts and
# invoice currencies. The party lines, advance, taxes, deductions, rate
# difference, and bank line post on that Payment Entry. Taxes and deductions
# are allowed when the invoice currency differs from the account currency.
# A payment on one account in that account's currency is unchanged.
# Opening Invoice Creation Tool accepts a Credit Note upload as a return Sales
# Invoice and a Debit Note upload as a return Purchase Invoice.
# Proof of Payment stores a file on the payment and stamps who uploaded it.
# The page lists open assignments that still have no file.
# Collection Call logs a call against a customer, emails the statement, and
# can draft a receipt or raise a claim, an incident, or a dispute.
# Assigning a user to any document shares it with that user: read, write, and
# share, plus submit when the DocType can be submitted. Frappe may then save a
# read-only share for someone who could not already open the document. The
# DocShare hook puts the assignment rights back before that row is written.
# Administrator and Guest are skipped. Document sharing turned off in System
# Settings leaves assignment unchanged. Closing the assignment leaves the share.
# Sales Invoice, Purchase Invoice, and Payment Entry show one status pill.
# A draft shows its own workflow state, including when Status still says
# Pending for Approval. A submitted invoice shows Paid, Partly
# Paid, Unpaid, Overdue, and the other ERPNext statuses. A submitted payment
# shows Submitted. A cancelled document shows Cancelled.
