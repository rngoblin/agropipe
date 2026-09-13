# Server A provider-egress policy

This directory owns exactly one nftables object: table
`inet agropipe_a_egress`. Its OUTPUT chain has `policy accept`; only TCP and
UDP port 443 to the DNS-resolved addresses of the configured provider API
hosts is rejected. It does not flush the ruleset, edit INPUT/FORWARD, enable
UFW, or modify tables belonging to WireGuard, Docker or the host operator.

## Egress inventory

Repository code and current runbooks require these outbound paths from A:

| Purpose | Destination / direction | Runtime status |
|---|---|---|
| MAX API, upload negotiation and delivery | `platform-api2.max.ru:443` | bot/runtime |
| MAX inbound attachment bytes and upload targets | HTTPS URLs supplied by authenticated MAX events/API | bot/runtime; destination names are not static |
| Geocoding | `geocoding-api.open-meteo.com:443` | deterministic pipeline |
| Weather archive | `archive-api.open-meteo.com:443` | deterministic pipeline |
| Historical forecast tail | `historical-forecast-api.open-meteo.com:443` | deterministic pipeline |
| Server B | `10.77.0.2:8443` through `wg0` | private mTLS boundary |
| DNS | resolver configured by the host | OS dependency |
| NTP | chrony/systemd configured peers | OS dependency |
| SSH/admin | primarily inbound; established replies leave A | operations |
| Git deployment | configured GitHub SSH remote | operator-driven deployment |
| apt/pip updates | host-configured Ubuntu/Python origins | operator-driven maintenance |
| hourly Server A backup | local filesystem | no egress |
| off-host recovery | Mac initiates SSH pull from A | inbound session; A sends replies |

Because the mechanism is a narrow provider blocklist, none of these paths
needs to be encoded as a brittle allowlist. `api.openai.com` is the only
provider API hostname used by the current adapter. `developers.openai.com`
and `platform.openai.com` occur only as human documentation references and
are not model API endpoints. Any future provider/API hostname must be added
to `openai-provider-hosts.conf` before its adapter is accepted.

## Safety properties

* A and AAAA answers are handled independently; TCP/TLS and UDP/QUIC 443 are blocked.
* All configured hosts must resolve successfully before a new set is used.
* A successful refresh keeps the preceding answer generation as a short
  DNS-rotation overlap. A failed refresh retains the last-known-good set.
* A cold boot with neither DNS nor matching root-owned cache fails. Bot and
  dashboard units require the egress unit, so application startup fails closed.
* Every apply is checked by `nft --check` and committed as one nft batch.
* An owned-table snapshot is written before apply. Failed apply or failed
  post-health verification restores both the exact preceding table policy and cache.
* The installer also backs up every installed file and prior systemd enablement.
* `--dry-run` performs DNS and `nft --check` only. It creates no directory,
  file, nft object or systemd change.

This is IP-set enforcement, not DNS interception. The five-minute refresh and
one-generation overlap reduce CDN rotation gaps; physical acceptance must
still prove every currently returned A/AAAA address is in the set and blocked.

## Controlled rollout

Run from the exact checked-out release on Server A. Do not run from `/tmp` or
copy individual files by hand.

```bash
cd /home/nikita/agropipe
sudo ./deploy/server-a/install_egress_policy.sh --dry-run
sudo ./deploy/server-a/install_egress_policy.sh --install
```

The install transaction runs the version-controlled verifier before it
commits. The verifier:

1. confirms every current A/AAAA provider answer is in nft;
2. attempts TCP 443 only (never HTTP) and requires it to fail;
3. performs TLS-only checks for MAX and each Open-Meteo host;
4. checks local bot/dashboard reachability, synchronized NTP and B mTLS readiness.

It sends no MAX message, no client data and no OpenAI request. After install,
the operator must separately exercise an authenticated synthetic MAX intake and
a synthetic geo/weather pipeline check; a TLS handshake cannot prove those
application semantics. Inspect configured apt/pip origins before future package
maintenance, although the accept-default policy does not block them.

Record the `INSTALL PASS` backup path. To roll back only this mechanism:

```bash
sudo ./deploy/server-a/install_egress_policy.sh --rollback \
  /var/lib/agropipe-a-egress/install-backups/REPLACE_WITH_RECORDED_DIRECTORY
```

Rollback never restores a whole-host ruleset and therefore cannot overwrite
another firewall owner's concurrent changes. It restores/removes only the
owned table and the eight managed files.

## Physical evidence to retain

* exact release SHA and installer backup directory;
* dry-run JSON (`mutated=false`) and install JSON without resolved addresses;
* `nft list table inet agropipe_a_egress` with addresses redacted if required;
* current A/AAAA answer counts and blocked TCP results;
* MAX synthetic application result, geo/weather result, B readiness;
* bot/dashboard/nginx/chrony/WireGuard health;
* production-state fingerprints before and after.

Provider-blindness is claimed only when all three are independently true:
provider SDK absent, provider credentials absent, and provider network egress denied.
