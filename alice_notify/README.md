# Alice Notify — HA installation wrapper

Installs the original [SelfHarmony/alice-notify](https://github.com/SelfHarmony/alice-notify)
at commit `6b2bb9834eb1fb68ed8a90200a9df1e905f1717e` directly from its author
at image build time. No upstream source is redistributed in this repository.
The upstream README does not yet specify a concrete license; this wrapper is
for local installation, not redistribution of an upstream image.

Open the app's Web UI from an administrator session in Home Assistant and click
**Войти в Яндекс по QR**. Confirm the login in the official Yandex app.
The upstream QR authorization runs locally; terminal input/output is replaced
with a temporary QR image and private token storage. Never share the QR,
token, session files or private inventory. The app persists its own token and
session in /data with restrictive permissions. Authorization can provide broader
account access than this read-only interface; the upstream API is unofficial.
Revoke the app's session through Yandex ID if needed.

The first version only provides health/status, homes/devices and scenario
reads using upstream QuasarClient / REST handlers. No execution, edits, delete,
location, reminders or device actions are exposed. No host ports, HA API,
Docker socket, host mounts or privileged capabilities are requested.
HA Ingress is limited to the Supervisor peer and the admin panel.

Test: open Web UI; authorize; check /status, /households and /scenarios via
authenticated ingress. The app is experimental until live ARM64 build and
Yandex read are verified. No changes to existing HA integrations are required.

For internal API clients, configure an independent random `read_api_token`
(at least 32 characters) in the app options, then send Authorization: Bearer
with that value to the container's existing internal port 8099. Only the
documented GET inventory/health/status paths are allowed by this credential.
It cannot start a login, see QR codes, or change devices/scenarios. Keep it
private and rotate it independently of the Yandex token. No host port mapping
is required. HA Ingress remains the only browser authorization interface.

## Scenario plans (0.1.0-ha3)

The original upstream create_scenario, update_scenario and delete_scenario methods are available only through a two-step approval gate. POST /scenario-plans with an authenticated JSON body containing operation (create/update/delete), scenario_id (update/delete), and minimal spec (create/update). GET /scenario-plans reads the current plan. Staging is non-mutating with respect to Yandex. To approve, the user must review the exact old and new content in the administrator HA ingress page and press its confirmation button. The internal bearer cannot access the approval route or UI. Plans expire after 15 minutes; approved plans are consumed once; protected HA service scenarios are refused. Snapshots and outcomes are recorded under /data/scenario-receipts. A full update must explicitly preserve or change existing settings/metadata. The server may reject unsupported fields. Verify every result; an uncertain result must not be automatically repeated. Deletion is irreversible and recreation may produce a different ID; check dependencies first. The eight offline tests use a fake client, not the live Yandex API. Real write compatibility must still be verified through an explicitly approved change. Device relocation remains unsupported.
