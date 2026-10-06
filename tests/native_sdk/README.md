# R07 native SDK verification

This suite requires the real **openai==3.8.0** and **anthropic==1.6.0** packages.
It is explicitly excluded from base discovery, not skipped at runtime. Missing or
wrong pins fail the native command. Provider packages must stay out of base/A.

Prepare an isolated, disposable environment (package downloads only):

```sh
.venv/bin/python -m venv build/r07/venv
build/r07/venv/bin/python -m pip install -r requirements-dev.txt -r requirements-server-b-openai.txt -r requirements-server-b-anthropic.txt
./scripts/test-native-sdk.sh -q
./scripts/test.sh all -q
```

`AGROPIPE_NATIVE_PYTHON` can select another prepared isolated interpreter.
The native suite uses real SDK constructors/resources, HTTP serialization,
response models and exception mapping. `httpx2.MockTransport` handles deterministic
HTTP JSON fixtures. Two additional tests use an actual loopback HTTP server to
exercise read timeouts. No public provider endpoint is contacted. Keys are fake,
trust_env is disabled, non-loopback endpoints/DNS/socket connections are rejected.
The transport still cannot open sockets if its URL guard is deliberately mutated.

Fixtures are provider-native HTTP JSON with synthetic payloads; thinking/error
sentinels are deliberate test inputs, never expected telemetry. Request snapshots
retain schemas, settings, artifact order and image labels, but redact prompt,
artifact content and image bytes. Snapshots are frozen evidence, not regenerated
by tests. Golden agronomic fixtures remain the source for success payloads.

Network counters go to `build/test-results/native-sdk-network.json` (or explicit
`R07_NETWORK_EVIDENCE`); JUnit goes to `build/test-results/native-sdk.xml`.
Repository safety snapshots are inherited from `tests/conftest.py`.

Process-only mutations are opt-in, for example:

```sh
PYTHONPATH=tests/native_sdk:tests:. R07_MUTATION=M1 ./scripts/test-native-sdk.sh -p mutations -k errors_single_request -q
```

M1 restores SDK retries; M2 confuses HTTP/response IDs; M3 changes profile cap;
M4 leaks thinking; M5 subtracts cache twice; M6 disables the transport URL guard.
Each must fail its corresponding assertion. Rerun the normal suite afterward.
These tests establish local wire compatibility, not live account/model access or
provider-side acceptance of schemas and model settings. R08 is separate.
