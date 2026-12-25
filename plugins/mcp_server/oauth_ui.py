"""OSPy session checks and explicit, CSRF-protected OAuth consent."""

import hashlib
import json
from urllib.parse import urlsplit

import web
from ospy.helpers import verify_csrf
from ospy.options import options


def checked_resource(value):
    value = str(value).strip()
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.path != "/mcp"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or "*" in value
        or any(ord(c) < 33 for c in value)
        or len(value) > 2048
    ):
        raise ValueError("invalid_oauth_resource")
    _ = parsed.port
    return value


def owner_state(subject):
    # Passwordless/initial setup sessions must never authorize remote clients.
    if options.no_password or options.first_installation or not subject:
        return None
    from ospy.users import users, category_key

    if subject == options.admin_user:
        account = options
    else:
        account = users.find_by_name(subject)
        if account is None or category_key(account.category) != "2":
            return None
    password = getattr(account, "password_hash", "")
    salt = getattr(account, "password_salt", "")
    if not password or password == "opendoor" or not salt:
        return None
    state = [
        subject,
        password,
        salt,
        getattr(account, "two_factor_method", "none"),
        getattr(account, "two_factor_secret", ""),
    ]
    return hashlib.sha256(json.dumps(state, ensure_ascii=False).encode()).hexdigest()


def current_admin():
    from ospy.server import session

    subject = session.get("visitor")
    return (
        subject
        if (
            session.get("validated") is True
            and session.get("category") == "admin"
            and owner_state(subject)
        )
        else None
    )


def headers():
    web.header("Cache-Control", "no-store")
    web.header("Referrer-Policy", "no-referrer")
    web.header("X-Frame-Options", "DENY")
    web.header("Content-Security-Policy", "frame-ancestors 'none'")


def consent(page, plugin, post=False):
    from ospy.server import session
    from .oauth_provider import callback_url

    headers()
    provider = plugin.get_oauth_provider()
    if provider is None or not plugin.plugin_options["enabled"]:
        raise web.notfound()
    q = web.input(read="", control="", configure="")
    identifier = q.get("request", "")
    pending = provider.store.pending(identifier)
    if pending is None:
        raise web.badrequest()
    if not current_admin():
        if post or session.get("validated"):
            raise web.forbidden()
        if options.no_password or options.first_installation:
            raise web.forbidden()
        # Opaque request id only; the core resumes at a fixed local route.
        session["mcp_oauth_return"] = identifier
        raise web.seeother("/login", True)
    if post:
        verify_csrf(q)
        if session.get("mcp_oauth_consent") != identifier:
            raise web.forbidden()
        action = q.get("action")
        if action not in ("approve", "deny"):
            raise web.badrequest()
        scopes = [s for s in ("read", "control", "configure") if q.get(s) == "on"]
        try:
            request, code = provider.store.approve(
                identifier, current_admin(), scopes, action == "approve"
            )
        except ValueError:
            raise web.badrequest() from None
        session.pop("mcp_oauth_consent", None)
        plugin.store().audit(
            "administrator", "oauth_consent", "ok" if code else "denied"
        )
        destination = callback_url(
            request["redirect_uri"],
            provider.issuer,
            state=request.get("state"),
            code=code,
            error=None if code else "access_denied",
        )
        raise web.seeother(destination, True)
    session["mcp_oauth_consent"] = identifier
    client = provider.store.client(pending["client_id"])
    permissions = provider.store.consent_options(pending, current_admin())
    return page.plugin_render.mcp_oauth_consent(
        identifier,
        client.get("client_name") or "OAuth client",
        pending["redirect_uri"],
        permissions["scopes"],
        "/mcp_authorize",
        permissions["selected"],
        permissions["missing"],
        permissions["reauthorize"],
    )
