# R08-RONLY deployment acceptance trust

2026-10-07. Supersedes source-hardcoded deployment pins in the initial offline candidate. Production authorization/job/binding remain deferred until a future fresh cost gate and explicit owner permission. No two-phase dispatch-permit protocol is introduced.

The committed driver contains validation rules and the accepted semantic profile identity, not its own future commit SHA or an exact deployment route ID/body. After final commit and successful CI for that exact SHA, the operator creates an immutable deployment acceptance manifest on isolated A, signed with the isolated historical A signer. Keys never leave A. The manifest is not a Reasoning authorization and carries no dispatch permission.

The separately domain-separated HMAC covers schema/version, signer, stage=reasoning, scope=isolated-r08-8445, exact source release, a complete archive-derived source file/hash inventory and its digest, driver hash, full R06 route/body/digest, profile identity and compatibility identities. The trusted operator entrypoint supplies the expected release independently; the executing driver's resolved source root must have that exact SHA as its directory name. Manifest verification checks every source file and rejects unlisted source files (except release-tool metadata and the separately managed environment/bytecode directories).

The profile remains `r08-cost-profile-1`, Reasoning digest `sha256:08711712520a133a24be602ed60fe6fa76e825cba05f48145af4e1cfbaef37e0`, only while all actual ExecutionProfile inputs remain equal. A new source SHA requires a new immutable route ID/body/digest. B-side profile recalculation on the new environment must match the complete accepted profile object before activation; unexpected differences stop deployment.

Manifest trust is checked in the constructor and again before inspect, authorization, preparation and dispatch, before creating any RONLY case lock/state. Invalid signature/domain/version/signer, missing manifest, stale expected/source release, wrong stage/scope/route/profile, source drift or extra source files fail closed. The manifest digest is part of future case authorization and therefore its immutable job-binding chain. A changed deployment acceptance cannot silently expand an existing authorization.

Production preparation sequence:

1. RED manifest-boundary tests; minimal implementation; existing RONLY and full regression GREEN.
2. Commit source/tests/docs; successful CI on the exact final SHA; package its immutable archive.
3. Install new isolated A/B release; clone the accepted B dependency environment without downloads; calculate and compare deployed profiles. No customer/legacy changes.
4. Install new config/catalog, signed acceptance manifest and R06 projection; activate only guarded isolated B on 8445 and the corresponding A operator entrypoint. Preserve original routes/bindings and old guarded release for rollback.
5. Generate only deterministic geo/date/cropcalc/score for real Call 1R; verify exact accepted bytes and provenance with real production inspect. Do not authorize, prepare a remote job, bind a job or dispatch.
6. Cold/warm zero-dispatch readiness, actual guarded runtime/route rollback and recovery, compatibility and backup/restore-on-copy proof. Final counters/hashes and decision report, then STOP.

Tests cover a different release/route with the same accepted profile, absent/tampered/cross-domain manifests, signed invalid scope, source hash/inventory drift, repeated trust checks, and the earlier Extraction/crash/idempotency/latch requirements. Fixtures use synthetic keys/source roots and no provider network. Historical offline reports describe their original tested version and are not rewritten.
