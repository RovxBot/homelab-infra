# cooked-k8s database inventory

- Wiki destination: proposed **Database engines and upgrade policy**
- Tracking: [Immich PostgreSQL #2642](https://github.com/RovxBot/homelab-infra/issues/2642), [WotLK MySQL #2644](https://github.com/RovxBot/homelab-infra/issues/2644), [supported images #2643](https://github.com/RovxBot/homelab-infra/issues/2643)
- Status: draft, read-only snapshot on 20 December 2026. Runtime SQL and subsequent acceptance are pending.

## Deployed workloads

The approved Kubernetes Diagnostics path enumerated 39 namespaces and their Pods and inspected WotLK and StackRox specifically. The configured digest is the immutable registry reference in the live Pod template. The separate amd64 digest identifies the registry manifest selected from that index. Version evidence is registry config or image package metadata. The diagnostic response reports the container image name rather than `status.containerStatuses[].imageID` for WotLK, so its platform digest is derived from the pinned index. The owner should record the live imageID and runtime version at qualification.

| Namespace | Workload | Engine and support | Supported target and data migration |
| --- | --- | --- | --- |
| immich | immich-postgres | PostgreSQL 14.19 image. PostgreSQL 14 community support ended 12 November 2026. [A] | PostgreSQL 19.0 with VectorChord 1.5.0 and pgvector 0.8.7 in the official image. Major data upgrade and vector index qualification required. |
| wotlk | wotlk-mariadb | MySQL 8.0.46. Oracle Sustaining Support since 21 April 2026. [B] | MySQL 8.4 LTS, current registry build 8.4.13.1 at review time. Data dictionary upgrade or logical migration and WotLK compatibility qualification required. |
| wotlk | wotlk-mysql-staging | MySQL 8.0.46 template. No running staging server observed; desired replicas zero. [B] | Use the existing restore workflow under #2644 to qualify MySQL 8.4 LTS. |
| invoiceninja | invoiceninja-mysql | MySQL 9.7.4.1 image, supported 9.7 LTS. [C] | Patched 9.7 LTS image. No cross-major migration. Verify the normal minor upgrade and rollback contract. |
| gitea | gitea-postgres | PostgreSQL 17.12 image, community supported through November 2029. [D] | Patched 17.x image. Same-major rebuild with no data migration. |
| zabbix | zabbix-postgres | PostgreSQL 17.12 image, community supported through November 2029. [D] | Patched 17.x image. Same-major rebuild with no data migration. |
| wger | wger-postgres | PostgreSQL 15.19 image, community supported through November 2027. [E] | PostgreSQL 15.20 same-major patch as the initial target, with candidate scan and residual fixes. No data migration for this patch. |
| immich | immich-redis | Redis 8.12.2 image, current 8.12 series. [F] | Patched Redis 8.12.x image. No format migration expected for a same-series patch. Preserve queues during maintenance. |
| invoiceninja | invoiceninja-redis | Redis 8.12.2 image, current 8.12 series. [F] | Patched Redis 8.12.x image. No format migration expected for a same-series patch. Check queue/cache behavior. |
| wger | wger-redis | Redis 8.12.2 image, current 8.12 series. [F] | Patched Redis 8.12.x image. No format migration expected for a same-series patch. Check queue/cache behavior. |
| stackrox | central-db | Operator-managed PostgreSQL 15.19 RPM. [G] | Next qualified StackRox 5.x operand with a patched PG15 image. Vendor-managed rollout and backup verification. A PG major change needs separate qualification and data migration. |
| stackrox | scanner-v4-db | Operator-managed PostgreSQL 15.19 RPM. [H] | Next qualified StackRox 5.x operand with a patched PG15 image. Vendor-managed rollout and backup verification. A PG major change needs separate qualification and data migration. |

Version and support sources: [PostgreSQL](https://www.postgresql.org/support/versioning/) · [MySQL lifecycle](https://www.mysql.com/support/eol-notice.html) · [MySQL LTS](https://www.mysql.com/support/supportedplatforms/database.html) · [MySQL 8.4 upgrade paths](https://dev.mysql.com/doc/refman/8.4/en/upgrade-paths.html) · [Redis 8.12 release notes](https://redis.io/docs/latest/develop/whats-new/8-12/). No MariaDB or Valkey server image was identified. The WotLK workload name predates its MySQL deployment. SQLite and datastores outside Kubernetes are outside this inventory.

| ID | Repository | Configured digest (sha256) | linux/amd64 manifest digest (sha256) |
| --- | --- | --- | --- |
| A | ghcr.io/immich-app/postgres | `bcf63357191b76a916ae5eb93464d65c07511da41e3bf7a8416db519b40b1c23` | `b1d33572a9a0634aa6d344077467ad32847812a37fa3859f702952cba22a2f55` |
| B | docker.io/library/mysql | `7dcddc01f13bab2f15cde676d44d01f61fc9f99fe7785e86196dfc07d358ae2b` | `62fb722c78b24245ddff1796a0fcee4a49cc5b87e0aaaf20c92d1da9e0a2497b` |
| C | docker.io/library/mysql | `2649e23cc0ddb47550b1d4159662390e43a2326a190ae40365479ef94bded9c0` | `835e0f9229bca4b11f1b64ed1a199c94f6b9f2612d4658db6fc184ec9ac381ce` |
| D | docker.io/library/postgres | `d37cf83f425854e3332fe14def56d7f1562ee512fe7b7888b9754e3b62d32a85` | `d77b12f0cf2948cd22e3399a965e2fc73d59e6b2b34c4e103738999a5464393c` |
| E | docker.io/library/postgres | `eab009ce9447a891d9482702d370bbf132c18563bb87cfdcc2b815c6d3b0372f` | `d3ab4e7f0ca6e34e8135c95defd881673f7edddfacf63231eeb89caf6db2c1c9` |
| F | docker.io/library/redis | `7c001f908c1ff6b7cb87fabf75dce17abea4de0f4a4a1e26d94a43a7c2a4ddb2` | `784c64a831a6005c2f37c2a3442beb9713360aa91f4c8c89e85af2a0e8428c1d` |
| G | quay.io/stackrox-io/central-db | `65bd68a02e0553a9b176d5c5c50e45ca85dead7c74320b32249e7ee9efc6ffcc` | `fa47128b3a9dee023f3286cfc88c63942aaf2ae7adaa6801671cc8d156670664` |
| H | quay.io/stackrox-io/scanner-v4-db | `9ad8699604e29c2fd2f8fa05b8098efa666cf849661768df1080f248db832906` | `34d5d23203a4ccfe8f272ecaab3f9c0a536b018aa4275ff79ae68d5be4ee8b79` |

## Digest scans and priority

Trivy 0.77.0 ran registry-based scans for linux/amd64 on 20 December 2026 with a database updated at 01:19:43 UTC. Counts deduplicate by severity, vulnerability ID, package and reported fixed version. Numbers in parentheses have a nonempty fix version in Trivy. Package fixes can require a vendor rebuild. Confirm findings against vendor and deployed StackRox evidence, particularly when scanners differ in coverage or severity.

| ID | Critical | High | Findings and disposition |
| --- | ---: | ---: | --- |
| A | 23 (20) | 236 (149) | First priority with the active incident. Fixable critical records include Go runtime, OpenSSL, GnuTLS and Perl packages. Move the workload off PG14 under #2642. |
| B | 2 (2) | 200 (200) | Fixable critical CVE-2025-68121 (gosu runtime) and CVE-2026-144304 (certifi). Prioritize unsupported 8.0 under #2644. The 8.4.13.1 candidate at `sha256:2eefa37102820b382a2655dd5f0d3c237dc9e7101881cf8606f0552b134676ac` scanned at 2 critical and 46 high, all listed as fixable. Both critical IDs remain. |
| C | 2 (2) | 46 (46) | Same two fixable critical IDs as B. Confirm applicability and qualify a patched 9.7 image under #2643. |
| D | 4 (1) | 127 (37) | Fixable critical CVE-2025-68121 in gosu. Verify a patched 17.x rebuild under #2643. |
| E | 1 (1) | 70 (70) | Fixable critical CVE-2025-68121 in gosu. The current PG15.20 Alpine tag index is `sha256:9f9b6c9c97a79617de42441adbb44f5723c6dcc3d42855f4166cad35c0a98fee`. This candidate scanned at 1 critical and 39 high, all listed as fixable. The Go critical remains. Trivy reported missing advisory details for CVE-2026-155441 on both Wger image scans. |
| F | 0 | 9 (9) | BusyBox package findings CVE-2026-124747, CVE-2026-140044 and CVE-2026-38754. Track a patched 8.12 build under #2643. |
| G, H | unknown | unknown | Trivy does not support OS vulnerability analysis for these CentOS Stream 9 images. The pinned image RPM databases identify postgresql-server 15.19-1.module_el9+1446+dd47b873 on both operands. Use vendor/StackRox CVE coverage and confirm running version at qualification. |

Fleet remediation remains in planning. Schedule later maintenance around [Talos/Kubernetes #2639](https://github.com/RovxBot/homelab-infra/issues/2639).

## Immich PostgreSQL 19 candidates

The registry resolves both the originally requested digest and the newer index now served by the official upgrade tag. The proposed upgrade PR uses the newer index. The regular image is a separate digest and follows the first cutover only after checking the upgraded data.

| Variant | Index digest (sha256) | linux/amd64 manifest digest (sha256) | Critical | High |
| --- | --- | --- | ---: | ---: |
| Originally requested `19-vectorchord1.5.0-upgrade` | `0ea64a51f0357fe92ddcc1883c5a84787de27624000d0557c781bff3fad46e1e` | `26a8f774ea16f75aab45f2243a0960caea40cdd55e3f9b89c5645381cc625b47` | 4 (1) | 142 (52) |
| Current `19-vectorchord1.5.0-upgrade` | `2f889bba4bae8f4dea738d6211339cd062a9ff59793d8eeafc820e2874c4d5ed` | `734fe69ce20a199fcae7862dabdfa20f77186ce56ad6a6b227a2c023503d095b` | 4 (1) | 142 (52) |
| Current `19-vectorchord1.5.0` | `a1c18549fff597b92a7b7dbe25aac3f0a284195b2ca49d89a5fb15a1a226e0c3` | `144b4be6d13f09516a9044244f1bf12c0719146540a532b946eb469ffa913a1c` | 4 (1) | 142 (52) |

All three PostgreSQL 19 candidates retain CVE-2025-68121 in the Go runtime shipped with `/usr/local/bin/gosu` plus critical records CVE-2023-45853, CVE-2025-7458 and CVE-2026-6653 with no fix version in this Debian image scan. The proposed Deployment runs the official upgrade under UID 999. Its major-upgrade script uses gosu on the root branch. Runtime applicability and other possible consumers of the binary still need review. Use a vendor-rebuilt digest or a specific, time-bound owner risk disposition before deploying either candidate. Keep security acceptance open until a fresh StackRox scan on the deployed runtime digest and disposition of residual findings. Upstream upgrade images unpack older PostgreSQL servers outside the package database, which limits ordinary OS-package coverage. Keep the upgrade image limited to the reviewed migration window. [Upgrade image build source](https://github.com/immich-app/base-images/blob/977791ed97563c400f9265ff9c6b29d4064af19b/postgres/Dockerfile) · [Cutover and rollback](immich-v4-recovery.md#upgrade-the-restored-copy-to-postgresql-19)

### Immich refresh on 22 December 2026

GHCR still resolves the same index and linux/amd64 manifest digests for the PG19 upgrade and regular tags above. The [official versions matrix](https://github.com/immich-app/base-images/blob/main/postgres/versions.yaml) lists VectorChord 1.5.0, pgvector 0.8.7 and PG19 as the sole upgrade target. Both candidates use PostgreSQL 19.0. The migration pair remains pinned. The PG14 source catalog from the incident had pgvector 0.8.1, VectorChord 0.4.3 and pgvecto.rs 0.2.0. The upgrade drops VectorChord and legacy pgvecto.rs on the copy and leaves pgvector-backed embeddings for the app to reindex. Verify the real source catalog and restored-copy upgrade before cutover.

Trivy 0.77.0 scanned all three exact amd64 manifests with vulnerability DB timestamp `2026-12-22T01:12:17Z`. Counts below are unique severity/CVE/package/fixed-version records. Fix versions are scanner reports and can require a vendor rebuild. The owner reported 10 live StackRox criticals across Immich. The 22 December Diagnostics read showed the PG14 index pin and the running container config digest `sha256:178719aeb38df6f0ce8edc1d8320008379fcf04eb3444e76419cc98d9861e331`, which matches the amd64 manifest above. An image-attributed StackRox export was unavailable through approved MCP. Toolbox still required reauthentication.

| Image | Critical records (fix listed) | High records (fix listed) |
| --- | ---: | ---: |
| Current PG14 pin (A) | 23 (20) | 235 (148) |
| Proposed PG19 upgrade | 4 (1) | 141 (51) |
| Proposed PG19 runtime | 4 (1) | 141 (51) |

| Critical CVE(s) | Package | Fixability and runtime applicability |
| --- | --- | --- |
| CVE-2023-24538, CVE-2023-24540, CVE-2024-24790 | Go stdlib v1.18.2 in `/usr/local/bin/gosu` | Absent on both PG19 pins. PG14 findings have upstream Go fixes. The database runs as UID 999, which bypasses the usual root-to-postgres gosu branch. Binary presence alone does not establish reachability. |
| CVE-2026-13221, CVE-2026-42496, CVE-2026-8376 | `libperl5.36`, `perl`, `perl-base`, `perl-modules-5.36` | Absent on both PG19 pins. PG14 fix listed at `5.36.0-7+deb12u4`. No application Perl execution path established. |
| CVE-2026-31789 | `libssl3`, `openssl` | Absent on both PG19 pins. PG14 fix listed at `3.0.19-1~deb12u2`. Crypto library and CLI package presence warrant review of actual consumers. |
| CVE-2026-33845, CVE-2026-42010 | `libgnutls30` | Absent on both PG19 pins. PG14 fix listed at `3.7.9-2+deb12u7`. No specific normal workload call path established. |
| CVE-2025-68121 | Go stdlib in `gosu`, v1.18.2 → v1.24.6 | Both PG19 images still require a rebuilt binary. Go lists fixes in 1.24.13 and 1.25.7. The reviewed non-root entrypoints bypass the root gosu branch. The advisory concerns Go TLS session resumption, and no gosu TLS call path was established. [Go advisory](https://pkg.go.dev/vuln/GO-2026-4337) |
| CVE-2023-45853 | `zlib1g`, `1:1.2.13.dfsg-1` on all three | No Trivy fix for this Bookworm binary. PostgreSQL links libz, while the flaw concerns MiniZip. No MiniZip package was found in the PG19 image package database. [Debian tracker](https://security-tracker.debian.org/tracker/CVE-2023-45853) |
| CVE-2025-7458 | `libsqlite3-0`, `3.40.1-2+deb12u1` → `3.40.1-2+deb12u2` | No Bookworm fix listed. Requires a SQLite SQL execution path. The PG19 server has no SQLite linkage in the local image inspection. Review other consumers before disposition. [Debian tracker](https://security-tracker.debian.org/tracker/CVE-2025-7458) |
| CVE-2026-6653 | `libxml2`, `2.9.14+dfsg-1.3~deb12u4` → `2.9.14+dfsg-1.3~deb12u6` | Bookworm fix deferred. The PG19 server links libxml2. Exposure through Immich has not been established. [Debian tracker](https://security-tracker.debian.org/tracker/CVE-2026-6653) |

The proposed images remove 19 critical package records across nine CVEs in this Trivy comparison. Use the regular image after migration to remove the bundled older PostgreSQL binaries. The upgrade image's unpacked older servers limit OS-package scanner coverage. Keep the cutover gated on an upstream rebuild or the owner's explicit time-limited disposition of each residual finding. Obtain the fresh deployed StackRox assessment before security acceptance.

## 30 December 2026 same-major remediation

The wger PostgreSQL 15.20 Alpine 3.24 candidate reduces high findings from 70 to 38 in Trivy 0.77.0 using the 30 December 01:16 UTC database. Its OCI index is `sha256:8f2be9a53c1d8ac9b05479dfd67b7e9fcf50c121994507b010049dd17d56d7cb` and linux/amd64 manifest is `sha256:b34278e7d3a52f4514ea667e5b23492fcaf6f8ad53b4e0f29eb3b828f0897adb`. A local smoke test started 15.20 as UID/GID 999 with the configured settings, then read a row written to the same disposable data directory on 15.19. The production volume had three running replicas on distinct nodes and a completed 27 December backup on the enabled default B2 target. The weekly schedule and snapshot lifecycle are tracked in [#2499](https://github.com/RovxBot/homelab-infra/issues/2499).

After merge, verify `kubectl -n wger rollout status deployment/wger-postgres`, confirm the running image ID, and run `kubectl -n wger exec deployment/wger-postgres -- pg_isready`. Check wger and PowerSync read/write health, then verify the exact deployed image in StackRox. Review the upstream 15.20 notes for indexes affected by earlier PostgreSQL bugs. Record any repair separately before running it. If startup fails, revert the image pin through GitOps and retain the PVC. A revert cannot undo changes to database data. Use the established recovery procedure if needed. [PostgreSQL release notes](https://www.postgresql.org/docs/release/15.20/)

Both wger images contain gosu built with Go 1.24.6. The executable lacks linked `crypto/tls` symbols, and wger runs the entrypoint non-root so it skips the gosu branch. Trivy still reports CVE-2025-68121 from build metadata. Go fixes that version line in 1.24.13. The current official Gitea/Zabbix PostgreSQL 17 Bookworm, Immich PostgreSQL 19 VectorChord and Invoice Ninja MySQL 9.7 images still bundle Go 1.24.6 in gosu. Redis 8.12.2 Alpine still has the three BusyBox high CVEs. The Debian Redis variant introduced additional high findings. Continue to track patched compatible digests in [#2642](https://github.com/RovxBot/homelab-infra/issues/2642) and [#2643](https://github.com/RovxBot/homelab-infra/issues/2643), including the StackRox RPM coverage gap in [#2345](https://github.com/RovxBot/homelab-infra/issues/2345). [Go advisory](https://pkg.go.dev/vuln/GO-2026-4337)
