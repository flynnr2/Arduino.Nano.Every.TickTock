# Command Interface Contract

This document defines the runtime CLI contract implemented by `processSerialCommands()` in `Nano.Every/src/SerialParser.cpp`.

## Scope and transport

- Command transport is `CMD_SERIAL` (see `SerialParser.h` compile-time routing).
- Commands are accumulated until newline (`\n`) and processed one line at a time.
- Carriage return (`\r`) is ignored.
- An oversized command line is rejected with `STS,INVALID_VALUE,command too long`.

## Grammar

Tokens are ASCII, **space-delimited**, and command words are matched **case-insensitively**.

- Case-insensitive command tokens include: `help`, `get`, `set`, `reset`, `repair`,
  `emit`, `reference`, plus `status`, `restart`, `meta`, `startup`, `defaults`, and
  `eeprom` subcommand tokens.
- `?` is accepted as an alias for `help`.

EBNF-like notation:

- `<sp>` = one ASCII space (`0x20`) as token delimiter
- `<eol>` = newline terminator (`\n`)
- `<word>` = non-space token

```text
command_line ::= command <eol>

command ::= help_cmd
          | get_cmd
          | set_cmd
          | reset_cmd
          | emit_cmd
          | repair_cmd
          | reference_cmd

help_cmd  ::= ("help" | "?") [<sp> help_target]
help_target ::= <word>             ; expected: command name or "tunables"

get_cmd   ::= "get" <sp> param
set_cmd   ::= "set" <sp> param <sp> value
reset_cmd ::= "reset" <sp> "defaults"
repair_cmd ::= "repair" <sp> "eeprom"
emit_cmd  ::= "emit" <sp> ("meta" | "startup")
reference_cmd ::= "reference" <sp> ("status" | "restart")

param ::= <word>
value ::= <word>
```

Notes:
- Parser delimiter is literal space; there is no quoted-string support.
- Multiple adjacent spaces are tolerated by tokenization.
- A blank line (newline with no token) is ignored.
- Tunable names are also case-insensitive; replies use their registered spelling.

## Cardinality and explicit rejection rules

The parser enforces the argument counts below. Commands return structured
`STS` acknowledgements and errors. On success, `help` prints usage or tunable
information as plain text.

### `help`, `help <command|tunables>`

- Accepted:
  - `help`
  - `?`
  - `help tunables`
  - `help get` (or another command token)

The firmware lists command usage for `help` and recognized command targets,
including `help reference`. The `help tunables` command lists registered names,
current values and available validation text. An unknown help target prints
`No such command: <target>` and usage. The compiled `receiverProfile` and
retired `ppsMetrologyGraceMs` values are read-only. The list includes the
RAM-only `verbosity` control. Help uses the same bounded
writer as capture output and services receiver input while waiting for transmit
space.

- Rejected when more than one argument is present:
  - STS: `STS,INVALID_PARAM,help takes at most one argument`

### `get <param>`

- Missing arg:
  - STS: `STS,INVALID_PARAM,get requires <param>`
- Extra args (anything after first param):
  - STS: `STS,INVALID_PARAM,get requires exactly one parameter`
- Unknown parameter:
  - STS: `STS,INVALID_PARAM,unknown parameter`

`get receiverProfile` returns the numeric ID of the compiled GNSS target.
PPS-only builds return `STS,OK,get,receiverProfile,0`.

### `set <param> <value>`

With `CLI_ALLOW_MUTATIONS=1`:

- Missing/partial args:
  - STS: `STS,INVALID_PARAM,set requires <param> and <value>`
- Extra args:
  - STS: `STS,INVALID_PARAM,set requires exactly <param> <value>`
- Unknown parameter:
  - STS: `STS,INVALID_PARAM,unknown parameter`

`set receiverProfile <value>` is rejected. Build and upload the target for the
intended receiver to change the ID.

With `CLI_ALLOW_MUTATIONS=0`:

- Any `set ...` form is rejected before argument validation:
  - STS: `STS,INVALID_PARAM,set disabled by build policy`

### Runtime diagnostic verbosity

`get verbosity` returns the current numeric level. Use `set verbosity 0`
for Quiet, `set verbosity 1` for Normal or `set verbosity 2` for Full.
For example, setting Quiet and reading it back gives these replies.

```text
> set verbosity 0
STS,OK,set,verbosity,0
> get verbosity
STS,OK,get,verbosity,0
```

The level is held in RAM and starts at Full on every boot. It has no EEPROM
field and does not appear in the effective-settings record. `get verbosity`
is available on read-only CLI builds. `set verbosity` follows the normal
`CLI_ALLOW_MUTATIONS` policy and rejects invalid values with
`STS,INVALID_VALUE,...`. See the
[diagnostic output by level](Config_Defines_Guide.md#runtime-diagnostic-verbosity).

### `reset defaults`

With `CLI_ALLOW_MUTATIONS=1`:

- Missing action:
  - STS: `STS,INVALID_PARAM,reset requires <action>`
- Unsupported action (anything except `defaults`):
  - STS: `STS,INVALID_PARAM,reset supports only defaults`
- Extra args:
  - STS: `STS,INVALID_PARAM,reset requires exactly one action`

With `CLI_ALLOW_MUTATIONS=0`:

- Any `reset ...` form is rejected before argument validation:
  - STS: `STS,INVALID_PARAM,reset disabled by build policy`

### `repair eeprom`

With `CLI_ALLOW_MUTATIONS=1`:

- Missing or unsupported action:
  - STS: `STS,INVALID_PARAM,repair requires eeprom`
- Extra args:
  - STS: `STS,INVALID_PARAM,repair requires exactly eeprom`
- No valid saved source or failed write verification:
  - STS: `STS,INTERNAL_ERROR,EEPROM repair failed: no valid source or write verification failed`
  - Current EEPROM slot-health status follows.
- Success (including an already healthy pair of slots):
  - STS: `STS,OK,repair,eeprom`
  - Current EEPROM slot-health status follows.

When `CLI_ALLOW_MUTATIONS=0`, any `repair ...` form is rejected before argument
parsing with `STS,INVALID_PARAM,repair disabled by build policy`.

### `emit meta|startup`

- Missing subcommand:
  - STS: `STS,INVALID_PARAM,emit requires subcommand`
- Unknown subcommand:
  - STS: `STS,UNKNOWN_COMMAND,<token>`
- Extra args after `meta` or `startup`:
  - STS: `STS,INVALID_PARAM,emit <meta|startup> takes no arguments`

### `reference status|restart`

Both actions require exactly one recognized subcommand and no further arguments.
Validation occurs before the mutation policy check:

- Missing or unsupported subcommand:
  - STS: `STS,INVALID_PARAM,reference requires status or restart`
- Extra arguments after a recognized action:
  - STS: `STS,INVALID_PARAM,reference takes one action`

`reference status` is read-only and remains available when
`CLI_ALLOW_MUTATIONS=0`. It reports `STS,PROGRESS_UPDATE,ref,...` without a
separate `OK` acknowledgement. `eligible` is source/receiver admission for
disciplining; `pps_health` is the existing shared interval/continuity validator's
boolean result; `pps` is the existing discipliner `GpsStatus` (`0` NO_PPS,
`1` ACQUIRING, `2` LOCKED, `3` HOLDOVER). These values do not establish absolute
PPS accuracy. A `pps-only` target or legacy build without receiver control
reports `STS,PROGRESS_UPDATE,ref,enabled=0,mode=legacy_pps`. Read its PPS state
from `CPS.gps_status` or PPS diagnostic records.

`reference restart` retries identification/configuration with current settings.
It does not save settings to Nano EEPROM or receiver flash. When
`CLI_ALLOW_MUTATIONS=1`, it acknowledges `STS,OK,reference,restart`; this means
the retry was started, not that the receiver is ready. With
`CLI_ALLOW_MUTATIONS=0`, it returns
`STS,INVALID_PARAM,reference restart disabled by build policy`. Targets without
receiver control accept the enabled restart action as a no-op and return `OK`.

Consult the [firmware settings and acceptance guide](Firmware_Updates.md) for
source selection, status fields and the shared PPS health/discipline rules.

### Unknown top-level command

- STS: `STS,UNKNOWN_COMMAND,<token>`

## Command response format

Command status is sent on `CMD_SERIAL` through `sendStatus` or
`sendStatusFromOwnedBuffer`.

```text
STS,<StatusCode>[,<detail_or_payload>]
```

`StatusCode` is the symbolic token from `statusCodeToStr(...)`. The optional
payload depends on the command. Host automation should act on `STS`
acknowledgements and errors. Plain-text `help` output is for operators.

## Status code table (`StatusCode`)

| Enum                         | Wire token        | Meaning                                                                 |
| ---------------------------- | ----------------- | ----------------------------------------------------------------------- |
| `StatusCode::Ok`             | `OK`              | Command accepted/success acknowledgment                                 |
| `StatusCode::UnknownCommand` | `UNKNOWN_COMMAND` | Command or subcommand token not recognized                              |
| `StatusCode::InvalidParam`   | `INVALID_PARAM`   | Wrong/missing/extra argument or policy-rejected command                 |
| `StatusCode::InvalidValue`   | `INVALID_VALUE`   | Value-level issue (for example oversized command line)                  |
| `StatusCode::InternalError`  | `INTERNAL_ERROR`  | Internal operation failure, including formatting or EEPROM verification |
| `StatusCode::ProgressUpdate` | `PROGRESS_UPDATE` | Informational progress/telemetry updates                                |

### Concrete success/error examples

Success examples:

```text
> emit meta
STS,OK,emit,meta
...
```

```text
> get ppsLockCount
STS,OK,get,ppsLockCount,5
```

Error examples:

```text
> emit foo
STS,UNKNOWN_COMMAND,foo
```

```text
> set ppsLockCount
STS,INVALID_PARAM,set requires <param> and <value>
```

```text
> this_is_not_a_command
STS,UNKNOWN_COMMAND,this_is_not_a_command
```

## Tunable command ack payload formats (`emitTunableCommandAck()`)

On successful formatting, `emitTunableCommandAck()` sends `StatusCode::Ok`
and structures payload by action. Buffer acquisition or truncation failures
instead attempt an `INTERNAL_ERROR` response.

- **Get ack**
  - Format: `STS,OK,get,<param>,<value>`
  - Example: `STS,OK,get,ppsLockCount,5`

- **Set ack**
  - Format: `STS,OK,set,<param>,<value>`
  - Example: `STS,OK,set,ppsLockCount,6`

- **Reset ack**
  - Format: `STS,OK,reset,defaults`

These payload action tokens map to `STS_TUNABLES_GET`, `STS_TUNABLES_SET`, and `STS_TUNABLES_RESET`.

`set` accepts decimal digits for unsigned settings. `fixedXcm`, `fixedYcm` and
`fixedZcm` additionally accept signed decimal centimetres. For persistent
settings, it checks the same semantic rules as EEPROM loading before applying
any normalization. Invalid values or incompatible pairs return `INVALID_VALUE`
and restore the previous live settings. A semantically incompatible
configuration reports
`STS,INVALID_VALUE,incompatible settings; check ranges and receiver timing mode`.
For example, `set ppsUnlockCount 100` and a slow shift below the fast shift
are rejected.
The `help tunables` command lists PPS limits. See the
[PPS tunable reference](PPS_Discipliner_Guide.md#runtime-tunable-reference).
The [firmware settings guide](Firmware_Updates.md#persistent-settings) defines
optical polarity, receiver timing modes, external-reference assurance,
survey limits and signed fixed ECEF coordinates. These settings use the same
verified EEPROM persistence and rollback contract. Changing saved receiver
settings does not itself acknowledge successful receiver configuration.

For persistent settings, success is acknowledged only after EEPROM readback
verifies the header, payload and final commit marker. A failed write returns
`INTERNAL_ERROR`, restores the previous live settings and preserves the other
valid EEPROM slot. Change related thresholds in an order that keeps each
intermediate configuration valid, for example by raising an unlock threshold
before raising its lock threshold.

A successful persistent-setting acknowledgement reports firmware-verified
persistence. If the acknowledgement is lost or times out, execution is
uncertain. Inspect current settings and slot status before retrying.

`repair eeprom` restores redundancy by copying the newest valid saved settings
into the other slot and verifying the write. It preserves live settings and
PPS acquisition state, does nothing when both slots are valid v7, and fails without
writing if neither slot is valid. Success is `STS,OK,repair,eeprom`; missing or
unsupported action is `STS,INVALID_PARAM,repair requires eeprom`. Extra arguments
are rejected. The command respects `CLI_ALLOW_MUTATIONS`. It does not erase the
EEPROM, restore defaults, or migrate unknown schemas. `emit startup` refreshes
slot diagnostics from EEPROM, so the repair can be checked without rebooting.

`reset defaults` explicitly restores and saves the default writable settings,
including optical polarity and receiver timing mode, resets PPS runtime state,
clears partial optical capture state, and replays CFG metadata and the
active schema declarations. Verbosity remains at its current level until you
change it again or reboot. The command may replace unsupported EEPROM schemas;
ordinary `set` and `repair eeprom` protect them. See the
[EEPROM migration and recovery rules](Firmware_Updates.md#eeprom-layout-and-recovery).

`emit meta` acknowledges first, then emits `build_id`, the
[effective settings](Protocol_Wire_Contract.md#effective-settings), `schema`,
mirrored `STS ... cfg`, `CFG`, and the active schemas. `emit startup` acknowledges first, then replays reset status,
required protocol metadata, enabled boot diagnostics, and active schemas.

## Build policy: `CLI_ALLOW_MUTATIONS`

`CLI_ALLOW_MUTATIONS` is a compile-time policy gate in `Config.h`:

- `CLI_ALLOW_MUTATIONS=1` (default): `set`, `reset defaults`, `repair eeprom` and
  `reference restart` are enabled.
- `CLI_ALLOW_MUTATIONS=0`: `set`, `reset` and `repair` are disabled irrespective
  of supplied arguments. `reference restart` is disabled after its action and
  argument count have been validated.

Disabled commands return the following structured replies.

- `set ...` ->
  - `STS,INVALID_PARAM,set disabled by build policy`
- `reset ...` ->
  - `STS,INVALID_PARAM,reset disabled by build policy`
- `repair ...` ->
  - `STS,INVALID_PARAM,repair disabled by build policy`
- `reference restart` ->
  - `STS,INVALID_PARAM,reference restart disabled by build policy`

`help`, `get`, `emit`, and `reference status` remain available.
