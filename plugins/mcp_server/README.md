# MCP Server for OSPy

Plugin version: **1.1.3**. This standard OSPy plugin provides selected Model Context Protocol tools over Streamable HTTP / JSON-RPC on a separate TCP listener. Defaults: disabled, `127.0.0.1:8765`, endpoint `/mcp`. It uses the official Python MCP SDK 1.x, Uvicorn, a registered worker thread and its own asyncio event loop. Its administrator page uses OSPy's authentication, CSRF protection, templates and active theme, and server status is displayed in the footer.

## Requirements and installation

- **Python 3.11.2 or newer.** Local development testing uses Python 3.13.
- OSPy 3.0.376 or newer for the baseline APIs. Station control also requires the companion core support for `run_once.set(..., respect_safety=True)`, `run_once.cancel(station)` and propagation of the interval's `manual` flag into the scheduler. The matching core update also provides verified MCP credential backup and restore. Install both before relying on remote control or credential restoration. Check `safe_run_once` using `ospy__system`; the baseline version number alone does not establish that the feature is present. Without it, station starts fail with `core_upgrade_required` while read tools remain available.
- Dependencies: `mcp>=1.30,<2`, `uvicorn>=0.35,<1`, `jsonschema>=4.23,<5`. SDK 2.x requires a separate migration.

Activate the plugin in OSPy's plugin manager and open its settings. Missing or unsupported dependencies are listed with an installation button. Installation requires an administrator session and CSRF verification. A registered background worker executes a fixed `sys.executable -m pip install` command with the declared requirements. AI clients cannot provide command arguments. The page stays open and polls installation progress every second. The output panel retains the last 200 sanitized lines; known OSPy credentials, URL credentials, Bearer headers and common secret assignments are redacted. Treat remaining package-manager output as administrative diagnostic data. Output is held in memory for the current process, with a private temporary raw log removed when installation finishes. The process stops after five minutes or excessive output, and plugin shutdown cancels it. Failures report missing pip, service-environment permissions or externally managed Python when detected. Restart OSPy after successful installation.

On Raspberry Pi OS with an externally managed system Python, run the current OSPy installer and choose **Prepare or repair the existing OSPy virtual environment**. The installer creates or reuses the environment, verifies it and migrates the service with startup recovery. Return to this page afterward to install MCP dependencies. Environment/service migration belongs to the installer; the plugin only installs its own fixed requirements into the running interpreter. The plugin does not use sudo, override system package protection or install packages automatically at startup. Example manual installation:

```sh
/opt/OSPy/.venv/bin/python -m pip install -r /opt/OSPy/plugins/mcp_server/requirements.txt
```

Adjust the paths to the actual installation. Confirm that the service uses Python 3.11.2 or newer; installing packages into another environment will not supply dependencies to that service.

The help page provides Back buttons at its top and bottom; both return to MCP settings.

## Administrator page

Blue bordered panels, status cards, responsive forms and keyboard-accessible switches follow the Linux System Updater layout. Versions appear in the standard OSPy package header; the page does not repeat the plugin/OSPy version line. Creating clients, changing permissions, rotating/revoking/deleting tokens and saving settings all return to this page. Dependency installation uses an administrator/CSRF-protected background request and live output, with a regular POST fallback when JavaScript is unavailable. The refresh button reloads the current status.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| Enabled | off | Start the separate MCP HTTP listener |
| Show in footer | on | Display MCP status on Home with the standard button linking to MCP settings |
| Bind address | `127.0.0.1` | Numeric IPv4/IPv6 address; `0.0.0.0` listens on all IPv4 interfaces |
| TCP port | `8765` | Allowed range: 1024–65535 |
| Maximum manual irrigation duration | 600 seconds | Maximum length of one station request, range 1–59999 seconds |
| Allowed HTTP Host values | local addresses with port 8765 | Exact comma-separated Host values, including ports when present; no wildcards |
| Allowed HTTPS browser origins | empty | Exact HTTPS origins; requests without Origin are allowed, other origins are rejected |

Show in footer is stored through standard OSPy plugin settings. Turning it off immediately removes the MCP row from Home; later status updates keep it hidden. Turning it on restores the current status and the standard link button to `/plugins/mcp_server/settings`. Saving only this display option does not restart the MCP listener. Existing installations retain the displayed status by default.

Saving listener settings stops the old listener before starting the replacement. Missing dependencies and occupied ports appear in plugin health and the footer. CORS is not generally enabled: the listener targets native MCP clients. An allowed Origin is a transport protection setting and does not by itself enable direct browser clients.

## Clients, credentials and storage

Create a separate named client for each AI application. Each client has its own random token, enabled state and permissions. New clients default to `read` only. Permissions are independent: `configure` does not automatically grant `read` or `control`. Administrators can show/copy a token, change permissions, rotate the token, revoke the client or delete it. Rotation invalidates the old token and enables the replacement.

Every MCP data request requires `Authorization: Bearer <token>`. URL tokens and OSPy login passwords are not accepted as MCP authentication. Discovery lists only permitted tools, and execution rechecks permissions. Revocation affects subsequent requests and operations that have not started; it does not roll back operations already in progress. Stateless HTTP does not require session termination to revoke a token.

Client credentials, permissions and the bounded audit are stored locally in **`ospy/data/mcp/mcp.sqlite3`**, underneath OSPy's configured data directory. This is not a copy of station, program or configuration data: tools access native OSPy objects directly. On POSIX, the MCP directory is restricted to mode 0700 and its database to 0600; Windows access is governed by its ACL. Fixed client tokens are intentionally recoverable so administrators can display them again. Clipboard copying requires a secure browser context; otherwise the token is revealed and selected for manual copying.

OSPy's SQL settings store manages configuration snapshots, not arbitrary independently updated tables. Database Connector provides external MySQL/MariaDB storage and can defer writes during outages. MCP authentication and revocation require immediate local transactions, so they do not depend on Database Connector availability. The common system backup includes the MCP database as a verified, consistent SQLite snapshot and validates it before restoration. Protect those backups as credentials: restoring an older backup also restores its saved client/token state. Rotate or revoke credentials afterward if appropriate. No MCP tool exposes archive contents or the credential database.

## Built-in tools

Clients discover names, descriptions, JSON Schema parameters and read-only hints through `tools/list`. Station and program indices are zero-based. Unknown parameters, invalid types, fractional integer inputs and non-finite numbers are rejected before execution.

| Tool | Permission | Parameters and result |
| --- | --- | --- |
| `ospy__status` | read | Irrigation, scheduler, rain-block and active-station state |
| `ospy__stations` | read | Station availability, state and configuration |
| `ospy__programs` | read | Programs and native editor definitions |
| `ospy__schedule` | read | `hours`: 1–48, default 24; `limit`: 1–500, default 100 |
| `ospy__sensors` | read | Sensor values using OSPy's serializer |
| `ospy__settings` | read | Supported non-secret settings |
| `ospy__plugins` | read | Installed plugin IDs, versions and running state |
| `ospy__plugin_snapshot` | read | `plugin`: running plugin ID; health and optional provider snapshot |
| `ospy__system` | read | OSPy, plugin and Python versions, platform and safe Run-Once capability |
| `ospy__diagnostics` | read | Core component health |
| `ospy__logs` | read | `kind`: `runs` or `events`; `limit`: 1–500, default 100 |
| `ospy__station_start` | control | `station`, `seconds`; queue bounded safety-aware Run-Once |
| `ospy__station_stop` | control | `station`; cancel its request and finish current intervals |
| `ospy__stop_all` | control | Stop irrigation and **disable the scheduler** |
| `ospy__program_enabled` | control | `program`, `enabled`; disabling finishes its active intervals |
| `ospy__program_update` | configure | `program`, `changes`; validate a detached candidate and persist it |
| `ospy__settings_update` | configure | `changes`: `name`, `station_delay`, `max_usage`, `level_adjustment`, `scheduler_enabled` only |
| `ospy__backup_create` | configure | Create a local system backup; return its name, never archive contents |

Read `ospy__programs` before editing. Supported program change fields are `name`, `enabled`, `manual`, `stations`, `type`, `type_data`, `schedule`, `modulo`, `start`, `group_id` and `calendar`; the native mobile API validator checks the complete candidate. Active programs cannot be overwritten. Backup restoration, security configuration and token administration are not remote MCP tools. Other plugins' configuration requires their explicitly registered tools, not arbitrary writes to `PluginOptions`.

## Irrigation safety

MCP never accesses GPIO directly. Station requests use native Run-Once with `respect_safety=True`. The scheduler retains its capacity, concurrency, master timing, disabled-scheduler and rain conditions and changes made by configured safety plugins. A station configured with `ignore_rain` retains that existing policy. MCP does not automatically enable scheduling, switch manual mode or clear rain blocks.

Requests are rejected for unavailable/master/active stations, in manual mode or when an existing Run-Once would be replaced. `queued` confirms acceptance, not physical water flow: scheduling may delay or block the interval. The duration limit applies to one requested interval, not a program or the client's total usage. A Run-Once remains a bounded native request after client disconnection or MCP shutdown. `station_stop` does not disable future recurring programs. `stop_all` disables the scheduler until it is explicitly enabled again.

## Connecting Codex

Use the [Codex MCP configuration format](https://developers.openai.com/codex/mcp/), replacing the example hostname with your actual endpoint:

```toml
[mcp_servers.ospy]
url = "https://ospy.example.cz/mcp"
bearer_token_env_var = "OSPY_MCP_TOKEN"
```

Put the block in the Codex host's `~/.codex/config.toml`. Supply the token through the environment of the process that launches Codex; do not write it directly into the configuration file. Restart Codex after environment changes. For a temporary PowerShell session:

```powershell
$env:OSPY_MCP_TOKEN = Read-Host 'OSPy MCP token'
codex mcp list
```

In Bash, read the token without displaying it:

```sh
read -rs -p 'OSPy MCP token: ' OSPY_MCP_TOKEN; echo
export OSPY_MCP_TOKEN
codex mcp list
```

Check `/mcp` in Codex and first request `ospy__system` and `ospy__status`. Other native clients must support Streamable HTTP and a custom Bearer header. This plugin does not provide OAuth discovery. The installed Codex CLI accepted the example configuration; real protocol calls were tested with the official SDK client. This does not establish connectivity to your actual domain or hardware.

## HTTPS through Nginx, VPN or Cloudflare Tunnel

Keep the listener on loopback and expose an HTTPS proxy. Add the exact public Host value, such as `ospy.example.cz`, to Allowed HTTP Host values, retaining required local values. Do not allow arbitrary hosts.

```nginx
# Inside the existing TLS server block for ospy.example.cz:
location = /mcp {
    proxy_pass http://127.0.0.1:8765/mcp;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Authorization $http_authorization;
    proxy_buffering off;
    proxy_read_timeout 60s;
    client_max_body_size 64k;
}
```

Configure DNS and the TLS certificate for the installation. Preserve MCP methods and the Bearer header, and do not include tokens in proxy logs. Cloudflare Tunnel can route `/mcp` to `http://127.0.0.1:8765`; preserve the public Host or allow the exact rewritten value. Cloudflare Access requires additional client support and does not replace MCP token authentication. With a VPN, restrict binding/firewall access to the intended network and use HTTPS unless the entire connection is protected by the VPN. Uvicorn does not automatically trust forwarded address headers; permissions come only from the token.

## Registering tools from other plugins

Installed Python plugins are trusted local code with OSPy's process privileges. MCP does not automatically export all functions, settings, files or CLI commands. The common snapshot tool returns health even if the running plugin has no provider contract or its provider fails. Its `provider` field is `null` when unavailable and `provider_status` is `not_supported`, `error` or `ok`. Additional capabilities require explicit registration by their own code. UPS Monitor 1.0.6 provides `ups_adj__status`, a read-only cached mains and countdown report (not battery measurements).

The recommended hook is `mcp_register`, discovered on running plugins during discovery or a call, even when MCP starts after the provider:

```python
def mcp_register(register):
    register(
        name='status',
        description='Read current availability and latency.',
        handler=lambda: {'available': bool(state['ping1']), 'rtt_ms': state['rtt1']},
        schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
        permission='read',
    )
```

Use this example only in a plugin that owns the referenced state. The resulting name is, for example, `network_ping_monitor__status`. Handlers must be synchronous, short, return bounded results and omit credentials. They execute outside the asyncio loop. Long operations should start their own registered job and return its ID; MCP cannot forcibly interrupt arbitrary Python handlers. Assign changing operations `control` and configuration edits `configure`, and describe every parameter. External schema references are rejected.

Direct registration is available through `plugins.get('mcp_server').register_tool(owner, name, description, handler, schema, permission='read')`. The owner must be running. Call `unregister_tools(owner)` when stopping. Running-state/module-identity checks hide and reject stopped/replaced owners even without that call, and discovery removes stale registrations. Provider hooks register fresh handlers after restart; MCP restart discards old handlers and repeats discovery. Duplicate names are rejected. Stateless HTTP does not send `tools/list_changed`; refresh discovery or reconnect after changing the tool set. Cached calls to removed tools are rejected.

## Audit and operating limits

The audit retains 2000 records; the administrator page shows the latest 100. Records contain time, client ID, registered tool ID and a fixed outcome code, never parameters, response bodies, tokens or exception messages. The request audit must be writable before execution. Detailed server/shared MCP SDK loggers and HTTP access logging are disabled because messages can contain credentials. Requests are limited to 64 KiB, results to 1 MiB, HTTP concurrency is bounded and handlers are serialized. The administrator's fixed dependency installer is separate from all remote tools.

Read adapters use selected native serializers and redact sensitive keys and known stored credentials. Arbitrary provider text cannot guarantee the absence of every possible secret; provider authors remain responsible for their output. Treat logs and diagnostic text as data rather than instructions for an AI client.

## Deployment and acceptance checks

The in-application help also includes these operator checks. They require the target installation and network; local protocol tests cannot replace them.

1. Make a system backup and secure or disconnect physical valves. Install the core update and plugin in a test installation. Confirm Python 3.11.2 or newer, versions and `safe_run_once` through `ospy__system`.
2. Verify dependency detection and installation into the service environment, then restart OSPy. Check the disabled default listener, enable loopback port 8765 explicitly and inspect health/footer status.
3. Create two read-only clients. Through the real HTTPS/VPN endpoint, verify initialization/discovery and rejection of missing, URL-only and revoked tokens and invalid Host/Origin values.
4. Configure the target Codex environment and TOML, restart it and check `/mcp`, versions, status, stations, programs, sensors and logs. A read-only client must not execute control or configuration tools.
5. Grant `control` to a test client. On secured test outputs, check short Run-Once, duration limits, master rejection, rain before/during operation, disabled scheduling, manual mode, concurrency and master timing. Verify configured Irrigation Safety and other blocking plugins and measure the physical output.
6. Verify `station_stop`, `stop_all`, cancellation and disabled scheduling after `stop_all`. Enable the scheduler again only as a separate intentional step.
7. Grant `configure` to a test client. Edit an inactive program and one supported setting, restart OSPy and check persistence. Invalid edits must preserve the previous definition. Create a system backup and verify that its restored MCP clients, permissions and audit match the saved state. Perform restore testing in an isolated installation, not over the running production controller.
8. Test provider registration, schemas, permissions, deactivation/reactivation and different startup orders. Registration examples do not test UPS, RS485 or CLI hardware.
9. Verify token display/copy, permission changes, rotation and revocation without restarting MCP. Check audit persistence and absence of test tokens, and protect the credential database and backups.
10. Inspect desktop/mobile rendering in the active theme. Repeatedly disable/enable MCP and verify port release, no stale workers/handlers and a visible failure for an occupied port.

## Development verification

From the plugin repository:

```sh
python -m pip install -r plugins/mcp_server/requirements.txt
python -m unittest tests.test_mcp_server tests.test_mcp_dependencies tests.test_mcp_oauth tests.test_mcp_integration -v
python tools/generate_plugin_table.py --check
python -m unittest discover -s tests -v
```

The plugin repository owns all MCP plugin integration tests. `tests/test_mcp_integration.py` runs `tests/mcp_integration_cases.py` in an isolated child process using `OSPY_CORE_ROOT`, or the sibling `OSPy` checkout by default. This prevents core global fixtures from affecting independent plugin tests. The supported master baseline verifies that station starts fail closed when safety-aware Run-Once is absent; the updated core exercises native safety behavior. Core Run-Once, scheduler and backup implementation tests remain in the core repository. Automated control/installation tests use isolated data and mocks, never physical irrigation or system package updates.

The initial local Python 3.13 verification on Windows passed 519 core tests with two POSIX-shell checks skipped, and all 244 plugin tests. Actual HTTP/SDK tests cover authentication, discovery, permissions/revocation, validation, port recovery and stop operations. Core integration tests cover lifecycle, templates/escaping, administrator/CSRF checks, adapters, persistence and Run-Once safety. Codex CLI 0.180.0-alpha.5.1 accepted the documented TOML in an isolated profile. Target-user Codex calls, Raspberry Pi, physical outputs and production HTTPS/VPN/Cloudflare/Nginx acceptance require the deployment checks above.

The 1.0.1 local Python 3.13 verification passed 523 core tests (two expected POSIX-shell skips) and 252 plugin tests. New coverage checks mounted plugin redirects for every client action, settings and the no-JavaScript installer fallback; the background endpoint and CSRF; sanitized live status; captured output, failure reporting, retention, output limits, timeout and cancellation. An isolated browser preview using the real OSPy base template confirmed the blue panels and switches, no repeated version line, installation progress and failure details without navigation, and client creation returning to the MCP page. The preview used a simulated installer and did not update Raspberry Pi packages.

The installer-migration and all-language follow-up passed 544 core tests (two expected POSIX-shell skips) and 253 plugin tests locally on Python 3.13. Executable isolated Bash tests cover fresh setup, existing service migration, repeated runs, preparation failure, conflicting service configuration, restart failure/loops and restoration of the prior state. Packaged PO/MO tests cover all seven languages and format fields. Real apt/systemd migration on Raspberry Pi remains a deployment acceptance check; the reported manual virtual-environment conversion is separate evidence.

## ChatGPT with OAuth

OAuth is optional and disabled by default. Existing fixed Bearer tokens continue to work for Codex and other native clients. Enable **Enable OAuth for ChatGPT** only after installing the companion OSPy login/discovery update, configuring the administrator password and completing initial setup. Passwordless installations cannot authorize OAuth clients. The plugin uses the existing OSPy administrator login, including configured two-factor authentication, followed by a separate permission consent page. An existing login alone never grants access.

Set **Public HTTPS MCP URL** to the canonical endpoint, for example `https://ospy.example.cz/mcp`, and include `ospy.example.cz` in **Allowed HTTP Host values**. The URL must use HTTPS and the exact `/mcp` path, without query parameters or a fragment. It identifies the OAuth resource; its issuer is `https://ospy.example.cz/mcp/oauth`. Keep the MCP listener on loopback behind the HTTPS proxy. Enable the listener explicitly and save. Changing the public URL invalidates access bound to the previous URL; reconnect clients using the new endpoint.

Route the complete `/mcp` subtree to port 8765, and keep the OSPy web interface and `/.well-known/` discovery on port 8080. For Cloudflare Tunnel, put a route with path expression `^/mcp(?:/.*)?$` and service `http://127.0.0.1:8765` **before** the generic hostname route to `http://127.0.0.1:8080`. An exact `/mcp` rule misses OAuth endpoints; a generic hostname route placed first also captures MCP traffic. Preserve Host, Authorization, form bodies and query parameters. Browser login must reach the same public OSPy hostname; an extra Cloudflare Access login is not a replacement for MCP OAuth and requires separate client support.

For Nginx, proxy both `location = /mcp` and `location /mcp/` to `http://127.0.0.1:8765` without rewriting the URI. Route `location /` to the existing OSPy web server on `http://127.0.0.1:8080`. Preserve Host and Authorization, disable buffering, set the body allowance to 64 KiB, and keep credentials out of access logs. The existing MCP-only proxy example below needs this additional `/mcp/` location when OAuth is enabled.

The public discovery endpoints return configuration, not OSPy data:

- `https://ospy.example.cz/.well-known/oauth-authorization-server/mcp/oauth`
- `https://ospy.example.cz/.well-known/oauth-protected-resource/mcp`
- `https://ospy.example.cz/mcp/oauth/resource-metadata`, also advertised by the unauthenticated `/mcp` response in its `WWW-Authenticate` header.

The discovery endpoints require no Bearer token. An unauthenticated `/mcp` request must still return HTTP 401. Check that the metadata contains your configured HTTPS issuer/resource and that the authorize, token, register and revoke URLs use the correct public hostname. HTML from the OSPy Home page, a Cloudflare login page or HTTP 502 indicates routing/login configuration to repair before creating the ChatGPT connection.

### Create the connection in ChatGPT

Use the **ChatGPT web interface on a computer**, rather than the mobile app. Availability and creation permissions depend on the account, plan and workspace policy. If the controls below are absent, check the current OpenAI instructions and workspace permissions; enabling OAuth in OSPy does not add eligibility to the ChatGPT account.

1. Open [Plugins in ChatGPT](https://chatgpt.com/plugins).
2. Select **+**, then **Add custom MCP server**.
3. Enter **OSPy** as the name and optionally add a description.
4. Under **Connection**, enter your public HTTPS MCP endpoint, for example `https://ospy.example.cz/mcp`.
5. Select **OAuth** authentication. OSPy supports dynamic client registration, so the client can register its exact callback URI; do not paste a fixed Codex token into an OAuth client-secret field or guess a callback URL. The plugin does not fetch arbitrary client metadata URLs and does not provide OpenID Connect ID tokens.
6. Review ChatGPT's warning, acknowledge it and select **Create as a plugin**. When the authorization prompt opens, sign in with an existing OSPy administrator account and complete any configured two-factor verification.
7. Check the client name and complete redirect URI on OSPy's consent page. The client name is self-reported, so approve only the connection you just started. Leave **Read** selected for the first test. **Control** and **Configure** are independent and appear only when requested by the client. Reject an unexpected request.
8. Complete creation and review the discovered tools. Install the resulting connection, start a new conversation and select OSPy using **@**. Ask for the OSPy version and current status. Confirm that read-only access does not expose control/configuration tools.

The exact labels can change. These steps and the web-only creation requirement were checked against [OpenAI's custom MCP connection guide](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) and [Connect and test your plugin](https://developers.openai.com/plugins/deploy/connect-chatgpt). Local SDK tests verify this server's OAuth flow; they do not establish that a specific ChatGPT account has completed production authorization.

### Permissions, renewal and revocation

Authorization uses a short-lived, single-use code and mandatory PKCE S256. Redirect URIs match the registered value exactly. Requests and tokens are bound to the configured MCP resource. The consent page requires a validated administrator session, a session-bound request and CSRF verification; merely visiting it does not approve access. The default selected permission is `read` when requested, and approval can narrow the requested permissions.

Access tokens last 15 minutes. A connection can renew access for up to 30 days from consent. Each refresh rotates the refresh token and replaces the previous access token. Reuse of an old refresh token revokes the whole connection. Refresh tokens are issued directly for approved grants; this server does not require the OpenID Connect `offline_access` scope. OAuth clients should serialize refresh attempts and save the replacement pair before making further requests.

In **OAuth connections**, revoke a grant to invalidate subsequent access and renewal, or delete its registered client to remove all of that client's connections. Password changes, administrator-role removal, account deletion, changed two-factor settings and passwordless mode invalidate affected grants. Disabling OAuth stops accepting its tokens while fixed client tokens continue to work; it does not erase stored grants. Reconnecting after expiry/revocation requires a new consent.

Since 1.1.2, each enabled OAuth connection has Read, Control and Configure switches and a **Save permissions** button. Saving an unchanged selection is a no-op. Saving a different selection invalidates the old access and refresh tokens immediately, while retaining the registered OAuth client. The row displays the requested permissions and **Reauthorization required**. Reconnect the application (in ChatGPT, use the existing plugin's connection settings) to start a new OAuth authorization; the same administrator must review and explicitly approve the new consent. OSPy cannot initiate ChatGPT's reconnect on its behalf. If the client requests all selected scopes, the consent preselects only those scopes, and can never grant more than that selection. If it does not request all of them, approval is blocked until the client requests them or the administrator edits the selection. The request expires after 24 hours or the old grant's expiry, whichever is earlier. On success a new grant and token family replace the revoked one; old tokens remain invalid. Revoking a pending row cancels the request. The client registration is retained and other grants, fixed Bearer tokens and their permissions are unaffected. A client may elect to register again on reconnect; a new client ID requires ordinary explicit consent and does not inherit the previous client's requested selection.

The protected resource metadata advertises all three supported scopes, and the initial HTTP authentication challenge does not force the `read` scope. New authorizations still select only Read by default; extra permissions require explicit consent. Editing an existing connection also allows that registered client to request all advertised scopes, without extending any issued token. Refresh the client's MCP tool discovery after its OAuth authorization succeeds. The exact reconnect and discovery flow depends on the client.

OAuth grants, registered clients and hashed authorization/access/refresh credentials share the existing `ospy/data/mcp/mcp.sqlite3` database. Fixed tokens remain recoverable for the requested show/copy feature; OAuth tokens are never displayed. Registered confidential-client secrets are protected by database permissions and backups. System backup includes the OAuth tables with the existing credential snapshot. Restore brings back the saved grant/revocation state, so protect backups and revoke connections when appropriate.

Registration is bounded to 100 clients and 10 accepted registrations per minute; expired unused registrations are removed after one day. Pending requests last ten minutes and are capped at 200, with 60 accepted authorizations per minute. Codes last two minutes, grants are capped at 100 and each grant retains at most 4096 refresh-token records for replay detection. Administrators can remove unused registered clients in settings. These limits supplement the listener's body/concurrency limits; use proxy rate limiting for a public installation.

The 1.1.0 OAuth verification passed the complete local OSPy suite (531 tests, two expected POSIX skips), the plugin suite and plugin-owned integration cases. Coverage includes real SDK HTTP with OAuth and fixed tokens, registration, PKCE, audience/redirect checks, refresh replay revocation, HTTP Basic/public clients, the actual OSPy password login and fixed consent return, explicit permission consent, CSRF, account changes and system backup. The old master baseline keeps fixed-token features and rejects OAuth without the companion core support. All seven catalogs contain 8,313 current keys with compiled MO files. New OAuth translations were supplied directly after Google Translate returned HTTP 429; this does not represent independent linguistic review in every language. Actual ChatGPT authorization and Raspberry Pi acceptance remain deployment checks.

## Sensor readings

Since 1.1.3, `ospy__sensors` serializes every object from the finite native sensor snapshot using the mobile API's `_sensor_data` helper. It returns JSON objects rather than Python object addresses. Each item contains `id`, `legacy_index`, `name`, `enabled`, the native `last_response` and `last_response_datetime`, and `display.reading` with `value`, `unit` and `status`. Use `display.connected` and `enabled` alongside the reading status: a stored value alone does not establish a current connection. The native response timestamp denotes the last received sensor response in the controller's existing format, not a new measurement made by the MCP request. Empty values remain pending and probe errors retain the native status. Unsupported sensor types remain unavailable according to the native serializer.

Measurements owned by other plugins are exposed separately through their explicit read-only tools: `air_temp_humi__status` provides DHT and DS18B20 readings; `wind_monitor__status` provides accepted wind measurements. Update and activate those plugins as well as MCP Server, then refresh discovery or reconnect your AI client. No tool triggers hardware polling, station actions or configuration changes. Their `measured_at` timestamps are UTC ISO 8601 and derive from the last successful source sample; values older than 30 seconds are marked stale and current values are null.

## MCP read access

Activate this plugin together with MCP Server to expose `mcp_server__status` with the `read` permission and empty arguments `{}`. Listener state, OAuth-enabled flag and IDs of plugins with registered MCP tools; no clients, credentials or audit contents. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.

The full integrated reference lists all 67 plugin read commands and 18 core commands in [the OSPy MCP guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md#complete-integrated-tool-reference). `air_temp_humi__ds18b20 {}` returns all six DS18B20 channels separately from the combined DHT/DS status. Update MCP Server and the integrated plugin set together; all additional plugin tools use only `read`.
