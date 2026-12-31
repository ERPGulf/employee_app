"""Shared checks for the employee app's sign-in endpoints.

Every pre-login endpoint proves who the employee is with these helpers: exact
mobile lookup, OTPs, password checks with lockout, and token issue. Never log or
return OTPs, passwords, tokens or mobile numbers.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets

import frappe
import phonenumbers
from frappe import _
from frappe.utils import cint
from frappe.utils.password import check_password, get_encryption_key
from werkzeug.wrappers import Response

OTP_TTL = 300  # seconds an OTP stays valid
OTP_TRIES = 5  # wrong codes that destroy an OTP
LOCK_AFTER = 10  # wrong OTPs or passwords in an hour that lock the employee
LOCK_FOR = 15 * 60  # seconds the lock lasts
TOO_MANY = "Too many attempts. Try again later."
UNKNOWN_NUMBER_LIMIT = 20  # lookups of unknown numbers per IP per hour
OTP_DAY_LIMIT = 20  # OTPs per employee per day
OTP_IP_LIMIT = 200  # OTPs per IP per hour (labour camps and offices share one address)

# What the app's shared service token may call. Each method proves the employee itself.
PRE_LOGIN_METHODS = {
    "employee_app.authentication.master_token",
    "employee_app.authentication.get_employee_login_policy",
    "employee_app.authentication.generate_and_send_otp",
    "employee_app.authentication.sign_up_api",
    "employee_app.authentication.otp_generate_for_cold_boot",
    "employee_app.authentication.cold_boot_api",
    "employee_app.authentication.refresh_employee_token",
    "employee_app.sign_in.otp_generate_for_sign_in",
    "employee_app.sign_in.sign_in_api",
    "employee_app.gauth.create_new_password",
    "employee_app.gauth.create_refresh_token",
    "employee_app.modules.api.get_app_requirements",
}


# ── Replies ──────────────────────────────────────────────────────────────────

def json_reply(body, status):
    return Response(json.dumps(body), status=status, mimetype="application/json")


def throttled_reply():
    return json_reply({"status": "error", "message": TOO_MANY}, 429)


def log_failure(where):
    """Undo the failed request's writes, log its traceback without local
    variables, and return a reference the caller can quote."""
    frappe.db.rollback()
    ref = frappe.generate_hash(length=10)
    frappe.log_error(f"{where} failed [{ref}]", frappe.get_traceback(), defer_insert=True)
    return ref


def failure_reply(where):
    return json_reply({"status": "error", "message": "Something went wrong", "ref": log_failure(where)}, 500)


def auth_event(event, employee=None, **fields):
    """One line in the employee_app.auth log. Never pass OTPs, passwords,
    tokens, mobile numbers or provider replies."""
    logger = frappe.logger("employee_app.auth")
    logger.setLevel(logging.INFO)  # Frappe's production default, ERROR, would drop these
    logger.info({"event": event, "employee": employee, "ip": getattr(frappe.local, "request_ip", None), **fields})


# ── Who is calling: exact numbers only ───────────────────────────────────────

def _region():
    country = frappe.db.get_single_value("System Settings", "country")
    code = country and frappe.db.get_value("Country", country, "code")
    return code.upper() if code else "SA"  # the app's home market, which WhatsApp delivery also assumes


def canonical_mobile(raw, region):
    """E.164 when the number parses (national for the site's country, or international
    with or without "+"), else its bare digits. Only the same number compares equal."""
    raw = str(raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    for text, default_region in ((raw, region), ("+" + digits, None)):
        try:
            number = phonenumbers.parse(text, default_region)
            if phonenumbers.is_possible_number(number):
                return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
        except phonenumbers.NumberParseException:
            pass
    return digits or None


def find_employee(raw_mobile):
    """The one Active employee with exactly this number, or None when unknown or ambiguous."""
    region = _region()
    wanted = canonical_mobile(raw_mobile, region)
    if not wanted:
        return None
    # Narrow by the last 7 digits, then compare whole numbers.
    # ponytail: unindexed scan, like the suffix match it replaces; add an indexed E.164 column if employees reach ~100k.
    rows = frappe.db.sql(
        """select name, employee_name, cell_number, user_id, status,
        custom_authentication, custom_high_security, custom_user_created_password,
        custom_employee_has_signed_up from `tabEmployee`
        where status = 'Active' and regexp_replace(cell_number, '[^0-9]', '') like %s""",
        ("%" + re.sub(r"\D", "", wanted)[-7:],),
        as_dict=True,
    )
    matches = [row for row in rows if canonical_mobile(row.cell_number, region) == wanted]
    if len(matches) > 1:
        auth_event("ambiguous_mobile", employees=[row.name for row in matches])
    if len(matches) != 1:
        _unknown_number()
    return matches[0] if len(matches) == 1 else None


def _unknown_number():
    """Count lookups of numbers that match no employee, per IP. Past the limit the IP
    gets 429 on further unknown numbers, so nobody can test a list of numbers to
    learn who works here. Real employees' own numbers keep working."""
    if frappe.flags.in_test:
        return
    limit = cint(frappe.conf.get("employee_app_unknown_number_limit_per_hour")) or UNKNOWN_NUMBER_LIMIT
    throttle(f"unknown-number:{getattr(frappe.local, 'request_ip', None)}", limit, 60 * 60)


# ── Throttling: atomic fixed-window counters ─────────────────────────────────

# INCR, and start the window on the first hit, as one atomic step.
_HIT = "local n = redis.call('INCR', KEYS[1]) if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end return n"
# Delete the OTP only while it still holds this digest, so one code works once.
# Digests are keyed hashes, so comparison timing reveals nothing about the code.
_CONSUME = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"


def _key(name):
    return frappe.cache().make_key(f"employee_app:auth:{name}")  # prefixed per site


def _hit(bucket, window):
    """Count one event in a fixed window and return the count so far."""
    return frappe.cache().eval(_HIT, 1, _key(bucket), window)


def throttle(bucket, limit, window):
    if _hit(bucket, window) > limit:
        raise frappe.RateLimitExceededError(TOO_MANY)


def throttle_ip(endpoint):
    """Coarse per-IP guard on a pre-login endpoint. Offices share one address, so it is generous."""
    limit = cint(frappe.conf.get("employee_app_ip_limit_per_hour")) or 600
    throttle(f"ip:{endpoint}:{getattr(frappe.local, 'request_ip', None)}", limit, 60 * 60)


def _check_lock(employee):
    # Raw get: RedisWrapper.exists() would prefix the already prefixed key again.
    # Reviewed: _key applies this site's make_key prefix; read Redis, not a request-local cache.
    if frappe.cache().get(_key(f"lock:{employee}")):  # nosemgrep: frappe-cache-breaks-multitenancy
        raise frappe.RateLimitExceededError(TOO_MANY)


def _failed(employee):
    """Count a wrong OTP or password. LOCK_AFTER in an hour lock the employee for LOCK_FOR."""
    if _hit(f"fail:{employee}", 60 * 60) >= LOCK_AFTER:
        # Reviewed: site-prefixed raw key, with the lock expiry set atomically.
        frappe.cache().set(_key(f"lock:{employee}"), 1, ex=LOCK_FOR)  # nosemgrep: frappe-cache-breaks-multitenancy
        auth_event("employee_locked", employee)
    else:
        auth_event("auth_failed", employee)


# ── OTPs: random, stored as a keyed hash, single use, limited tries ──────────

def _digest(code):
    # Derived from the site's encryption key, which lives in site_config.json, not the database.
    key = hmac.new(get_encryption_key().encode(), b"employee_app.otp", hashlib.sha256).digest()
    return hmac.new(key, str(code).strip().encode(), hashlib.sha256).hexdigest()


def _test_otp():
    """A fixed OTP for testing: employee_app_test_otp in site_config.json, else
    Whatsapp Saudi's Testing OTP while its Testing box is ticked. Only on sites in
    developer_mode: on production a fixed OTP would let anyone
    sign in as any employee."""
    if not frappe.conf.get("developer_mode"):
        return None
    if frappe.conf.get("employee_app_test_otp"):
        return str(frappe.conf.get("employee_app_test_otp"))
    if _testing_mode():
        code = str(frappe.db.get_single_value("Whatsapp Saudi", "testing_otp") or "").strip()
        return code or None
    return None


def issue_otp(employee):
    """A fresh OTP for this employee, replacing any earlier one. Deliver it out of band only."""
    _check_lock(employee)
    throttle(f"otp-send:{employee}", 1, 30)  # one OTP per 30 seconds
    throttle(f"otp-send-hour:{employee}", 10, 60 * 60)  # ten OTPs per hour
    throttle(f"otp-send-day:{employee}", cint(frappe.conf.get("employee_app_otp_daily_limit")) or OTP_DAY_LIMIT, 24 * 60 * 60)
    if not frappe.flags.in_test:  # shared counters would carry over between test runs
        ip_limit = cint(frappe.conf.get("employee_app_otp_ip_limit_per_hour")) or OTP_IP_LIMIT
        throttle(f"otp-send-ip:{getattr(frappe.local, 'request_ip', None)}", ip_limit, 60 * 60)
        _site_otp_cap()
    code = _test_otp() or str(100000 + secrets.randbelow(900000))  # 6 digits, no leading zero
    # Reviewed: _key isolates tenants; the Lua consume script needs an unpickled digest.
    cache = frappe.cache()  # nosemgrep: frappe-cache-breaks-multitenancy
    cache.set(_key(f"otp:{employee}"), _digest(code), ex=OTP_TTL)
    cache.delete(_key(f"otp-try:{employee}"))
    return code


def _site_otp_cap():
    """All OTPs of this site in a day: a cap against SMS/WhatsApp cost abuse, with one
    alert in the Error Log when it is reached. Default: 3 per active employee, at least
    1000 (employee_app_otp_site_daily_limit overrides)."""
    limit = cint(frappe.conf.get("employee_app_otp_site_daily_limit")) or max(
        1000, 3 * frappe.db.count("Employee", {"status": "Active"})
    )
    sent = _hit("otp-send-site-day", 24 * 60 * 60)
    if sent == limit + 1:
        auth_event("otp_site_daily_limit_reached", limit=limit)
        frappe.log_error(
            title="employee_app: daily OTP limit reached",
            message=f"{limit} OTPs were sent today. Further OTPs are refused until the day's window ends. "
            "If this is genuine, raise employee_app_otp_site_daily_limit in site_config.json.",
            defer_insert=True,
        )
    if sent > limit:
        raise frappe.RateLimitExceededError(TOO_MANY)


def verify_otp(employee, code):
    """True once, for the right code. Wrong codes count towards OTP_TRIES and the lock."""
    _check_lock(employee)
    cache = frappe.cache()
    if code and cache.eval(_CONSUME, 1, _key(f"otp:{employee}"), _digest(code)) == 1:
        return True
    _failed(employee)
    if _hit(f"otp-try:{employee}", OTP_TTL) >= OTP_TRIES:
        cache.delete(_key(f"otp:{employee}"))
    return False


def send_otp(employee):
    """Issue an OTP to an employee row from find_employee and send it by WhatsApp.
    True when the provider accepted it."""
    code = issue_otp(employee.name)
    if _test_otp():
        return True
    # Reviewed: fixed provider method, never a caller-selected callable; frappe.call
    # also filters keyword arguments for the installed provider's signature.
    result = frappe.call(  # nosemgrep: frappe-codeinjection-eval
        "whatsapp_saudi.overrides.whtatsapp_notification.send_otp",
        phone=_clean_phone_number(employee.cell_number),
        otp_code=code,
    )
    # whatsapp_saudi answers {"success": True} or {"status": "success"}, depending on the provider.
    sent = isinstance(result, dict) and (result.get("success") is True or result.get("status") == "success")
    auth_event("otp_sent" if sent else "otp_not_delivered", employee.name)
    return sent


def _clean_phone_number(number):
    """The digits-only form WhatsApp delivery has always used."""
    phone = number.replace("+", "").replace("-", "").replace(" ", "")
    if phone.startswith("00"):
        phone = phone[2:]
    elif phone.startswith("0"):
        if len(phone) == 10:
            phone = "966" + phone[1:]
    else:
        if len(phone) < 10:
            phone = "966" + phone
    if phone.startswith("0"):
        phone = phone[1:]
    return phone


# ── Passwords ────────────────────────────────────────────────────────────────

def verify_password(employee, user, password):
    """check_password behind the same lock and failure count as OTPs. The app's
    managed placeholder is never a credential: those values were kept in plaintext."""
    from employee_app.authentication import is_placeholder_password

    _check_lock(employee)
    if not isinstance(password, str) or not password or is_placeholder_password(password):
        return False
    try:
        check_password(user, password)
        return True
    except frappe.AuthenticationError:
        _failed(employee)
        return False


def password_too_weak(user, password):
    """Frappe's password policy (System Settings > Enable Password Policy). Passes while it is off."""
    from frappe.core.doctype.user.user import test_password_strength

    user_data = frappe.db.get_value("User", user, ["first_name", "middle_name", "last_name", "email", "birth_date"])
    result = test_password_strength(password, user_data=user_data)
    return bool(result) and not result["feedback"]["password_policy_validation_passed"]


def password_setup_allowed(emp):
    """Mobile in-app setup, for employees whose mobile policy uses a password.

    get_employee_login_policy reports it to the app as otp_verified_password_setup,
    and create_new_password checks it again when it changes the password.
    Tenant switch: allow_in_app_password_setup.
    """
    from employee_app.authentication import get_login_policies

    return bool(
        _setting("allow_in_app_password_setup")
        and get_login_policies(emp)["sign_in_policy"]["password_policy"] != "No"
        and _otp_may_set_password(emp)
    )


def erp_password_setup_allowed(emp):
    """Setup of the ERP website password for OTP-only employees, whose mobile policy
    never asks for one. Their mobile policy stays OTP.

    Reported as erp_web_password_setup_allowed; create_new_password checks it again.
    Tenant switch: allow_erp_password_setup.
    """
    from employee_app.authentication import get_login_policies

    return bool(
        _setting("allow_erp_password_setup")
        and get_login_policies(emp)["sign_in_policy"]["password_policy"] == "No"
        and _otp_may_set_password(emp)
    )


def _otp_may_set_password(emp):
    """Whom an OTP may set a password for at all, whichever channel offers it."""
    from employee_app.authentication import AUTH_BOTH, get_login_policies

    user = emp.get("user_id")
    return bool(
        emp.get("status") == "Active"
        and emp.get("custom_employee_has_signed_up")
        and user
        and frappe.db.get_value("User", user, "enabled")
        # Both mode keeps two factors: an OTP may create the first password, never replace one.
        and not (get_login_policies(emp)["authentication"] == AUTH_BOTH and emp.get("custom_user_created_password"))
        and not _testing_mode()
    )


def _setting(field):
    # get_singles_dict, unlike get_single_value, doesn't throw before migrate adds the field.
    return cint(frappe.db.get_singles_dict("Checkin App Setting").get(field))


def _testing_mode():
    return frappe.db.exists("DocType", "Whatsapp Saudi") and cint(
        frappe.db.get_single_value("Whatsapp Saudi", "testing")
    )


# ── Tokens: issued after verification, revoked when security tightens ────────

def issue_app_tokens(user):
    """An access and refresh token for the app's OAuth client, once the caller has
    proved who they are. None when the user is disabled."""
    from employee_app.gauth import _issue_bearer_token

    if not frappe.db.get_value("User", user, "enabled"):
        return None
    client = _app_oauth_client()
    if not client:
        frappe.throw(_("No OAuth Client found"))
    return _issue_bearer_token(user, client.name, client.scopes)


def _app_oauth_client():
    """The OAuth Client the app signs in with (Checkin App Setting.app_key, as
    master_token uses), else the site's first one, as sign-in always used."""
    fields = ["name", "scopes"]
    try:
        app_name = base64.b64decode(frappe.db.get_single_value("Checkin App Setting", "app_key") or "").decode()
    except ValueError:
        app_name = None
    pinned = app_name and frappe.db.get_value("OAuth Client", {"app_name": app_name}, fields, as_dict=True)
    return pinned or frappe.db.get_value("OAuth Client", {}, fields, as_dict=True)


def revoke_tokens(user):
    """End every OAuth session of this user: their access and refresh tokens stop working."""
    frappe.db.set_value("OAuth Bearer Token", {"user": user, "status": "Active"}, "status", "Revoked")


def rotate_refresh_token(refresh_token):
    """A new token pair for a refresh token, at most once per token, else None.

    A refresh token that comes back after use was probably copied, so it ends
    every session of its user (RFC 9700). A client retrying after a lost reply
    signs in again.
    """
    from employee_app.gauth import _issue_bearer_token

    # Only a plain string may reach the query: other JSON types act as filter operators or get type-converted.
    if not isinstance(refresh_token, str) or not refresh_token:
        return None
    name = frappe.db.get_value("OAuth Bearer Token", {"refresh_token": refresh_token}, "name")
    if not name:
        return None
    # Lock by primary key (refresh_token has no index): two requests can't both rotate one token.
    old = frappe.db.get_value(
        "OAuth Bearer Token", name, ["client", "user", "scopes", "status"], as_dict=True, for_update=True
    )
    if old.status != "Active":
        revoke_tokens(old.user)
        # Persist replay revocation even for legacy GET callers, which Frappe rolls back.
        frappe.db.commit()  # nosemgrep: frappe-manual-commit
        auth_event("refresh_token_reused", user=old.user)
        return None
    if not frappe.db.get_value("User", old.user, "enabled"):
        return None
    frappe.db.set_value("OAuth Bearer Token", name, "status", "Revoked")
    return _issue_bearer_token(old.user, old.client, old.scopes)  # commits


def on_employee_security_change(doc, method=None):
    """Employee on_update: turning High Security on, or the employee leaving Active,
    ends their app sessions. Raw SQL updates skip this hook."""
    if not doc.get("user_id"):
        return
    tightened = doc.get("custom_high_security") and doc.has_value_changed("custom_high_security")
    inactive = doc.get("status") != "Active" and doc.has_value_changed("status")
    if tightened or inactive:
        revoke_tokens(doc.user_id)
        auth_event("tokens_revoked", doc.name, reason="high_security_on" if tightened else "not_active")


def reset_signup_on_authentication_change(doc, method=None):
    """Employee validate: changing the Authentication method means the employee must
    sign up again, so clear Employee_has_Signed_up in the same save."""
    if doc.is_new() or not doc.has_value_changed("custom_authentication"):
        return
    if doc.get("custom_employee_has_signed_up"):
        doc.custom_employee_has_signed_up = 0
        auth_event("signup_reset", doc.name, reason="authentication_changed")


def on_user_disabled(doc, method=None):
    """User on_update: Frappe logs a disabled user out of Desk; end their OAuth sessions too
    (bearer tokens are not checked against User.enabled)."""
    if not doc.enabled and doc.has_value_changed("enabled"):
        revoke_tokens(doc.name)
        auth_event("tokens_revoked", user=doc.name, reason="user_disabled")


# ── The shared service user: never desk rights ──────────────────────────────

def service_user_problem(user, user_type=None, roles=None):
    """Why this user cannot be the app's shared service user, or None."""
    if user == "Administrator":
        return _("Administrator cannot be the service user. Use a Website User with no roles.")
    if (user_type or frappe.db.get_value("User", user, "user_type")) != "Website User":
        return _("The service user {0} must be a Website User, not a System User.").format(user)
    if "System Manager" in (roles if roles is not None else frappe.get_roles(user)):
        return _("The service user {0} must not have the System Manager role.").format(user)
    return None


def validate_service_user_change(doc, method=None):
    """User validate: the service user cannot be given desk rights on its User form."""
    service_user = frappe.db.get_single_value("Checkin App Setting", "user")
    if not service_user or doc.name != service_user:
        return
    problem = service_user_problem(doc.name, doc.user_type, [r.role for r in doc.get("roles") or []])
    if not problem:
        return
    before = doc.get_doc_before_save()
    if before and service_user_problem(before.name, before.user_type, [r.role for r in before.get("roles") or []]):
        # Already wrong before this save: let it through, so it can be fixed step by step.
        # master_token keeps refusing it until it is a Website User without System Manager.
        frappe.msgprint(problem, alert=True)
        return
    frappe.throw(problem)


# ── The shared service token stays on the pre-login methods ──────────────────

def service_gate():
    """auth_hooks: limit the app's service token to PRE_LOGIN_METHODS.

    Other calls get 403, unless employee_app_service_gate = "log" in
    site_config.json, which only logs them (to review a site's app traffic).
    """
    if not frappe.get_request_header("Authorization") or frappe.session.user in (None, "", "Guest"):
        return
    if frappe.session.user != frappe.db.get_single_value("Checkin App Setting", "user"):
        return
    path = frappe.request.path
    method = frappe.form_dict.get("cmd") or path.partition("/method/")[2] or path
    if method in PRE_LOGIN_METHODS:
        return
    auth_event("service_token_outside_pre_login", method=method)
    if frappe.conf.get("employee_app_service_gate") != "log":
        raise frappe.PermissionError
