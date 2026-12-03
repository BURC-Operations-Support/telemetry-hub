# Hardware and resource inventory template

Use one host entry per authorized asset and one row per storage device or relevant network link. Confirm availability with the owner before measurement. Use non-sensitive labels in this repository. Keep serial numbers, credentials, private addresses, and sensitive evidence in approved restricted storage.

For each property record **Verified**, **Estimated**, **Unknown**, or **Unavailable**, together with the method, date, and a safe evidence reference. An estimate should carry its assumptions. For an unknown, capture who can verify it, the next action, and any access or availability dependency. An unavailable property should state the reason.

## Host entry

| Field | Value | Status | Method, date, and evidence |
| --- | --- | --- | --- |
| Asset label, equipment type, owner, availability | | | |
| Processor architecture, CPU model, cores and threads | | | |
| Installed memory and memory available for deployment | | | |
| Operating system, version, and kernel | | | |
| Container engine or process environment and versions | | | |
| Linux AMD64 or ARM64 artifact compatibility and smoke result | | | |
| Attached device labels and storage interfaces | | | |
| Network interface types, link availability, and reachability | | | |
| Physical access, administrative authority, and change restrictions | | | |
| Power source or shared power dependencies, uptime and maintenance windows | | | |

## Storage devices

| Device label | Host label | Media and interface | Capacity and available space | Condition and health evidence | Authorized use and status |
| --- | --- | --- | --- | --- | --- |
| | | | | | |

## Network and shared dependencies

| Link or dependency label | Participating assets or environments | Capacity or behavior to measure | Access or failure boundary | Status, method, date, and evidence |
| --- | --- | --- | --- | --- |
| | | | | |

## Unresolved observations

| Question or unknown | Design impact | Verification owner and next action | Permission or availability dependency |
| --- | --- | --- | --- |
| | | | |

Record only observations obtained with appropriate authorization. Begin with read-only evidence. Confirm scope before active benchmarks, storage writes, network tests, or administrative changes.
