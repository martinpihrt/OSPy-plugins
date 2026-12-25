"""Official MCP SDK OAuth endpoints backed by OSPy administrator consent."""

import asyncio
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from .oauth_store import OAuthFailure


class Provider:
    def __init__(self, store, consent_url):
        self.store, self.consent_url = store, consent_url
        self.issuer = store.resource + "/oauth"

    async def get_client(self, client_id):
        if not isinstance(client_id, str) or len(client_id) > 128:
            return None
        data = await asyncio.to_thread(self.store.client, client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info):
        try:
            await asyncio.to_thread(
                self.store.register,
                client_info.model_dump(mode="json", exclude_none=True),
            )
        except OAuthFailure as error:
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description="Registration could not be accepted.",
            ) from error

    async def authorize(self, client, params):
        try:
            request_id = await asyncio.to_thread(
                self.store.begin,
                client.model_dump(mode="json", exclude_none=True),
                params.model_dump(mode="json"),
            )
        except OAuthFailure as error:
            code = (
                "invalid_scope" if str(error) == "invalid_scope" else "invalid_request"
            )
            raise AuthorizeError(
                error=code,
                error_description="Authorization request could not be accepted.",
            ) from error
        await asyncio.to_thread(
            self.store.base.audit, client.client_id, "oauth_authorize", "requested"
        )
        return self.consent_url + "?" + urlencode({"request": request_id})

    async def load_authorization_code(self, client, authorization_code):
        data = await asyncio.to_thread(
            self.store.code, client.client_id, authorization_code
        )
        if not data:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=data["scopes"],
            expires_at=data["expires_at"],
            client_id=client.client_id,
            code_challenge=data["code_challenge"],
            redirect_uri=data["redirect_uri"],
            redirect_uri_provided_explicitly=data["redirect_uri_provided_explicitly"],
            resource=data["resource"],
            subject=data["subject"],
        )

    async def exchange_authorization_code(self, client, authorization_code):
        try:
            return OAuthToken.model_validate(
                await asyncio.to_thread(
                    self.store.exchange_code, client.client_id, authorization_code.code
                )
            )
        except OAuthFailure as error:
            raise TokenError(
                error="invalid_grant",
                error_description="Authorization code is no longer valid.",
            ) from error

    async def load_refresh_token(self, client, refresh_token):
        data = await asyncio.to_thread(
            self.store.refresh, client.client_id, refresh_token
        )
        if not data:
            return None
        import json

        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=json.loads(data["scopes"]),
            expires_at=int(data["expires"]),
            resource=data["resource"],
            subject=data["subject"],
        )

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        try:
            return OAuthToken.model_validate(
                await asyncio.to_thread(
                    self.store.exchange_refresh,
                    client.client_id,
                    refresh_token.token,
                    scopes,
                )
            )
        except OAuthFailure as error:
            raise TokenError(
                error="invalid_grant",
                error_description="Refresh token is no longer valid.",
            ) from error

    async def load_access_token(self, token):
        data = await asyncio.to_thread(self.store.access, token=token)
        if not data:
            return None
        return AccessToken(
            token=token,
            client_id=data["client_id"],
            scopes=data["permissions"],
            expires_at=int(data["expires_at"]),
            resource=data["resource"],
            subject=data["subject"],
        )

    async def revoke_token(self, token):
        if isinstance(token, AccessToken):
            data = await asyncio.to_thread(self.store.access, token=token.token)
        else:
            data = await asyncio.to_thread(
                self.store.refresh, token.client_id, token.token
            )
        if data:
            await asyncio.to_thread(self.store.revoke, data["grant_id"])
            await asyncio.to_thread(
                self.store.base.audit, token.client_id, "oauth_revoke", "ok"
            )

    def metadata(self):
        return dict(
            issuer=self.issuer,
            authorization_endpoint=self.issuer + "/authorize",
            token_endpoint=self.issuer + "/token",
            registration_endpoint=self.issuer + "/register",
            revocation_endpoint=self.issuer + "/revoke",
            response_types_supported=["code"],
            grant_types_supported=["authorization_code", "refresh_token"],
            scopes_supported=["read", "control", "configure"],
            token_endpoint_auth_methods_supported=[
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            revocation_endpoint_auth_methods_supported=[
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            code_challenge_methods_supported=["S256"],
            authorization_response_iss_parameter_supported=True,
        )

    def resource_metadata(self):
        return dict(
            resource=self.store.resource,
            authorization_servers=[self.issuer],
            scopes_supported=["read", "control", "configure"],
            bearer_methods_supported=["header"],
        )


def callback_url(uri, issuer, **params):
    parsed = urlsplit(uri)
    query = parse_qsl(parsed.query, keep_blank_values=True)
    query.extend((k, v) for k, v in dict(params, iss=issuer).items() if v is not None)
    return urlunsplit(parsed._replace(query=urlencode(query)))


def build_oauth_app(provider, hosts, origins):
    from pydantic import AnyHttpUrl
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route
    from starlette.middleware.cors import CORSMiddleware
    from mcp.server.auth.handlers.authorize import AuthorizationHandler
    from mcp.server.auth.handlers.token import TokenHandler
    from mcp.server.auth.middleware.client_auth import (
        ClientAuthenticator as SDKClientAuthenticator,
        AuthenticationError,
    )
    from mcp.server.auth.routes import create_auth_routes
    from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
    from mcp.server.transport_security import (
        RequestBodyLimitMiddleware,
        TransportSecurityMiddleware,
        TransportSecuritySettings,
    )

    class ClientAuthenticator(SDKClientAuthenticator):
        async def authenticate_request(self, request):
            # SDK 1.30 requires client_id in the form even with HTTP Basic.
            # Supply it from Basic only when absent; the SDK then verifies the
            # exact id, registered method, secret and expiry as usual.
            import base64
            from urllib.parse import unquote
            from starlette.datastructures import FormData

            form = await request.form()
            header = request.headers.get("Authorization", "")
            if not form.get("client_id") and header.startswith("Basic "):
                try:
                    decoded = base64.b64decode(header[6:], validate=True).decode(
                        "utf-8"
                    )
                    identifier, secret = decoded.split(":", 1)
                    request._form = FormData(
                        list(form.multi_items()) + [("client_id", unquote(identifier))]
                    )
                except (ValueError, UnicodeError):
                    raise AuthenticationError("Invalid Basic authentication") from None
            return await super().authenticate_request(request)

    security = TransportSecurityMiddleware(
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=origins,
        )
    )
    routes = create_auth_routes(
        provider,
        AnyHttpUrl(provider.issuer),
        client_registration_options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=["read", "control", "configure"],
            # Registration lists client capabilities, not granted token rights.
            # Consent still defaults to read and caps every issued token.
            default_scopes=["read", "control", "configure"],
        ),
        revocation_options=RevocationOptions(enabled=True),
    )
    auth_handler = AuthorizationHandler(provider)
    token_handler = TokenHandler(provider, ClientAuthenticator(provider))

    async def metadata(request):
        return JSONResponse(provider.metadata(), headers={"Cache-Control": "no-store"})

    async def resource_metadata(request):
        return JSONResponse(
            provider.resource_metadata(), headers={"Cache-Control": "no-store"}
        )

    async def authorize(request):
        params = (
            request.query_params if request.method == "GET" else await request.form()
        )
        if any(len(params.getlist(k)) != 1 for k in params):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        if (
            params.get("resource") != provider.store.resource
            or params.get("code_challenge_method") != "S256"
        ):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        response = await auth_handler.handle(request)
        location = response.headers.get("location")
        if location and any(
            k == "error" for k, v in parse_qsl(urlsplit(location).query)
        ):
            response.headers["location"] = callback_url(location, provider.issuer)
        return response

    async def token(request):
        params = await request.form()
        if (
            any(len(params.getlist(k)) != 1 for k in params)
            or params.get("resource") != provider.store.resource
            or (
                params.get("grant_type") == "authorization_code"
                and not re.fullmatch(
                    r"[A-Za-z0-9._~-]{43,128}", str(params.get("code_verifier", ""))
                )
            )
        ):
            return JSONResponse(
                {"error": "invalid_request"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        return await token_handler.handle(request)

    async def revoke(request):
        params = await request.form()
        if (
            any(len(params.getlist(k)) != 1 for k in params)
            or not isinstance(params.get("token"), str)
            or not 20 <= len(params["token"]) <= 200
        ):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        try:
            client = await ClientAuthenticator(provider).authenticate_request(request)
        except AuthenticationError:
            return JSONResponse({"error": "unauthorized_client"}, status_code=401)
        # SDK 1.30's RevocationRequest requires client_secret even for public
        # clients. Keep SDK client authentication and standard RFC 7009 semantics.
        found = await provider.load_refresh_token(client, params["token"])
        if found is None:
            found = await provider.load_access_token(params["token"])
        if found is not None and found.client_id == client.client_id:
            await provider.revoke_token(found)
        return Response(status_code=200)

    # Keep SDK registration/client authentication/revocation, strengthen resource
    # binding, duplicate-field validation and issuer identification at the edges.
    for i, route in enumerate(routes):
        if route.path == "/.well-known/oauth-authorization-server":
            routes[i] = Route(route.path, metadata, methods=["GET"])
        elif route.path == "/authorize":
            routes[i] = Route(route.path, authorize, methods=["GET", "POST"])
        elif route.path == "/token":
            routes[i] = Route(route.path, token, methods=["POST"])
        elif route.path == "/revoke":
            routes[i] = Route(route.path, revoke, methods=["POST"])
    routes.append(Route("/resource-metadata", resource_metadata, methods=["GET"]))
    app = CORSMiddleware(
        Starlette(routes=routes),
        allow_origins=["*"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "MCP-Protocol-Version"],
    )

    class Guard:
        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                return await app(scope, receive, send)
            request = Request(scope, receive)
            error = await security.validate_request(request, is_post=False)
            if error:
                return await error(scope, receive, send)

            async def no_cache(message):
                if message["type"] == "http.response.start":
                    message.setdefault("headers", []).extend(
                        [
                            (b"cache-control", b"no-store"),
                            (b"referrer-policy", b"no-referrer"),
                        ]
                    )
                await send(message)

            await app(scope, receive, no_cache)

    return RequestBodyLimitMiddleware(Guard(), 65536)


class CombinedAuthStore:
    def __init__(self, base, oauth):
        self.base, self.oauth = base, oauth

    def authenticate(self, token):
        return self.base.authenticate(token) or self.oauth.access(token=token)

    def authorize(self, identifier, permission):
        if isinstance(identifier, str) and identifier.startswith("oauth:"):
            access = self.oauth.access(identifier=identifier[6:])
            return bool(access and permission in access["permissions"])
        return self.base.authorize(identifier, permission)

    def audit(self, *args):
        return self.base.audit(*args)
