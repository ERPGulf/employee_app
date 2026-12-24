import frappe

DEFAULT_MODULES = ("attendance", "hr")


def get_modules_for_user():
    rows = frappe.get_cached_doc("Checkin App Setting").get("modules")
    if not rows:
        return [{"key": key, "enabled": True, "settings": {}} for key in DEFAULT_MODULES]

    roles = frappe.get_roles()
    modules = []
    for row in rows:
        if not row.enabled:
            continue
        if row.role and row.role not in roles:
            continue
        modules.append({
            "key": row.module_key,
            "enabled": True,
            "settings": frappe.parse_json(row.settings or "{}"),
        })
    return modules

