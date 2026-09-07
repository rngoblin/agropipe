# Dashboard v2 operator guide

## Open

Start the tunnel on the Mac and leave that terminal open:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:127.0.0.1:8080 agropipe
```

Open `http://127.0.0.1:18080/login` and sign in with the local operator account.

## Work

1. **Overview** shows only actionable cases, service state, ingress queue, disk and the honest local-only backup warning.
2. **Cases** supports search, stage/type filters and sorting. Open a case to inspect intake, photos, voice/transcript, artifacts, timeline, report, approval and delivery.
3. Mark a known smoke case as **TEST**. Mark a real case as **CLIENT** only after confirming its identity.
4. Approval is available only for a validated committed publication. Open the exact PDF, check revision and hash, then use **Одобрить точную публикацию**.
5. For an approved CLIENT case, verify recipient and exact artifact, then use **Поставить в отправку**. TEST cases cannot be sent from the web console.
6. **Входящие** shows safe ledger metadata without payloads.
7. **Система** runs the read-only scanner and shows service, disk, ledger, backup and integrity state.
8. **Аудит** shows the append-only action chain.

## STUCK

Do not retry from assumptions. `STUCK` means the previous external result may be ambiguous. Contact the recipient, preserve the attempt and follow the existing manual reconciliation policy. Dashboard intentionally has no generic Retry button.

## Finish

Use **Выйти**. Closing the browser does not replace logout. Stop the SSH tunnel when work is finished.
