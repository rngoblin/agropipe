# P1.2B physical placement evidence checklist

This checklist records operator verification of physical placement.  It is not
runtime configuration and must not contain credentials, invoices, account
screenshots, private console URLs, or unrestricted provider order numbers.

Timezone, public IP geolocation, reverse DNS and hostnames are supporting
signals only.  They are not accepted as proof of physical jurisdiction.

## Server A

- host role: production intake and delivery plane;
- expected country/region: Russia / operator-confirmed provider region;
- provider name: `OPERATOR TO RECORD`;
- provider VM/account resource reference: `OPERATOR TO RECORD SAFE REFERENCE`;
- provider control-panel region label: `OPERATOR TO VERIFY`;
- external evidence storage reference: `OPERATOR TO RECORD`;
- subscription/order ownership reviewed: `YES / NO`;
- reviewed by: `OPERATOR TO RECORD`;
- reviewed at (UTC): `OPERATOR TO RECORD`;
- evidence expiry/recheck date: `OPERATOR TO RECORD`;

## Server B

- host role: isolated provider execution plane;
- expected country/region: Armenia / operator-confirmed provider region;
- provider name: `OPERATOR TO RECORD`;
- provider VM/account resource reference: `OPERATOR TO RECORD SAFE REFERENCE`;
- provider control-panel region label: `OPERATOR TO VERIFY`;
- external evidence storage reference: `OPERATOR TO RECORD`;
- subscription/order ownership reviewed: `YES / NO`;
- reviewed by: `OPERATOR TO RECORD`;
- reviewed at (UTC): `OPERATOR TO RECORD`;
- evidence expiry/recheck date: `OPERATOR TO RECORD`;

## Acceptance rule

Jurisdiction is `VERIFIED` only after both sections are completed and the
operator has reviewed provider-owned placement evidence.  The evidence itself
stays in access-controlled external storage.  Repository documentation may
record only a safe reference, reviewer, timestamp and recheck date.

Server A provider-blindness is a separate three-part invariant.  It requires
all of the following at the same deployed revision:

1. provider SDK absent from the Server A runtime environment;
2. provider credentials absent from the Server A application and service
   environment;
3. provider API network egress denied by an active, version-controlled policy.

No single item, including absence of an SDK or key, is sufficient alone.
