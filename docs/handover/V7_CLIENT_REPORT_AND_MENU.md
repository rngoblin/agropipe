# V7 client report and MAX navigation

The active V7 report path is `pipeline` → `working_differential` → `decision_analysis` → `agronomic_act` → `premium_report`. MAX and PDF share candidate identity, the field decision and conditional active-ingredient options.

Candidate identity accepts a catalog code in `label`, or an exact catalog `id` / human-readable `label` pair. Conflicting or unknown pairs are rejected. Model confidence and photo references are preserved. Missing field prevalence limits the intervention decision while supported local working hypotheses remain visible.

The Russian active-ingredient reference includes its source dates, jurisdiction and review deadline. Expired or unmatched entries are withheld. Formulation-specific rates are not inferred from the active ingredient name. A registered combination is identified as a ready-made formulation.

MAX navigation uses the native `/me/commands` menu and message buttons. Commands are `/start`, `/new`, `/cases`, `/status`, `/help`, `/limits`. Each maps to the existing authorized conversation flow. Navigation does not create an inference request by itself. A new case still uses existing admission, CRM and financial gates.

The operator configures the native menu with the `configure-menu` command of `scripts/agroscan_v7_timeweb_pilot.py`, using the existing restricted systemd credential launcher. It checks bot identity, backs up the old command list, preserves custom commands, performs one PATCH and verifies the result with GET. There is no import-time API call.

## Existing pilot deployment

Deploy the reviewed source through the existing held update protocol: verify installed file hashes, preserve financial authority and deadline, back up SQLite databases, append the source revision binding, check health and billing, then restore the previously running state. The configured MAX subscription and routing ownership remain under the existing deployment profile.

`agroscan_v7.working_preview` renders the saved case privately with network access disabled and SQLite read-only. This is the preferred check for a presentation-only repair. Already delivered reports and raw observation/reasoning checkpoints remain immutable. A preview is not automatically sent through MAX.

## Pre-dispatch recovery

A proven unsubmitted reservation has no dispatch receipt, provider metadata or saved response receipt. Append-only `unsubmitted_proofs` lets financial checks distinguish that case while retaining its conservative reservation and history. Actual dispatched unknown outcomes remain held. Delayed billing is checked before claiming/reserving the next pilot inference stage, and only bounded balance GETs are repeated.
