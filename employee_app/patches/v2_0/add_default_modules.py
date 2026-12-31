import frappe

SETTINGS = "Checkin App Setting"
CHILD = "Employee App Module"


def execute():
    try:
        add_rows()
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="employee_app: add_default_modules failed")


def add_rows():
    parent = {"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": "modules"}
    existing = frappe.get_all(CHILD, filters=parent, pluck="module_key")
    position = len(existing)

    for key in ("attendance", "hr"):
        if key in existing:
            continue
        position += 1
        frappe.get_doc({
            "doctype": CHILD,
            **parent,
            "idx": position,
            "module_key": key,
            "enabled": 1,
        }).insert(ignore_permissions=True)

    frappe.clear_document_cache(SETTINGS, SETTINGS)
    