# Documentation maintenance

Use the [documentation index](../README.md) for reader navigation. Keep detailed
settings, formats and interfaces in the owning guide and link to it from setup
instructions.

## Canonical owners

| Topic                              | Owner                                                                                                                             |
| ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Nano setup, flashing and wiring    | [Nano Every guides](../Nano.Every/README.md)                                                                                      |
| Carrier assembly and power         | [A.11 Carrier guide](../../Hardware/NanoEveryCarrier/README.md)                                                                   |
| Nano serial records and CFG keys   | [Wire contract](Protocol_Wire_Contract.md)                                                                                        |
| Host readiness and parser recovery | [Host parser](Host_Parser_State_Machine.md)                                                                                       |
| Nano runtime commands              | [Command interface](Command_Interface_Contract.md)                                                                                |
| Nano build settings                | [Compile-time settings](Config_Defines_Guide.md)                                                                                  |
| Nano architecture and timing       | [Firmware overview](Implementation_Overview.md) and [capture timebase](Capture_Timebase_Architecture.md)                          |
| Pi setup and updates               | [First recording](../Raspberry.Pi/SETUP_CHECKLIST.md) and [updates](../Raspberry.Pi/INSTALL.md)                                   |
| Pi services and releases           | [Service map](../Raspberry.Pi/SERVICES.md) and [deployment](../Raspberry.Pi/DEPLOYMENT.md)                                        |
| Pi hardware and time               | [Wiring](../Raspberry.Pi/WIRING.md) and [timekeeping](../Raspberry.Pi/TIMEKEEPING.md)                                             |
| Pi settings and routes             | [Configuration](../Raspberry.Pi/CONFIGURATION.md) and [HTTP API](../Raspberry.Pi/HTTP_API.md)                                     |
| Pi formats and retention           | [Recording formats](../Raspberry.Pi/DATA_FORMAT.md) and [storage](../Raspberry.Pi/STORAGE.md)                                     |
| Pi live metrics and controls       | [Observatory dashboard](../Raspberry.Pi/OBSERVATORY.md)                                                                           |
| Offline measurements and reports   | [Analysis guides](../Analysis/README.md) and [record interpretation](../Analysis/Pendulum_Data_Record_Guide.md)                   |
| Build and test commands            | [Development and validation](Development_and_Validation.md)                                                                       |
| Historical material                | [Historical notes](../Z.Historical/README.md) and [Uno R4 archive](../Z.Uno.R4.Deprecated/README.md)                              |

## Navigation rules

Distinguish Nano wire records from each recorder’s on-disk format. The laptop,
Pi and archived Uno each have their own output contract. Link to the guide that
owns the format in question.

Use current source and tests for implementation claims. Label historical
measurements with their revision or date. Keep planned work, software checks
and physical acceptance separate. Keep private logs, recordings and station
settings out of public examples.

## Documentation governance

Limit documentation-only changes to documentation files.

1. Find the source of truth and update the owning guide with a behaviour
   change. For a wire or settings change, check each consumer, including
   recording formats, acknowledgement handling and rollback.
2. For deployment and wiring, check the installer, wiring guides, timekeeping
   and hardware acceptance. Keep unfinished acceptance checks open.
3. Exercise commands with their documented prerequisites and record any
   failures or skips. Use checked-in synthetic inputs for public examples.
4. Run the [documentation checks](Development_and_Validation.md#documentation-verification).
   Check links, heading anchors, images and table alignment. Keep pipe table
   cells padded and preserve alignment markers.
5. Update the Unreleased changelog for a change in shipped behaviour. Preserve
   historical evidence with the revision it describes.
