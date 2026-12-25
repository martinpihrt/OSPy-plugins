"""Bounded OAuth grants and hashed credentials in the existing MCP database."""

import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.parse import parse_qsl, urlsplit

SCOPES = frozenset(("read", "control", "configure"))


class OAuthFailure(ValueError):
    pass


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def checked_scopes(values):
    values = sorted(set(values))
    if not values or not set(values) <= SCOPES:
        raise OAuthFailure("invalid_scope")
    return values


def checked_redirect(value):
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or any(ord(c) < 33 for c in value)
    ):
        raise OAuthFailure("invalid_redirect_uri")
    parsed = urlsplit(value)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if (
        parsed.scheme != "https" and not (parsed.scheme == "http" and local)
    ) or not parsed.hostname:
        raise OAuthFailure("invalid_redirect_uri")
    if parsed.username or parsed.password or parsed.fragment or "*" in value:
        raise OAuthFailure("invalid_redirect_uri")
    if any(
        k in ("code", "state", "error", "error_description", "iss")
        for k, v in parse_qsl(parsed.query)
    ):
        raise OAuthFailure("invalid_redirect_uri")
    _ = parsed.port
    return value


class OAuthStore:
    ACCESS_SECONDS = 900
    GRANT_SECONDS = 30 * 24 * 3600
    REAUTHORIZE_SECONDS = 24 * 3600

    def __init__(self, base, resource, owner_state):
        self.base, self.resource, self.owner_state = base, resource, owner_state
        self.lock = base.lock
        with self.lock, base.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS oauth_clients (
                    id TEXT PRIMARY KEY, data TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_pending (
                    id TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_codes (
                    digest TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_grants (
                    id TEXT PRIMARY KEY, client TEXT NOT NULL, subject TEXT NOT NULL,
                    owner_state TEXT NOT NULL, scopes TEXT NOT NULL, resource TEXT NOT NULL,
                    expires REAL NOT NULL, enabled INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_access (
                    id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, grant_id TEXT NOT NULL,
                    scopes TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_refresh (
                    digest TEXT PRIMARY KEY, grant_id TEXT NOT NULL, scopes TEXT NOT NULL,
                    expires REAL NOT NULL, used INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_limits (
                    bucket TEXT PRIMARY KEY, count INTEGER NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_reauthorize (
                    client TEXT NOT NULL, subject TEXT NOT NULL, resource TEXT NOT NULL,
                    grant_id TEXT UNIQUE NOT NULL, scopes TEXT NOT NULL, expires REAL NOT NULL,
                    PRIMARY KEY (client, subject, resource));
            """)

    def _prune(self, db):
        now = time.time()
        for table in (
            "oauth_pending",
            "oauth_codes",
            "oauth_access",
            "oauth_refresh",
            "oauth_grants",
            "oauth_limits",
            "oauth_reauthorize",
        ):
            db.execute("DELETE FROM " + table + " WHERE expires<=?", (now,))
        db.execute("DELETE FROM oauth_reauthorize WHERE grant_id NOT IN (SELECT id FROM oauth_grants)")
        for table in ("oauth_access", "oauth_refresh"):
            db.execute(
                "DELETE FROM "
                + table
                + " WHERE grant_id NOT IN (SELECT id FROM oauth_grants)"
            )
        db.execute(
            "DELETE FROM oauth_clients WHERE created<? AND id NOT IN (SELECT client FROM oauth_grants)",
            (now - 86400,),
        )

    def _limit(self, db, operation, limit):
        bucket = operation + ":" + str(int(time.time()) // 60)
        row = db.execute(
            "SELECT count FROM oauth_limits WHERE bucket=?", (bucket,)
        ).fetchone()
        count = row[0] if row else 0
        if count >= limit:
            raise OAuthFailure("temporarily_unavailable")
        db.execute(
            "INSERT OR REPLACE INTO oauth_limits VALUES (?, ?, ?)",
            (bucket, count + 1, time.time() + 120),
        )

    def register(self, document):
        identifier = document.get("client_id", "")
        redirects = document.get("redirect_uris", [])
        name = document.get("client_name") or "OAuth client"
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", identifier)
            or not isinstance(name, str)
            or len(name) > 100
            or any(ord(c) < 32 for c in name)
            or not 1 <= len(redirects) <= 10
        ):
            raise OAuthFailure("invalid_client_metadata")
        for redirect in redirects:
            checked_redirect(redirect)
        if document.get("token_endpoint_auth_method") not in (
            "none",
            "client_secret_post",
            "client_secret_basic",
        ):
            raise OAuthFailure("invalid_client_metadata")
        if document.get("scope"):
            checked_scopes(document["scope"].split())
        encoded = json.dumps(document, allow_nan=False)
        if len(encoded.encode()) > 16384:
            raise OAuthFailure("invalid_client_metadata")
        with self.lock, self.base.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._prune(db)
            self._limit(db, "register", 10)
            if db.execute("SELECT count(*) FROM oauth_clients").fetchone()[0] >= 100:
                raise OAuthFailure("temporarily_unavailable")
            db.execute(
                "INSERT INTO oauth_clients VALUES (?, ?, ?)",
                (identifier, encoded, time.time()),
            )

    def client(self, identifier):
        with self.lock, self.base.connect() as db:
            row = db.execute(
                "SELECT data FROM oauth_clients WHERE id=?", (identifier,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def begin(self, client, params):
        scopes = checked_scopes(params.get("scopes") or ["read"])
        if params.get("resource") != self.resource:
            raise OAuthFailure("invalid_target")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", params.get("code_challenge", "")):
            raise OAuthFailure("invalid_request")
        if len(params.get("state") or "") > 2048:
            raise OAuthFailure("invalid_request")
        document = dict(params, client_id=client["client_id"], scopes=scopes)
        if str(document["redirect_uri"]) not in client.get("redirect_uris", []):
            raise OAuthFailure("invalid_redirect_uri")
        checked_redirect(document["redirect_uri"])
        identifier = secrets.token_hex(24)
        with self.lock, self.base.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._prune(db)
            self._limit(db, "authorize", 60)
            if db.execute("SELECT count(*) FROM oauth_pending").fetchone()[0] >= 200:
                raise OAuthFailure("temporarily_unavailable")
            db.execute(
                "INSERT INTO oauth_pending VALUES (?, ?, ?)",
                (identifier, json.dumps(document), time.time() + 600),
            )
        return identifier

    def pending(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(
            r"[a-f0-9]{48}", identifier
        ):
            return None
        with self.lock, self.base.connect() as db:
            row = db.execute(
                "SELECT data FROM oauth_pending WHERE id=? AND expires>?",
                (identifier, time.time()),
            ).fetchone()
        if not row:
            return None
        data = json.loads(row[0])
        if data["resource"] != self.resource or self.client(data["client_id"]) is None:
            return None
        return data

    def _scope_change(self, db, client, subject, owner):
        row = db.execute(
            "SELECT r.*, g.owner_state FROM oauth_reauthorize r JOIN oauth_grants g "
            "ON r.grant_id=g.id WHERE r.client=? AND r.subject=? AND r.resource=? "
            "AND r.expires>? AND g.expires>? AND g.enabled=0",
            (client, subject, self.resource, time.time(), time.time()),
        ).fetchone()
        if not row or not owner or not hmac.compare_digest(owner, row["owner_state"]):
            return None
        return dict(row)

    def request_permissions(self, grant_id, scopes):
        """Revoke the old grant and prepare a fresh, explicitly consented authorization."""
        desired = checked_scopes(scopes)
        with self.lock, self.base.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._prune(db)
            grant = db.execute("SELECT * FROM oauth_grants WHERE id=? AND resource=?",
                               (grant_id, self.resource)).fetchone()
            if not grant:
                raise OAuthFailure("invalid_grant")
            owner = self.owner_state(grant["subject"])
            if not owner or not hmac.compare_digest(owner, grant["owner_state"]):
                raise OAuthFailure("invalid_grant")
            change = self._scope_change(db, grant["client"], grant["subject"], owner)
            if change and change["grant_id"] != grant_id:
                raise OAuthFailure("temporarily_unavailable")
            if not grant["enabled"] and not change:
                raise OAuthFailure("invalid_grant")
            if grant["enabled"] and desired == sorted(json.loads(grant["scopes"])):
                return False
            row = db.execute("SELECT data FROM oauth_clients WHERE id=?", (grant["client"],)).fetchone()
            if not row:
                raise OAuthFailure("invalid_client")
            # Registration limits what a client may request, not its token
            # privileges. Allow it to request the advertised scopes after this
            # explicit edit; the next consent is capped at the selected scopes.
            # Other grants and their existing tokens are never expanded.
            client = json.loads(row["data"])
            client["scope"] = " ".join(sorted(SCOPES))
            db.execute("UPDATE oauth_clients SET data=? WHERE id=?",
                       (json.dumps(client, allow_nan=False), grant["client"]))
            db.execute("UPDATE oauth_grants SET enabled=0 WHERE id=?", (grant_id,))
            db.execute("INSERT OR REPLACE INTO oauth_reauthorize VALUES (?, ?, ?, ?, ?, ?)",
                       (grant["client"], grant["subject"], self.resource, grant_id,
                        json.dumps(desired), min(grant["expires"], time.time() + self.REAUTHORIZE_SECONDS)))
        return True

    def consent_options(self, request, subject):
        """Select only requested scopes; an edit additionally caps the next consent."""
        owner = self.owner_state(subject)
        with self.lock, self.base.connect() as db:
            change = self._scope_change(db, request["client_id"], subject, owner)
        requested = set(request["scopes"])
        if not change:
            return dict(scopes=sorted(requested), selected=["read"] if "read" in requested else [],
                        missing=[], reauthorize=False)
        desired = set(json.loads(change["scopes"]))
        return dict(scopes=sorted(desired & requested), selected=sorted(desired & requested),
                    missing=sorted(desired - requested), reauthorize=True)

    def approve(self, identifier, subject, scopes, allow):
        owner = self.owner_state(subject)
        if not owner:
            raise OAuthFailure("access_denied")
        granted = checked_scopes(scopes) if allow else []
        with self.lock, self.base.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT data FROM oauth_pending WHERE id=? AND expires>?",
                (identifier, time.time()),
            ).fetchone()
            if not row:
                raise OAuthFailure("invalid_request")
            request = json.loads(row[0])
            if request["resource"] != self.resource or not set(granted) <= set(
                request["scopes"]
            ):
                raise OAuthFailure("invalid_scope")
            change = self._scope_change(db, request["client_id"], subject, owner)
            if allow and change:
                desired = set(json.loads(change["scopes"]))
                if not desired <= set(request["scopes"]) or not set(granted) <= desired:
                    raise OAuthFailure("invalid_scope")
            db.execute("DELETE FROM oauth_pending WHERE id=?", (identifier,))
            if not allow:
                return request, None
            self._prune(db)
            if change:
                # Never re-enable the old grant: its old token family must stay
                # invalid forever. Removing it also avoids exhausting grant slots.
                db.execute("DELETE FROM oauth_reauthorize WHERE grant_id=?", (change["grant_id"],))
                db.execute("DELETE FROM oauth_access WHERE grant_id=?", (change["grant_id"],))
                db.execute("DELETE FROM oauth_refresh WHERE grant_id=?", (change["grant_id"],))
                db.execute("DELETE FROM oauth_grants WHERE id=?", (change["grant_id"],))
            if db.execute("SELECT count(*) FROM oauth_grants").fetchone()[0] >= 100:
                raise OAuthFailure("temporarily_unavailable")
            grant_id = secrets.token_hex(12)
            code = secrets.token_urlsafe(32)
            db.execute(
                "INSERT INTO oauth_grants VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                (
                    grant_id,
                    request["client_id"],
                    subject,
                    owner,
                    json.dumps(granted),
                    self.resource,
                    time.time() + self.GRANT_SECONDS,
                ),
            )
            document = dict(request, grant_id=grant_id, scopes=granted, subject=subject)
            db.execute(
                "INSERT INTO oauth_codes VALUES (?, ?, ?)",
                (digest(code), json.dumps(document), time.time() + 120),
            )
            return request, code

    def code(self, client_id, code):
        if not isinstance(code, str) or not 20 <= len(code) <= 200:
            return None
        with self.lock, self.base.connect() as db:
            row = db.execute(
                "SELECT data, expires FROM oauth_codes WHERE digest=? AND expires>?",
                (digest(code), time.time()),
            ).fetchone()
        if not row:
            return None
        result = json.loads(row["data"])
        return (
            dict(result, expires_at=row["expires"])
            if result["client_id"] == client_id
            else None
        )

    def _valid_grant(self, db, identifier):
        row = db.execute(
            "SELECT * FROM oauth_grants WHERE id=? AND enabled=1 AND expires>?",
            (identifier, time.time()),
        ).fetchone()
        if not row or row["resource"] != self.resource:
            return None
        owner = self.owner_state(row["subject"])
        if not owner or not hmac.compare_digest(owner, row["owner_state"]):
            return None
        return dict(row)

    def _issue(self, db, grant, scopes):
        scopes = checked_scopes(scopes)
        if not set(scopes) <= set(json.loads(grant["scopes"])):
            raise OAuthFailure("invalid_scope")
        if (
            db.execute(
                "SELECT count(*) FROM oauth_refresh WHERE grant_id=?", (grant["id"],)
            ).fetchone()[0]
            >= 4096
        ):
            raise OAuthFailure("temporarily_unavailable")
        access, refresh = "ospy_oauth_" + secrets.token_urlsafe(
            32
        ), secrets.token_urlsafe(48)
        now = time.time()
        db.execute("DELETE FROM oauth_access WHERE grant_id=?", (grant["id"],))
        db.execute(
            "INSERT INTO oauth_access VALUES (?, ?, ?, ?, ?)",
            (
                secrets.token_hex(12),
                digest(access),
                grant["id"],
                json.dumps(scopes),
                min(now + self.ACCESS_SECONDS, grant["expires"]),
            ),
        )
        db.execute(
            "INSERT INTO oauth_refresh VALUES (?, ?, ?, ?, 0)",
            (digest(refresh), grant["id"], json.dumps(scopes), grant["expires"]),
        )
        return dict(
            access_token=access,
            token_type="Bearer",
            expires_in=min(self.ACCESS_SECONDS, max(0, int(grant["expires"] - now))),
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    def exchange_code(self, client_id, code):
        with self.lock, self.base.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT data FROM oauth_codes WHERE digest=? AND expires>?",
                (digest(code), time.time()),
            ).fetchone()
            if not row:
                raise OAuthFailure("invalid_grant")
            data = json.loads(row[0])
            grant = self._valid_grant(db, data["grant_id"])
            if not grant or data["client_id"] != client_id:
                raise OAuthFailure("invalid_grant")
            db.execute("DELETE FROM oauth_codes WHERE digest=?", (digest(code),))
            return self._issue(db, grant, data["scopes"])

    def refresh(self, client_id, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            return None
        with self.lock, self.base.connect() as db:
            row = db.execute(
                "SELECT * FROM oauth_refresh WHERE digest=? AND expires>?",
                (digest(token), time.time()),
            ).fetchone()
            if not row:
                return None
            grant = self._valid_grant(db, row["grant_id"])
            if not grant or grant["client"] != client_id:
                return None
            result = dict(row)
            result.update(
                subject=grant["subject"],
                resource=grant["resource"],
                client_id=client_id,
            )
            return result

    def exchange_refresh(self, client_id, token, scopes):
        # A replay revokes the family, and that revocation must commit even
        # though the caller receives invalid_grant afterwards.
        result = None
        with self.lock, self.base.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM oauth_refresh WHERE digest=? AND expires>?",
                (digest(token), time.time()),
            ).fetchone()
            grant = self._valid_grant(db, row["grant_id"]) if row else None
            if grant and grant["client"] == client_id:
                if row["used"]:
                    db.execute(
                        "UPDATE oauth_grants SET enabled=0 WHERE id=?", (grant["id"],)
                    )
                else:
                    scopes = checked_scopes(scopes)
                    if not set(scopes) <= set(json.loads(row["scopes"])):
                        raise OAuthFailure("invalid_scope")
                    db.execute(
                        "UPDATE oauth_refresh SET used=1 WHERE digest=?",
                        (digest(token),),
                    )
                    result = self._issue(db, grant, scopes)
        if result is None:
            raise OAuthFailure("invalid_grant")
        return result

    def access(self, token=None, identifier=None):
        with self.lock, self.base.connect() as db:
            if token is not None:
                if not isinstance(token, str) or not 20 <= len(token) <= 200:
                    return None
                row = db.execute(
                    "SELECT * FROM oauth_access WHERE digest=? AND expires>?",
                    (digest(token), time.time()),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT * FROM oauth_access WHERE id=? AND expires>?",
                    (identifier, time.time()),
                ).fetchone()
            grant = self._valid_grant(db, row["grant_id"]) if row else None
            if not grant:
                return None
            return dict(
                id="oauth:" + row["id"],
                client_id=grant["client"],
                subject=grant["subject"],
                resource=grant["resource"],
                permissions=sorted(
                    set(json.loads(row["scopes"])) & set(json.loads(grant["scopes"]))
                ),
                expires_at=row["expires"],
                grant_id=grant["id"],
            )

    def revoke(self, grant_id):
        with self.lock, self.base.connect() as db:
            db.execute("UPDATE oauth_grants SET enabled=0 WHERE id=?", (grant_id,))
            db.execute("DELETE FROM oauth_reauthorize WHERE grant_id=?", (grant_id,))

    def delete_grant(self, grant_id):
        """Remove one consent and token family without deleting its client."""
        if not isinstance(grant_id, str) or not re.fullmatch(r"[a-f0-9]{24}", grant_id):
            raise OAuthFailure("invalid_grant")
        with self.lock, self.base.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            grant = db.execute("SELECT client FROM oauth_grants WHERE id=?", (grant_id,)).fetchone()
            deleted = db.execute("DELETE FROM oauth_grants WHERE id=?", (grant_id,))
            if deleted.rowcount != 1:
                raise OAuthFailure("invalid_grant")
            for table in ("oauth_access", "oauth_refresh", "oauth_reauthorize"):
                db.execute("DELETE FROM " + table + " WHERE grant_id=?", (grant_id,))
            if not db.execute("SELECT 1 FROM oauth_grants WHERE client=? LIMIT 1", (grant["client"],)).fetchone():
                # Start the existing one-day unused-registration grace period.
                db.execute("UPDATE oauth_clients SET created=? WHERE id=?", (time.time(), grant["client"]))
            # Unused short-lived codes recheck the grant on exchange. Pending
            # authorizations for this client still require a new explicit consent.

    def delete_client(self, client_id):
        with self.lock, self.base.connect() as db:
            db.execute("DELETE FROM oauth_clients WHERE id=?", (client_id,))
            db.execute("DELETE FROM oauth_grants WHERE client=?", (client_id,))
            db.execute("DELETE FROM oauth_reauthorize WHERE client=?", (client_id,))
            # Pending requests and codes also check the client when used.
            self._prune(db)

    def clients(self):
        with self.lock, self.base.connect() as db:
            self._prune(db)
            rows = db.execute(
                "SELECT id,data FROM oauth_clients ORDER BY created DESC LIMIT 100"
            ).fetchall()
        return [
            dict(
                id=r["id"],
                name=json.loads(r["data"]).get("client_name") or "OAuth client",
            )
            for r in rows
        ]

    def grants(self):
        with self.lock, self.base.connect() as db:
            self._prune(db)
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT g.id,g.client,g.subject,g.scopes,g.expires,g.enabled,r.scopes AS requested_scopes "
                    "FROM oauth_grants g LEFT JOIN oauth_reauthorize r ON r.grant_id=g.id "
                    "ORDER BY g.expires DESC LIMIT 100"
                )
            ]
        for row in rows:
            row["scopes"] = json.loads(row["scopes"])
            row["requested_scopes"] = json.loads(row["requested_scopes"]) if row["requested_scopes"] else None
            row["name"] = (self.client(row["client"]) or {}).get(
                "client_name"
            ) or "OAuth client"
        return rows
