# Documentation maintenance

Use the topic owners below when changing maintained project documentation. The
[documentation index](../README.md) gives readers a starting point.

## Canonical Owners

| Topic                                                                  | Owner                                                                                                                          | Status                     |
| ---------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ | -------------------------- |
| Pi recordings, summaries, manifests and receiver recovery              | [Raspberry.Pi/DATA_FORMAT.md](../Raspberry.Pi/DATA_FORMAT.md)                                                                  | Canonical                  |
| Pi rotation, archive, retention and export policy                      | [Raspberry.Pi/STORAGE.md](../Raspberry.Pi/STORAGE.md)                                                                          | Canonical                  |
| Pi settings, defaults, validation and reload                           | [Raspberry.Pi/CONFIGURATION.md](../Raspberry.Pi/CONFIGURATION.md)                                                              | Reference                  |
| Pi HTTP requests, responses and access                                 | [Raspberry.Pi/HTTP_API.md](../Raspberry.Pi/HTTP_API.md)                                                                        | Reference                  |
| Pi dashboard estimates and live views                                  | [Raspberry.Pi/OBSERVATORY.md](../Raspberry.Pi/OBSERVATORY.md)                                                                  | Operating guide            |
| Pi UTC/GPS monitoring and OS commissioning                             | [Raspberry.Pi/TIMEKEEPING.md](../Raspberry.Pi/TIMEKEEPING.md)                                                                  | Operating guide            |
| Pi installation, service management and receiver wiring                | [Raspberry.Pi/INSTALL.md](../Raspberry.Pi/INSTALL.md), [Raspberry.Pi/WIRING.md](../Raspberry.Pi/WIRING.md)                     | Operating guide            |
| Serial wire records, tags, schema versions, CFG keys                   | [Protocol_Wire_Contract.md](Protocol_Wire_Contract.md)                                                                         | Normative                  |
| Pendulum row interpretation and common pitfalls                        | [Pendulum_Data_Record_Guide.md](../Analysis/Pendulum_Data_Record_Guide.md)                                                     | Normative                  |
| Python clock and pendulum suite, outputs, phase mapping and validation | [Clock_Swing_Analysis.md](../Analysis/Clock_Swing_Analysis.md)                                                                 | Canonical                  |
| High-level firmware module architecture                                | [Implementation_Overview.md](Implementation_Overview.md)                                                                       | Informational              |
| Common readiness and consumer-specific parser policies                 | [Host_Parser_State_Machine.md](Host_Parser_State_Machine.md)                                                                   | Implemented host contracts |
| Runtime command grammar and acknowledgements                           | [Command_Interface_Contract.md](Command_Interface_Contract.md)                                                                 | Normative                  |
| Build-time defines and defaults                                        | [Config_Defines_Guide.md](Config_Defines_Guide.md)                                                                             | Normative                  |
| Capture timer, EVSYS, PPS discipliner details                          | [Capture_Timebase_Architecture.md](Capture_Timebase_Architecture.md), [PPS_Discipliner_Guide.md](PPS_Discipliner_Guide.md)     | Informational              |
| Memory/telemetry design decision                                       | [Memory_and_Telemetry_Budget.md](Memory_and_Telemetry_Budget.md)                                                               | Accepted ADR               |
| Development setup, test entry points and build prerequisites           | [Development_and_Validation.md](Development_and_Validation.md)                                                                 | Operating guide            |
| Nano firmware installation and hardware-guide handoff                  | [Nano_Every_Quick_Start.md](../Nano.Every/Nano_Every_Quick_Start.md), [Nano_Every_Setup.md](../Nano.Every/Nano_Every_Setup.md) | Startup guides             |
| Historical material and prompt-removal note                            | [Historical archive](../Z.Historical/README.md)                                                                                | Historical, non-normative  |

## Navigation Rules

- README files orient; they do not own detailed contracts.
- Protocol field definitions live only in [Protocol_Wire_Contract.md](Protocol_Wire_Contract.md).
- Current analysis behavior lives in [Clock_Swing_Analysis.md](../Analysis/Clock_Swing_Analysis.md), implemented in `pendulum_analysis/suite/`. Older analysis guides are historical references.
- Historical material may explain context, but it does not override maintained docs or code.
- Link to an owner instead of copying its tables or explanations.
- Wire declarations do not define every on-disk CSV: laptop, Pi and deprecated
  Uno output formats have separate owners. Link the applicable recording guide.
- Mark plans, implemented software, deployment configuration and physical
  acceptance separately. A software implementation or passing host test is not
  evidence that a device has been commissioned.

## Documentation Governance

When code changes alter public behavior, update the owning document in the same change. Keep implementation details in source, design rationale in docs, and historical context under [Historical archive](../Z.Historical/README.md).

Before adding a new document, check whether the topic already has an owner. Prefer extending the owner, shortening duplicate material, or linking to the owner. Run the local documentation audit before review:

```bash
python3 scripts/doc_audit.py
```

The audit includes new non-ignored files. Verify prose against code, section
anchors and image links separately. See the
[documentation verification procedures](Development_and_Validation.md#documentation-verification)
for the table checker and the audit's limitations.
Record actual failures and their disposition; do not describe an audit as
passing when local artifacts or deployment-path false positives remain.

Review each documentation change against this checklist:

- Identify the implemented source of truth and the relevant owner above.
  Use the working tree being delivered, including intentional pending changes.
- For Nano record changes, review the wire contract, shared header consumers,
  host readiness policies and each recording format. Preserve historical schemas
  as historical; do not silently rewrite old evidence.
- For Nano command/tunable changes, review the command contract, configuration
  guide and PPS reference, including acknowledgements, persistence, rollback and
  build-policy gates. Search overviews and Pi command guidance for stale copies.
- For Pi settings/routes/data changes, review CONFIGURATION, HTTP_API and
  DATA_FORMAT, then STORAGE or OBSERVATORY where semantics change. Keep detailed
  rules with their owner and use links in README/installation guidance.
- For deployment changes, review INSTALL, both wiring guides, TIMEKEEPING,
  HARDWARE_TESTS and the current status of plans. Preserve unperformed acceptance
  checks and distinguish OS configuration from implemented monitoring.
- For analysis changes, review Clock_Swing_Analysis and the supported CLI's
  actual options. Keep historical entry points explicitly labelled and ensure
  fresh-checkout examples do not depend on private `Data/` recordings.
- Exercise relevant documented commands with their stated prerequisites.
  Record environment, source revision, local modifications, results and skips;
  use existing focused tests rather than adding tests that merely mirror prose.
- Check local links, section anchors, referenced images and newly added files.
  Align raw Markdown table separators, preserve alignment colons, and use
  leading/trailing pipes with padded cells.
- Update the Unreleased changelog for current delivered behaviour. Historical
  provenance and measured build/test results remain attached to their snapshot.

Documentation-only work must leave implementation, tests, build settings and
deployment scripts untouched. Verify that boundary against the starting working
tree rather than assuming all pre-existing uncommitted changes belong to the
documentation change.
