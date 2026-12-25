import importlib.util
from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from test_mcp_server import load, security, HAVE_MCP

if not HAVE_MCP:
    raise unittest.SkipTest("Install the MCP plugin requirements")
ROOT = Path(tempfile.gettempdir())
oauth = load("oauth_store")


class OAuthStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.owner = "credential-state-v1"
        self.base = security.Store(str(Path(self.temp.name) / "mcp.sqlite3"))
        self.store = oauth.OAuthStore(
            self.base,
            "https://controller.example/mcp",
            lambda subject: self.owner if subject == "admin" else None,
        )
        self.client = {
            "client_id": "registered-client-12345",
            "client_name": "ChatGPT test",
            "redirect_uris": ["https://chatgpt.example/callback"],
            "token_endpoint_auth_method": "none",
            "scope": "read control configure",
        }
        self.store.register(self.client)

    def request(self, **changes):
        data = dict(
            scopes=["read"],
            resource=self.store.resource,
            code_challenge="a" * 43,
            redirect_uri=self.client["redirect_uris"][0],
            redirect_uri_provided_explicitly=True,
            state="client-state",
        )
        data.update(changes)
        return self.store.begin(self.client, data)

    def grant(self, scopes=None):
        identifier = self.request(scopes=scopes or ["read"])
        pending, code = self.store.approve(
            identifier, "admin", scopes or ["read"], True
        )
        return code

    def test_code_is_single_use_and_secrets_are_hashed(self):
        code = self.grant()
        token = self.store.exchange_code(self.client["client_id"], code)
        self.assertEqual(
            self.store.access(token["access_token"])["permissions"], ["read"]
        )
        with self.assertRaises(oauth.OAuthFailure):
            self.store.exchange_code(self.client["client_id"], code)
        raw = Path(self.base.path).read_bytes()
        for secret in (code, token["access_token"], token["refresh_token"]):
            self.assertNotIn(secret.encode(), raw)

    def test_owner_change_invalidates_access_and_refresh(self):
        token = self.store.exchange_code(self.client["client_id"], self.grant())
        self.owner = "credential-state-v2"
        self.assertIsNone(self.store.access(token["access_token"]))
        self.assertIsNone(
            self.store.refresh(self.client["client_id"], token["refresh_token"])
        )

    def test_refresh_rotation_and_replay_revoke_the_grant(self):
        first = self.store.exchange_code(self.client["client_id"], self.grant())
        second = self.store.exchange_refresh(
            self.client["client_id"], first["refresh_token"], ["read"]
        )
        self.assertIsNone(self.store.access(first["access_token"]))
        self.assertIsNotNone(self.store.access(second["access_token"]))
        with self.assertRaises(oauth.OAuthFailure):
            self.store.exchange_refresh(
                self.client["client_id"], first["refresh_token"], ["read"]
            )
        self.assertIsNone(self.store.access(second["access_token"]))

    def test_requested_and_granted_scopes_are_independent(self):
        identifier = self.request(scopes=["read", "control"])
        _, code = self.store.approve(identifier, "admin", ["read"], True)
        token = self.store.exchange_code(self.client["client_id"], code)
        with self.assertRaises(oauth.OAuthFailure):
            self.store.exchange_refresh(
                self.client["client_id"], token["refresh_token"], ["read", "control"]
            )
        identifier = self.request()
        with self.assertRaises(oauth.OAuthFailure):
            self.store.approve(identifier, "admin", ["control"], True)

    def test_resource_and_redirect_are_bound(self):
        with self.assertRaises(oauth.OAuthFailure):
            self.request(resource="https://other.example/mcp")
        with self.assertRaises(oauth.OAuthFailure):
            self.request(redirect_uri="https://other.example/callback")
        token = self.store.exchange_code(self.client["client_id"], self.grant())
        self.store.resource = "https://other.example/mcp"
        self.assertIsNone(self.store.access(token["access_token"]))

    def test_concurrent_code_exchanges_only_issue_one_token_pair(self):
        code = self.grant()

        def attempt(_):
            try:
                return bool(self.store.exchange_code(self.client["client_id"], code))
            except oauth.OAuthFailure:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), [False, True])

    def test_denial_consumes_pending_request_and_never_issues_code(self):
        identifier = self.request()
        pending, code = self.store.approve(identifier, "admin", [], False)
        self.assertIsNone(code)
        self.assertEqual(pending["state"], "client-state")
        self.assertIsNone(self.store.pending(identifier))
        self.assertFalse(self.store.grants())

    def test_expired_pending_and_tokens_are_rejected(self):
        identifier = self.request()
        with self.base.connect() as db:
            db.execute("UPDATE oauth_pending SET expires=0")
        self.assertIsNone(self.store.pending(identifier))
        token = self.store.exchange_code(self.client["client_id"], self.grant())
        with self.base.connect() as db:
            db.execute("UPDATE oauth_access SET expires=0")
        self.assertIsNone(self.store.access(token["access_token"]))

    def test_revoke_and_restart_preserve_credential_state(self):
        token = self.store.exchange_code(self.client["client_id"], self.grant())
        access = self.store.access(token["access_token"])
        reloaded = oauth.OAuthStore(
            self.base, self.store.resource, lambda subject: self.owner
        )
        self.assertIsNotNone(reloaded.access(token["access_token"]))
        reloaded.revoke(access["grant_id"])
        self.assertIsNone(self.store.access(token["access_token"]))

    def test_permission_edit_requires_new_consent_without_deleting_client(self):
        first = self.store.exchange_code(self.client['client_id'], self.grant())
        old_id = self.store.access(first['access_token'])['grant_id']
        # A long-lived registration must not disappear during grant replacement.
        with self.base.connect() as db:
            db.execute('UPDATE oauth_clients SET created=created-172800 WHERE id=?', (self.client['client_id'],))
        self.assertFalse(self.store.request_permissions(old_id, ['read']))
        self.assertIsNotNone(self.store.access(first['access_token']))
        self.assertTrue(self.store.request_permissions(old_id, ['read', 'control']))
        self.assertIsNone(self.store.access(first['access_token']))
        self.assertIsNone(self.store.refresh(self.client['client_id'], first['refresh_token']))
        with self.assertRaises(oauth.OAuthFailure):
            self.store.exchange_refresh(self.client['client_id'], first['refresh_token'], ['read', 'control'])
        self.assertEqual(self.store.grants()[0]['requested_scopes'], ['control', 'read'])
        self.assertEqual(self.store.clients()[0]['id'], self.client['client_id'])
        # A reconnect that requests only read cannot silently complete a scope upgrade.
        incomplete = self.request()
        self.assertEqual(self.store.consent_options(self.store.pending(incomplete), 'admin')['missing'], ['control'])
        with self.assertRaises(oauth.OAuthFailure):
            self.store.approve(incomplete, 'admin', ['read'], True)
        # The next consent is capped at the administrator's selection, even if a
        # client asks for every advertised scope or submits a forged checkbox.
        pending = self.request(scopes=['read', 'control', 'configure'])
        choices = self.store.consent_options(self.store.pending(pending), 'admin')
        self.assertEqual(choices, dict(scopes=['control', 'read'], selected=['control', 'read'], missing=[], reauthorize=True))
        with self.assertRaises(oauth.OAuthFailure):
            self.store.approve(pending, 'admin', ['read', 'control', 'configure'], True)
        _, code = self.store.approve(pending, 'admin', ['read', 'control'], True)
        current = self.store.exchange_code(self.client['client_id'], code)
        self.assertEqual(set(current['scope'].split()), {'read', 'control'})
        self.assertIsNone(self.store.access(first['access_token']))
        self.assertNotEqual(self.store.access(current['access_token'])['grant_id'], old_id)
        self.assertIsNone(self.store.grants()[0]['requested_scopes'])
        self.assertEqual(len(self.store.clients()), 1)

    def test_delete_one_connection_preserves_other_grants_client_and_fixed_tokens(self):
        self.base.create('Untouched fixed client', ['read'])
        fixed_before = self.base.clients()
        survivor = self.store.exchange_code(self.client['client_id'], self.grant(['read', 'control']))
        survivor_id = self.store.access(survivor['access_token'])['grant_id']
        for state in ('enabled', 'revoked', 'reauthorizing'):
            with self.subTest(state=state):
                target = self.store.exchange_code(self.client['client_id'], self.grant())
                target_id = self.store.access(target['access_token'])['grant_id']
                if state == 'revoked':
                    self.store.revoke(target_id)
                elif state == 'reauthorizing':
                    self.store.request_permissions(target_id, ['read', 'control'])
                self.store.delete_grant(target_id)
                self.assertNotIn(target_id, [g['id'] for g in self.store.grants()])
                self.assertIsNone(self.store.access(target['access_token']))
                self.assertIsNone(self.store.refresh(self.client['client_id'], target['refresh_token']))
                with self.assertRaises(oauth.OAuthFailure):
                    self.store.exchange_refresh(self.client['client_id'], target['refresh_token'], ['read'])
                with self.base.connect() as db:
                    for table in ('oauth_access', 'oauth_refresh', 'oauth_reauthorize'):
                        self.assertEqual(db.execute('SELECT count(*) FROM ' + table + ' WHERE grant_id=?', (target_id,)).fetchone()[0], 0)
                self.assertEqual(self.store.access(survivor['access_token'])['grant_id'], survivor_id)
                self.assertIsNotNone(self.store.refresh(self.client['client_id'], survivor['refresh_token']))
                self.assertIsNotNone(self.store.client(self.client['client_id']))
                self.assertEqual(self.base.clients(), fixed_before)
        reloaded = oauth.OAuthStore(self.base, self.store.resource, lambda subject: self.owner)
        self.assertEqual([g['id'] for g in reloaded.grants()], [survivor_id])

    def test_deleted_connection_code_cannot_exchange_and_unused_client_gets_grace(self):
        import time
        code = self.grant()
        grant_id = self.store.code(self.client['client_id'], code)['grant_id']
        with self.base.connect() as db:
            db.execute('UPDATE oauth_clients SET created=? WHERE id=?', (time.time() - 172800, self.client['client_id']))
        self.store.delete_grant(grant_id)
        self.assertEqual(self.store.grants(), [])
        self.assertEqual([c['id'] for c in self.store.clients()], [self.client['client_id']])
        with self.assertRaises(oauth.OAuthFailure):
            self.store.exchange_code(self.client['client_id'], code)
        for invalid in (None, '', "' OR 1=1 --", 'f' * 24):
            with self.subTest(invalid=invalid), self.assertRaises(oauth.OAuthFailure):
                self.store.delete_grant(invalid)
        self.assertIsNotNone(self.store.client(self.client['client_id']))

    def test_delete_connection_rolls_back_if_token_cleanup_fails(self):
        import sqlite3
        pair = self.store.exchange_code(self.client['client_id'], self.grant())
        grant_id = self.store.access(pair['access_token'])['grant_id']
        with self.base.connect() as db:
            db.execute("CREATE TRIGGER reject_refresh_delete BEFORE DELETE ON oauth_refresh BEGIN SELECT RAISE(ABORT, 'test cleanup failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.delete_grant(grant_id)
        self.assertIsNotNone(self.store.access(pair['access_token']))
        self.assertIsNotNone(self.store.refresh(self.client['client_id'], pair['refresh_token']))
        self.assertIn(grant_id, [g['id'] for g in self.store.grants()])


    def test_existing_database_migrates_without_revoking_tokens(self):
        token = self.store.exchange_code(self.client['client_id'], self.grant())
        with self.base.connect() as db:
            db.execute('DROP TABLE oauth_reauthorize')
        reloaded = oauth.OAuthStore(self.base, self.store.resource, lambda subject: self.owner)
        self.assertIsNotNone(reloaded.access(token['access_token']))
        self.assertIsNone(reloaded.grants()[0]['requested_scopes'])

    def test_pending_permission_change_is_persistent_editable_and_cancelable(self):
        token = self.store.exchange_code(self.client['client_id'], self.grant(['read', 'control']))
        grant_id = self.store.access(token['access_token'])['grant_id']
        self.store.request_permissions(grant_id, ['read'])
        reloaded = oauth.OAuthStore(self.base, self.store.resource, lambda subject: self.owner)
        self.assertEqual(reloaded.grants()[0]['requested_scopes'], ['read'])
        self.assertIsNone(reloaded.access(token['access_token']))
        reloaded.request_permissions(grant_id, ['configure'])
        self.assertEqual(reloaded.grants()[0]['requested_scopes'], ['configure'])
        reloaded.revoke(grant_id)
        self.assertIsNone(reloaded.grants()[0]['requested_scopes'])
        self.assertIsNone(reloaded.access(token['access_token']))
        with self.assertRaises(oauth.OAuthFailure):
            reloaded.request_permissions(grant_id, ['read'])

    def test_permission_change_restricted_to_registered_client_and_resource(self):
        token = self.store.exchange_code(self.client['client_id'], self.grant())
        grant_id = self.store.access(token['access_token'])['grant_id']
        self.store.request_permissions(grant_id, ['read', 'control'])
        other = dict(self.client, client_id='different-client-67890')
        self.store.register(other)
        request = dict(client_id=other['client_id'], scopes=['read', 'control'], resource=self.store.resource)
        self.assertEqual(self.store.consent_options(request, 'admin')['selected'], ['read'])
        self.owner = 'changed-owner-state'
        self.assertFalse(self.store.consent_options(dict(request, client_id=self.client['client_id']), 'admin')['reauthorize'])
        with self.assertRaises(oauth.OAuthFailure):
            self.store.request_permissions(grant_id, ['read'])
        self.store.delete_client(self.client['client_id'])
        with self.base.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM oauth_reauthorize').fetchone()[0], 0)


"""OAuth protocol regression tests using the official SDK HTTP handlers."""
import asyncio
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit
import httpx
from test_mcp_server import load, security

provider_module = load("oauth_provider")


class OAuthProtocolTests(unittest.TestCase):
    setUp = OAuthStoreTests.setUp
    request = OAuthStoreTests.request
    grant = OAuthStoreTests.grant

    def run_async(self, function):
        async def run():
            provider = provider_module.Provider(
                self.store, "https://controller.example/plugins/mcp_server/consent"
            )
            app = provider_module.build_oauth_app(provider, ["controller.example"], [])
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="https://controller.example",
            ) as client:
                await function(client, provider)

        asyncio.run(run())

    def test_registration_without_scope_exposes_choices_but_consent_defaults_to_read(self):
        async def run(client, provider):
            registration = await client.post('/register', json=dict(
                client_name='Registration scope regression',
                redirect_uris=['https://chatgpt.example/callback'],
                token_endpoint_auth_method='none',
                grant_types=['authorization_code', 'refresh_token'], response_types=['code']))
            self.assertEqual(registration.status_code, 201, registration.text)
            registered = registration.json()
            self.assertEqual(set(registered['scope'].split()), {'read', 'control', 'configure'})
            self.assertEqual(self.store.grants(), [])
            verifier = 'registration-defaults-' + 'x' * 50
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            params = dict(client_id=registered['client_id'], redirect_uri=registered['redirect_uris'][0],
                          response_type='code', scope=registered['scope'], state='client-state',
                          resource=self.store.resource, code_challenge=challenge, code_challenge_method='S256')
            for approved in (['read'], ['read', 'control']):
                response = await client.get('/authorize', params=params)
                self.assertEqual(response.status_code, 302, response.text)
                identifier = parse_qs(urlsplit(response.headers['location']).query)['request'][0]
                choices = self.store.consent_options(self.store.pending(identifier), 'admin')
                self.assertEqual(set(choices['scopes']), {'read', 'control', 'configure'})
                self.assertEqual(choices['selected'], ['read'])
                _, code = self.store.approve(identifier, 'admin', approved, True)
                response = await client.post('/token', data=dict(grant_type='authorization_code',
                    client_id=registered['client_id'], code=code, redirect_uri=params['redirect_uri'],
                    code_verifier=verifier, resource=self.store.resource))
                self.assertEqual(response.status_code, 200, response.text)
                token = response.json()
                self.assertEqual(set(token['scope'].split()), set(approved))
                self.assertEqual(set(self.store.access(token['access_token'])['permissions']), set(approved))
        self.run_async(run)

    def test_explicit_read_registration_and_authorization_stay_read_only(self):
        async def run(client, provider):
            response = await client.post('/register', json=dict(client_name='Explicit read client',
                redirect_uris=['https://chatgpt.example/callback'], token_endpoint_auth_method='none',
                grant_types=['authorization_code', 'refresh_token'], response_types=['code'], scope='read'))
            self.assertEqual(response.status_code, 201, response.text)
            registered = response.json()
            self.assertEqual(registered['scope'], 'read')
            params = dict(client_id=registered['client_id'], redirect_uri=registered['redirect_uris'][0],
                          response_type='code', scope='read', state='client-state', resource=self.store.resource,
                          code_challenge='a' * 43, code_challenge_method='S256')
            response = await client.get('/authorize', params=params)
            self.assertEqual(response.status_code, 302, response.text)
            identifier = parse_qs(urlsplit(response.headers['location']).query)['request'][0]
            self.assertEqual(self.store.consent_options(self.store.pending(identifier), 'admin')['scopes'], ['read'])
            with self.assertRaises(oauth.OAuthFailure):
                self.store.approve(identifier, 'admin', ['read', 'control'], True)
            response = await client.get('/authorize', params=dict(params, scope='read control'))
            self.assertEqual(parse_qs(urlsplit(response.headers['location']).query)['error'], ['invalid_scope'])
            self.assertEqual(self.store.grants(), [])
        self.run_async(run)


    def test_registration_pkce_resource_redirect_and_refresh_protocol(self):
        async def run(client, provider):
            metadata = (
                await client.get("/.well-known/oauth-authorization-server")
            ).json()
            self.assertEqual(metadata["issuer"], provider.issuer)
            self.assertEqual(metadata["code_challenge_methods_supported"], ["S256"])
            response = await client.post(
                "/register",
                json=dict(
                    client_name="ChatGPT",
                    redirect_uris=["https://chatgpt.example/callback"],
                    token_endpoint_auth_method="none",
                    grant_types=["authorization_code", "refresh_token"],
                    response_types=["code"],
                    scope="read control",
                ),
            )
            self.assertEqual(response.status_code, 201, response.text)
            registered = response.json()
            verifier = "test-verifier-" + "x" * 50
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .decode()
                .rstrip("=")
            )
            params = dict(
                client_id=registered["client_id"],
                redirect_uri="https://chatgpt.example/callback",
                response_type="code",
                scope="read control",
                state="client-state",
                resource=self.store.resource,
                code_challenge=challenge,
                code_challenge_method="S256",
            )
            response = await client.get("/authorize", params=params)
            self.assertEqual(response.status_code, 302, response.text)
            identifier = parse_qs(urlsplit(response.headers["location"]).query)[
                "request"
            ][0]
            request, code = self.store.approve(identifier, "admin", ["read"], True)
            form = dict(
                grant_type="authorization_code",
                client_id=registered["client_id"],
                code=code,
                redirect_uri=params["redirect_uri"],
                code_verifier=verifier,
                resource=self.store.resource,
            )
            for changes in (
                dict(resource="https://other.example/mcp"),
                dict(code_verifier="x" * 55),
                dict(redirect_uri="https://other.example/callback"),
            ):
                response = await client.post("/token", data=dict(form, **changes))
                self.assertGreaterEqual(response.status_code, 400, response.text)
            response = await client.post("/token", data=form)
            self.assertEqual(response.status_code, 200, response.text)
            first = response.json()
            self.assertEqual(first["scope"], "read")
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertEqual((await client.post("/token", data=form)).status_code, 400)
            refresh = dict(
                grant_type="refresh_token",
                client_id=registered["client_id"],
                refresh_token=first["refresh_token"],
                resource=self.store.resource,
            )
            response = await client.post("/token", data=refresh)
            self.assertEqual(response.status_code, 200, response.text)
            second = response.json()
            self.assertNotEqual(first["refresh_token"], second["refresh_token"])
            self.assertEqual(
                (await client.post("/token", data=refresh)).status_code, 400
            )
            self.assertIsNone(self.store.access(second["access_token"]))

        self.run_async(run)

    def test_existing_read_registration_can_reauthorize_with_new_scopes(self):
        async def run(client, provider):
            response = await client.post('/register', json=dict(
                client_name='ChatGPT', redirect_uris=['https://chatgpt.example/callback'],
                token_endpoint_auth_method='none', grant_types=['authorization_code', 'refresh_token'],
                response_types=['code'], scope='read'))
            self.assertEqual(response.status_code, 201, response.text)
            registered = response.json()
            identifier = registered['client_id']
            verifier = 'test-verifier-' + 'x' * 50
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            params = dict(client_id=identifier, redirect_uri='https://chatgpt.example/callback',
                          response_type='code', scope='read', state='client-state',
                          resource=self.store.resource, code_challenge=challenge, code_challenge_method='S256')
            response = await client.get('/authorize', params=params)
            self.assertEqual(response.status_code, 302, response.text)
            pending = parse_qs(urlsplit(response.headers['location']).query)['request'][0]
            _, code = self.store.approve(pending, 'admin', ['read'], True)
            form = dict(grant_type='authorization_code', client_id=identifier, code=code,
                        redirect_uri=params['redirect_uri'], code_verifier=verifier, resource=self.store.resource)
            response = await client.post('/token', data=form)
            self.assertEqual(response.status_code, 200, response.text)
            original = response.json()
            grant = self.store.access(original['access_token'])['grant_id']
            self.store.request_permissions(grant, ['read', 'control'])
            self.assertIsNone(self.store.access(original['access_token']))
            # The same client ID registered with read only can now request all
            # advertised scopes, while the actual grant is still consent-capped.
            response = await client.get('/authorize', params=dict(params, scope='read control configure'))
            self.assertEqual(response.status_code, 302, response.text)
            pending = parse_qs(urlsplit(response.headers['location']).query)['request'][0]
            _, code = self.store.approve(pending, 'admin', ['read', 'control'], True)
            response = await client.post('/token', data=dict(form, code=code))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(set(response.json()['scope'].split()), {'read', 'control'})
            self.assertEqual(len([c for c in self.store.clients() if c['id'] == identifier]), 1)
        self.run_async(run)

    def test_metadata_callback_and_public_endpoint_guards(self):
        async def run(client, provider):
            self.assertEqual(
                (await client.get("/resource-metadata")).json()["resource"],
                self.store.resource,
            )
            self.assertEqual(set((await client.get('/resource-metadata')).json()['scopes_supported']),
                             {'read', 'control', 'configure'})
            self.assertEqual(
                (
                    await client.get(
                        "/resource-metadata", headers={"Host": "evil.example"}
                    )
                ).status_code,
                421,
            )
            self.assertEqual(
                (
                    await client.post(
                        "/register", headers={"Origin": "https://evil.example"}, json={}
                    )
                ).status_code,
                403,
            )
            self.assertEqual(
                (await client.post("/register", content=b"x" * 65537)).status_code, 413
            )
            self.assertEqual(
                (
                    await client.post(
                        "/token",
                        content="resource=x&resource=x",
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                    )
                ).status_code,
                400,
            )
            response = await client.options(
                "/token",
                headers={
                    "Origin": "https://controller.example",
                    "Access-Control-Request-Method": "POST",
                },
            )
            # Unlisted browser origins fail closed, even on CORS preflight.
            self.assertEqual(response.status_code, 403)
            callback = provider_module.callback_url(
                "https://chatgpt.example/callback?original=1",
                provider.issuer,
                code="example",
                state="state",
            )
            query = parse_qs(urlsplit(callback).query)
            self.assertEqual(query["iss"], [provider.issuer])
            self.assertEqual(query["state"], ["state"])

        self.run_async(run)

    def test_legacy_and_oauth_permissions_are_rechecked(self):
        cid = self.base.create("Codex")
        static = self.base.clients(True)[0]["token"]
        pair = self.store.exchange_code(self.client["client_id"], self.grant())
        combined = provider_module.CombinedAuthStore(self.base, self.store)
        oauth_client = combined.authenticate(pair["access_token"])
        self.assertTrue(combined.authorize(oauth_client["id"], "read"))
        self.assertFalse(combined.authorize(oauth_client["id"], "control"))
        self.assertTrue(combined.authorize(combined.authenticate(static)["id"], "read"))
        self.store.revoke(oauth_client["grant_id"])
        self.assertFalse(combined.authorize(oauth_client["id"], "read"))
        self.assertTrue(combined.authorize(cid, "read"))

    def test_confidential_client_basic_auth_without_body_client_id(self):
        async def run(client, provider):
            response = await client.post(
                "/register",
                json=dict(
                    client_name="Basic test",
                    redirect_uris=["https://chatgpt.example/callback"],
                    token_endpoint_auth_method="client_secret_basic",
                    grant_types=["authorization_code", "refresh_token"],
                    response_types=["code"],
                    scope="read",
                ),
            )
            self.assertEqual(response.status_code, 201, response.text)
            registered = response.json()
            pending = self.store.begin(
                registered,
                dict(
                    resource=self.store.resource,
                    scopes=["read"],
                    code_challenge="a" * 43,
                    redirect_uri=registered["redirect_uris"][0],
                    redirect_uri_provided_explicitly=True,
                ),
            )
            _, code = self.store.approve(pending, "admin", ["read"], True)
            pair = self.store.exchange_code(registered["client_id"], code)
            response = await client.post(
                "/token",
                data=dict(
                    grant_type="refresh_token",
                    refresh_token=pair["refresh_token"],
                    resource=self.store.resource,
                ),
                auth=(registered["client_id"], registered["client_secret"]),
            )
            self.assertEqual(response.status_code, 200, response.text)
            response = await client.post(
                "/revoke",
                data=dict(token=response.json()["refresh_token"]),
                auth=(registered["client_id"], registered["client_secret"]),
            )
            self.assertEqual(response.status_code, 200, response.text)

        self.run_async(run)

    def test_revocation_endpoint_revokes_both_tokens(self):
        async def run(client, provider):
            pair = self.store.exchange_code(self.client["client_id"], self.grant())
            response = await client.post(
                "/revoke",
                data=dict(
                    client_id=self.client["client_id"], token=pair["refresh_token"]
                ),
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNone(self.store.access(pair["access_token"]))

        self.run_async(run)


import test_mcp_server as mcp_tests
from test_mcp_server import Runtime, transport, registry, HAVE_MCP
import time
import unittest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@unittest.skipUnless(HAVE_MCP, "Install MCP dependencies")
class OAuthMCPHttpTests(unittest.TestCase):
    setUp = mcp_tests.HttpTests.setUp
    tearDown = mcp_tests.HttpTests.tearDown

    def test_oauth_http_mount_discovery_and_legacy_coexistence(self):
        self.worker.stop()
        oauth = load("oauth_store").OAuthStore(
            self.store, "https://controller.example/mcp", lambda user: "owner-state"
        )
        provider = provider_module.Provider(
            oauth, "https://controller.example/mcp_authorize"
        )
        registered = dict(
            client_id="http-integration-client",
            client_name="SDK HTTP test",
            redirect_uris=["https://chatgpt.example/callback"],
            token_endpoint_auth_method="none",
        )
        oauth.register(registered)
        pending = oauth.begin(
            registered,
            dict(
                resource=oauth.resource,
                scopes=["read"],
                code_challenge="a" * 43,
                redirect_uri=registered["redirect_uris"][0],
                redirect_uri_provided_explicitly=True,
            ),
        )
        _, code = oauth.approve(pending, "admin", ["read"], True)
        pair = oauth.exchange_code(registered["client_id"], code)
        self.states = []
        self.worker = transport.Worker(
            Runtime(),
            lambda: transport.build_app(
                self.store,
                self.tools,
                ["127.0.0.1:%s" % self.port],
                [],
                "1.1.0",
                oauth=provider,
            ),
            "127.0.0.1",
            self.port,
            self.states.append,
        )
        deadline = time.monotonic() + 10
        while "running" not in self.states and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIn("running", self.states)
        with httpx.Client(timeout=5) as client:
            response = client.post(self.url, json={})
            self.assertEqual(response.status_code, 401)
            self.assertIn(
                provider.issuer + "/resource-metadata",
                response.headers["www-authenticate"],
            )
            self.assertNotIn('scope="read"', response.headers['www-authenticate'])
            response = client.get(self.url + "/oauth/resource-metadata")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["resource"], oauth.resource)

        async def run():
            for token in (pair["access_token"], self.token):
                async with httpx.AsyncClient(
                    headers={"Authorization": "Bearer " + token}
                ) as client:
                    async with streamable_http_client(self.url, http_client=client) as (
                        read,
                        write,
                        _,
                    ):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            self.assertIn(
                                "ospy__status",
                                [t.name for t in (await session.list_tools()).tools],
                            )
                            self.assertNotIn(
                                "ospy__change",
                                [t.name for t in (await session.list_tools()).tools],
                            )
                            self.assertFalse(
                                (await session.call_tool("ospy__status", {})).isError
                            )
                            self.assertTrue(
                                (
                                    await session.call_tool(
                                        "ospy__change", {"number": 3}
                                    )
                                ).isError
                            )

        asyncio.run(run())
        oauth.revoke(oauth.access(pair["access_token"])["grant_id"])
        with httpx.Client(timeout=5) as client:
            self.assertEqual(
                client.post(
                    self.url,
                    headers={"Authorization": "Bearer " + pair["access_token"]},
                    json={},
                ).status_code,
                401,
            )
            self.assertNotEqual(
                client.post(
                    self.url, headers={"Authorization": "Bearer " + self.token}, json={}
                ).status_code,
                401,
            )
        self.assertFalse(self.calls)
        audit = json.dumps(self.store.history())
        for secret in (pair["access_token"], pair["refresh_token"], self.token):
            self.assertNotIn(secret, audit)
