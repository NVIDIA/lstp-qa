# OBMF-ICP USB Hub for Servers: requirement and test case index

> **Generated file.** Built from the OBMF-ICP USB hub requirement and test specification sources. It is not edited by hand.

The README and the test headers name requirements by id (`MSG-031`) and test cases by id (`TS-WIRE-MSG-017`). This page is the lookup for both.

It lists 468 requirements and 412 test cases (286 wire, 65 driver, 61 manual). The requirements are those of OBMF-ICP 1.0.0 with accepted Errata 1 (effective 7 December 2026) and the USB Device Class Specification for OBMF-ICP 1.0.0 that apply to a USB hub: the USB interface and message rules, Channel 0, and the GPIO, serial, I2C controller and MMIO channels, with the multi-channel, reliability, security, stress and vendor-extension rules around them. Requirements about channel types the hub does not offer are not listed.

The USB Hub for Servers profile requires exactly two endpoints on its OBMF-ICP interface: Bulk IN and Bulk OUT. Both interrupt transfer size fields are zero. GPIO Interrupt Notify (command 4) travels on Bulk IN and its response on Bulk OUT. The general USB class permits additional interrupt endpoints. Cases that require them or datagram notifications describe other Devices, not this hub.

Errata 1 issues 1 and 4 prohibit writes without Data and I2C addresses with bit 7 set, respectively. The expected error codes 0x06 and 0x01 are test policy, not specified by those issues.

Core references always include the accepted corrections. The source column distinguishes normative text from derived expectations and profile policy. Proposals for future errata are excluded.

## How to read it

- **Requirement id** is `<category>-<number>`, for example `MSG-031`. Category codes are in the table below. A test header lists the requirements it covers (`# Covers: USB-014, 029`; a bare number takes the category of the id before it).
- **Test case id** is `TS-WIRE-<category>-<number>` for a case that checks the Device over raw USB, and `TS-DRV-<category>-<number>` for a case that checks it through the Linux driver. The same id is in the header comment of the test that implements it.
- **Kind** is `wire` (`wire/`), `driver` (`driver/`) or `manual` (`manual/`: the case needs an instrument on the Device).
- **Level** follows the keyword in the requirement text (BCP 14: RFC 2119, RFC 8174). *Required* is SHALL: the Device has to do this whenever the *applies to* condition holds. *Recommended* is SHOULD: a failure is reported and does not block. *Optional* is MAY: checked when the Device offers the feature.
- **Applies to** says when the requirement applies: *All devices*, a channel type (*Channel: GPIO*), or an option (*Option: Interrupt endpoints*). A Device without the feature is not tested against the requirement.
- **Source** is the section the requirement comes from: `OBMF-ICP 1.0.0 §x` is the core specification, `OBMF-ICP 1.0.0 Errata 1` an issue of its errata and `USB class spec §x` the USB Device Class Specification for OBMF-ICP.

## Categories

| Code | Category | Requirements |
|---|---|---|
| USB | USB Interface | 40 |
| MSG | Message and Protocol | 33 |
| DISC | Discovery (Channel 0) | 52 |
| CFG | Configuration and Manufacturing Mode | 74 |
| MMIO | MMIO Channel (incl. TPM and RTC) | 35 |
| GPIO | GPIO Channel | 54 |
| SER | Serial (UART) Channel | 31 |
| I2CC | I2C Controller Channel | 72 |
| MLTI | Multi-channel | 13 |
| RAS | Reliability and Error Handling | 29 |
| SEC | Security | 15 |
| STRS | Stress and Performance | 18 |
| EXT | Vendor Extensions | 2 |

## Requirements

### USB: USB Interface

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **USB-001** | Interface class triple | Required | All devices | USB class spec §5, §5.1 (offsets 5-7), §5.4 (specification) | The Device SHALL report bInterfaceClass 0xEF, bInterfaceSubClass 0x09 and bInterfaceProtocol 0x01 in its OBMF-ICP interface descriptor. | TS-WIRE-USB-001 |
| **USB-002** | Interface descriptor fields | Required | All devices | USB class spec §5.1 (offsets 0, 1 and 3) (specification) | The Device SHALL report bLength 0x09, bDescriptorType 0x04 and bAlternateSetting 0x00 in its OBMF-ICP interface descriptor. | TS-WIRE-USB-001 |
| **USB-003** | Exactly one OBMF-ICP interface | Required | Option: one OBMF node | USB class spec §5.4 (specification) | Where the Device implements one OBMF-ICP node, the Device SHALL expose exactly one interface descriptor with bInterfaceClass 0xEF, bInterfaceSubClass 0x09 and bInterfaceProtocol 0x01. | TS-WIRE-USB-007 |
| **USB-004** | Composite device descriptor | Required | All devices | USB class spec §5.4 (specification) | The Device SHALL report bDeviceClass 0x00, bDeviceSubClass 0x00 and bDeviceProtocol 0x00 in its device descriptor. | TS-WIRE-USB-001 |
| **USB-005** | Endpoint count and set | Required | All devices | USB class spec §5.1 (offset 4), §5.4 (specification) | The Device SHALL report a bNumEndpoints of 0x02, 0x03 or 0x04 that equals the number of endpoint descriptors following its OBMF-ICP interface descriptor. | TS-WIRE-USB-001 |
| **USB-006** | Bulk endpoint descriptors | Required | All devices | USB class spec §5.3.1, §5.3.2 (specification) | The Device SHALL report each bulk endpoint descriptor with bLength 0x07, bDescriptorType 0x05, bmAttributes 0x02 and bInterval 0x00. | TS-WIRE-USB-001 |
| **USB-007** | Interrupt endpoint descriptors | Required | All devices | USB class spec §5.1 (offset 4), §5.3.3, §5.3.4 (specification) | The Device SHALL expose no interrupt endpoint when bNumEndpoints is 0x02, one when it is 0x03, and one IN plus one OUT when it is 0x04. | TS-WIRE-USB-001 |
| **USB-008** | Interrupt endpoint justification | Required | Option: Interrupt endpoints | USB class spec §5.3.3, §5.3.4, §6; OBMF-ICP 1.0.0 §5.4.1, §5.8.1 (specification) | Where the Device exposes an interrupt endpoint, at least one advertised channel SHALL use it. | TS-WIRE-USB-010 |
| **USB-009** | Functional descriptor layout | Required | All devices | USB class spec §5.2, §5.4 (specification) | The Device SHALL include a CS_INTERFACE descriptor with bLength 0x0E, bDescriptorType 0x24 and bDescriptorSubtype 0x01 within its OBMF-ICP interface descriptors. | TS-WIRE-USB-001 |
| **USB-010** | Multimessage support field | Required | All devices | USB class spec §5.2 (offset 3) (specification) | The Device SHALL set bMultimessageSupport to 0x00. | TS-WIRE-USB-001 |
| **USB-011** | Bulk transfer size limits | Required | All devices | USB class spec §5.2 (offsets 4-7); OBMF-ICP 1.0.0 §3.2 #30, §5.15; OBMF-ICP 1.0.0 Errata 1 issue 1 (derived) | The Device SHALL advertise wMaxWrTransferSize and wMaxRdTransferSize large enough to carry a Channel 0 Short Write and a Short Read of 64 data bytes. | TS-WIRE-USB-002 |
| **USB-012** | Interrupt size limits | Required | All devices | USB class spec §5.2 (offsets 8-11) (specification) | The Device SHALL set wMaxWrInterruptSize to 0 when it has no Interrupt OUT endpoint and wMaxRdInterruptSize to 0 when it has no Interrupt IN endpoint. | TS-WIRE-USB-002 |
| **USB-013** | Version consistency | Required | All devices | USB class spec §5.2 (offset 12); OBMF-ICP 1.0.0 §5.15 Table 64 (derived) | The Device SHALL set bcdOCPOBMFVersion to the OBMF-ICP specification version that Channel 0 OBMF_VER reports. | TS-WIRE-USB-002 |
| **USB-014** | Bulk OUT message termination | Required | All devices | USB class spec §6.1 (1) (derived) | When the Host ends an exact-multiple Bulk OUT message with a zero-length packet, the Device SHALL process the message as one request. | TS-WIRE-USB-003 |
| **USB-015** | Bulk IN message termination | Required | All devices | USB class spec §6.1 (2) (specification) | When a response message is an exact multiple of wMaxPacketSize bytes long, the Device SHALL end it with a zero-length packet. | TS-WIRE-USB-004 (manual), TS-WIRE-USB-019 |
| **USB-016** | Multi-packet messages | Required | All devices | USB class spec §5.2 (offset 3), §6 (specification) | Where wMaxWrTransferSize or wMaxRdTransferSize exceeds wMaxPacketSize, the Device SHALL carry messages of that size across several bulk packets without truncation, padding or merging. | TS-WIRE-USB-005 |
| **USB-017** | Interrupt messages fit one transfer | Required | Option: Interrupt endpoints | USB class spec §5.2, §6, §6.1 (3)(4); OBMF-ICP 1.0.0 §5.4.1 (specification) | The Device SHALL send each message on an interrupt endpoint within a single USB transfer. | TS-WIRE-USB-012 |
| **USB-018** | NAK when idle | Recommended | All devices | USB class spec §6 (implementation note) (specification) | While no channel has data pending, the Device SHOULD NAK every Bulk IN token. | TS-WIRE-USB-016 |
| **USB-019** | USB speed coverage | Optional | All devices | USB class spec §5, §7 (specification) | The Device MAY operate at any USB speed from USB 1.1 upward, provided enumeration and Channel 0 discovery succeed at that speed. | TS-WIRE-USB-017 (manual) |
| **USB-020** | Interface string is OCP OBMF | Recommended | All devices | USB class spec §5.1 (offset 8) (specification) | The Device SHOULD set iInterface to the index of a string descriptor whose text is 'OCP OBMF'. | TS-WIRE-USB-015 |
| **USB-021** | Exactly one functional descriptor | Required | All devices | USB class spec §5.4 (specification) | The Device SHALL expose exactly one OCP_OBMF_FUNCTIONAL descriptor. | TS-WIRE-USB-001 |
| **USB-022** | Bulk IN and Bulk OUT endpoints present | Required | All devices | USB class spec §4, §5.1 (offset 4), §5.3.1, §5.3.2 (specification) | The Device SHALL expose one Bulk OUT endpoint and one Bulk IN endpoint in its OBMF-ICP interface. | TS-WIRE-USB-001 |
| **USB-023** | Bulk endpoint wMaxPacketSize | Required | USB speed: full or high | USB class spec §5.3.1, §5.3.2 (derived) | The Device SHALL set the wMaxPacketSize of each bulk endpoint to a value that USB allows at the negotiated speed. | TS-WIRE-USB-008 (manual) |
| **USB-024** | Interrupt endpoint descriptor fields | Required | Option: Interrupt endpoints | USB class spec §5.3.3, §5.3.4 (specification) | The Device SHALL report each interrupt endpoint descriptor with bLength 0x07, bDescriptorType 0x05 and bmAttributes 0x03. | TS-WIRE-USB-009 (manual) |
| **USB-025** | Interrupt endpoint polling interval | Required | Option: Interrupt endpoints | USB class spec §5.3.3, §5.3.4 (offset 6) (specification) | The Device SHALL set bInterval of each interrupt endpoint to 1 through 255 at full speed and to 1 through 16 at high speed. | TS-WIRE-USB-009 (manual) |
| **USB-026** | Interrupt wMaxPacketSize recommendation | Recommended | Option: Interrupt endpoints | USB class spec §5.3.3, §5.3.4 (offset 4) (specification) | The Device SHOULD set the wMaxPacketSize of each interrupt endpoint to 64 bytes or less. | TS-WIRE-USB-014 |
| **USB-027** | Interrupt size fits its endpoint | Required | Option: Interrupt endpoints | USB class spec §5.2 (offsets 8-11), §5.3.3, §5.3.4 (derived) | Where an interrupt endpoint exists, the Device SHALL set the matching wMax*InterruptSize to a value from 4 up to the wMaxPacketSize of that endpoint. | TS-WIRE-USB-009 (manual) |
| **USB-028** | No ZLP after a short-packet response | Required | All devices | USB class spec §6.1 (2) (derived) | When a response message is not a multiple of wMaxPacketSize bytes long, the Device SHALL NOT send a zero-length packet after it. | TS-WIRE-USB-004 (manual), TS-WIRE-USB-019 |
| **USB-029** | Delayed ZLP gives exactly one response | Required | All devices | USB class spec §6.1 (1) (derived) | If the Host delays the zero-length packet of an exact-multiple Bulk OUT message, the Device SHALL answer that message exactly once, after the zero-length packet arrives. | TS-WIRE-USB-003 |
| **USB-030** | Host ends Bulk OUT message with a ZLP | Required | Host driver | USB class spec §6.1 (1) (specification) | When the length of a Bulk OUT message is an exact multiple of wMaxPacketSize, the Host SHALL send a zero-length packet after the last packet. | TS-DRV-USB-001 |
| **USB-031** | Host checks Bulk IN length against Size | Recommended | Host driver | USB class spec §6.1 (2) (derived) | The Host SHOULD compare the length of each Bulk IN message with the Size field in its header. | TS-DRV-USB-003 |
| **USB-032** | Host keeps a Bulk IN read pending | Recommended | Host driver | USB class spec §6 (implementation note) (specification) | While the OBMF-ICP interface is bound, the Host SHOULD keep a Bulk IN transfer scheduled. | TS-DRV-USB-004 |
| **USB-033** | Host escalates USB error recovery | Required | Host driver | USB class spec §8.2 (1)(2) (specification) | When a channel operation fails because of a USB error, the Host SHALL issue CLEAR_FEATURE(ENDPOINT_HALT) before it issues a USB port reset or bus reset. | TS-DRV-USB-002 |
| **USB-034** | Host reports fatal transport errors | Recommended | Host driver | OBMF-ICP 1.0.0 §6.6 (specification) | If the USB transport reports a fatal error, the Host SHOULD report that error to the layer above the OBMF-ICP driver. | TS-DRV-USB-005 |
| **USB-035** | Channel 0 not sent on interrupt endpoints | Required | Option: Interrupt endpoints | USB class spec §6; OBMF-ICP 1.0.0 §5.15 (specification) | The Device SHALL NOT send a Channel 0 message on an Interrupt IN endpoint. | TS-WIRE-USB-011 |
| **USB-036** | Interrupt endpoints carry notifications only | Required | Option: Interrupt endpoints | USB class spec §6; OBMF-ICP 1.0.0 §3.2 #13 (derived) | The Device SHALL send only notification requests with RqResp 0 on an Interrupt IN endpoint. | TS-WIRE-USB-011 |
| **USB-037** | GPIO notifications use the interrupt endpoint | Required | Option: Interrupt endpoints; Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1; USB class spec §6 (specification) | Where the Device exposes an Interrupt IN endpoint and a GPIO channel supports interrupts, the Device SHALL send GPIO Interrupt Notify messages on that endpoint. | TS-WIRE-USB-013 |
| **USB-038** | No message above wMaxRdTransferSize | Required | All devices | USB class spec §5.2 (offsets 6-7); OBMF-ICP 1.0.0 §3.2 #26 (specification) | The Device SHALL NOT send a message longer than wMaxRdTransferSize on Bulk IN. | TS-WIRE-USB-006 |
| **USB-039** | One interface per node | Required | Option: several OBMF nodes | OBMF-ICP 1.0.0 §3.2 #11; USB class spec §5.4 (derived) | Where the Device implements more than one OBMF-ICP node, the Device SHALL expose each node as its own interface with its own interface descriptor. | TS-WIRE-USB-018 |
| **USB-040** | Server hub endpoint set | Required | USB hub | USB Hub for Servers (profile policy) | The Device SHALL expose only one Bulk IN and one Bulk OUT endpoint on its OBMF-ICP interface, with bNumEndpoints set to 2 and both wMaxWrInterruptSize and wMaxRdInterruptSize set to 0. | TS-WIRE-USB-020 |

### MSG: Message and Protocol

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **MSG-001** | Header format | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3 (specification) | The Device SHALL encode every message with a 4-byte header: byte 0 Channel, byte 1 bits [6:0] Status, byte 1 bit [7] RqResp, bytes 3:2 Size. | TS-WIRE-MSG-001 |
| **MSG-002** | Little-endian fields | Required | All devices | OBMF-ICP 1.0.0 §5.1, Table 3, Table 8 (specification) | The Device SHALL encode multi-byte message fields in little-endian order unless the channel definition says otherwise. | TS-WIRE-MSG-001 |
| **MSG-003** | Size field consistency | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3, Table 10 (Errata 1 issue 1); USB class spec §6.1 (1) (derived) | If the Size field of a request differs from the transfer length minus 4, the Device SHALL discard the request without a response. | TS-WIRE-MSG-002 |
| **MSG-004** | Response framing | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3 (specification) | The Device SHALL set RqResp to 1 and echo the request's Channel number in every response. | TS-WIRE-MSG-003 |
| **MSG-005** | Success status | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4 (specification) | When the Device completes a request without error, the Device SHALL return Status 0x00 (Success). | TS-WIRE-MSG-004 |
| **MSG-006** | Unknown channel | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4, §5.15 Table 65 (specification) | If a request names a channel number that Channel 0 does not list, the Device SHALL return Status 0x05 (Unknown channel). | TS-WIRE-MSG-005 |
| **MSG-007** | Invalid command or parameter | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4; OBMF-ICP 1.0.0 Table 5 (transaction types 4-7); OBMF-ICP 1.0.0 Table 18 (commands 6-FF) (derived) | If a request carries a command value that its channel type reserves, the Device SHALL return status 0x01 (Invalid command or parameter) and leave the channel state unchanged. | TS-WIRE-MSG-005 |
| **MSG-008** | Request size not supported | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4, §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 1 (derived) | If the Size of a request exceeds MAX_REQUEST_PAYLOAD_SIZE of its channel, the Device SHALL return Status 0x06 (Request size not supported). | TS-WIRE-MSG-006 (manual) |
| **MSG-009** | Channel not ready | Recommended | All devices | OBMF-ICP 1.0.0 §5.2 Table 4, §5.15 Table 65 (CHANNEL_ENABLE, HEALTH_STATUS 2) (derived) | While a channel's CHANNEL_ENABLE is 0, the Device SHOULD return Status 0x03 (Channel not ready) to requests on that channel. | TS-WIRE-MSG-016 |
| **MSG-010** | Status code ranges | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4 (specification) | The Device SHALL NOT return a Status in the reserved range 0x07 to 0x3F. | TS-WIRE-MSG-008 |
| **MSG-011** | Reserved fields written as zero | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3, §5.3 Table 5, §5.4 Table 19, §5.5 Table 23 (specification) | The Device SHALL set every reserved bit and reserved field in the messages it sends to 0. | TS-WIRE-MSG-009 |
| **MSG-012** | One outstanding request per channel | Required | All devices | OBMF-ICP 1.0.0 §3.2 #15; USB class spec §6 (derived) | While a request is outstanding, the Device SHALL leave it unaffected and reject a second request on the same channel without executing it, either by silently discarding it or by returning Busy (0x03) with no data. | TS-WIRE-MSG-010 |
| **MSG-013** | Channel independence | Required | All devices | OBMF-ICP 1.0.0 §3.2 #14, §5, §6.5 (specification) | While one channel is in an error state, the Device SHALL answer requests on every other enabled channel. | TS-WIRE-MSG-011 |
| **MSG-014** | In-order, no loss, no duplication | Required | All devices | OBMF-ICP 1.0.0 §3.3 (1)(2) (derived) | The Device SHALL return the responses of each channel in request order, with none lost and none duplicated. | TS-WIRE-MSG-012 |
| **MSG-015** | Maximum message size | Required | All devices | OBMF-ICP 1.0.0 §3.2 #25, #26, Table 3; USB class spec §5.2 (derived) | The Device SHALL accept and return messages up to the size it advertises in wMaxWrTransferSize and wMaxRdTransferSize. | TS-WIRE-MSG-013 (manual), TS-WIRE-MSG-023 |
| **MSG-017** | Response latency bound | Recommended | All devices | OBMF-ICP 1.0.0 §5.2 Table 4, §6.6; OBMF-ICP 1.0.0 Errata 1 issue 13 (profile policy) | The Device SHOULD answer every request within 1 s. | TS-WIRE-MSG-019 |
| **MSG-018** | Maximum request size is accepted | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4, §5.15 Table 65 (derived) | When the Size of a request equals MAX_REQUEST_PAYLOAD_SIZE of its channel, the Device SHALL execute the request. | TS-WIRE-MSG-006 (manual) |
| **MSG-019** | Response Size within MAX_RESPONSE_PAYLOAD_SIZE | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | The Device SHALL NOT send a response whose Size exceeds MAX_RESPONSE_PAYLOAD_SIZE of that channel. | TS-WIRE-MSG-014 |
| **MSG-020** | Channel-specific status codes are defined | Required | All devices | OBMF-ICP 1.0.0 §5.2, Tables 7, 17, 21, 25, 30, 34, 45, 49, 54, 60 (specification) | The Device SHALL return a Status from 0x40 to 0x7F only if the status table of the channel type defines that value. | TS-WIRE-MSG-008 |
| **MSG-021** | Reserved register bits read as zero | Required | All devices | OBMF-ICP 1.0.0 §5.15 Tables 64 to 87 (specification) | The Device SHALL return 0 for every Channel 0 register bit that Tables 64 to 87 mark 'Read as 0'. | TS-WIRE-MSG-009 |
| **MSG-022** | Device requests carry zero Status | Required | Per channel type | OBMF-ICP 1.0.0 §5.1 Table 3 (specification) | The Device SHALL set RqResp to 0 and Status to 0x00 in every request it initiates. | TS-WIRE-MSG-020 |
| **MSG-023** | Request with non-zero Status bits | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3 (derived) | If Status bits [6:0] of a request are non-zero, the Device SHALL return status 0x01 (Invalid command or parameter). | TS-WIRE-MSG-007 |
| **MSG-024** | Header-only request | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3, Table 5 (derived) | If a request has Size 0, the Device SHALL return status 0x06 (Request size not supported). | TS-WIRE-MSG-007 |
| **MSG-025** | Status precedence for a request with two defects | Recommended | All devices | OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If a request has two defects, the Device SHOULD return the Status that belongs to one of them. | TS-WIRE-MSG-017 |
| **MSG-026** | Status 0x04 not used on a healthy channel | Recommended | All devices | OBMF-ICP 1.0.0 §5.2 Table 4, §5.15 Table 65 (derived) | While a channel reports HEALTH_STATUS 1 and CHANNEL_ERROR_INDICATOR 0, the Device SHOULD NOT return Status 0x04 (Channel permanent error) to a valid request on it. | TS-WIRE-MSG-018 |
| **MSG-027** | Channel without valid configuration is not ready | Recommended | All devices | OBMF-ICP 1.0.0 §5.2 Table 4, §5.15 Table 65 (HEALTH_STATUS 3) (derived) | While a channel's CONFIGURATION_VALID is 0 and its HEALTH_STATUS is 3, the Device SHOULD return Status 0x03 (Channel not ready) to requests on it. | TS-WIRE-MSG-016 |
| **MSG-028** | Producer-initiated requests use allowed commands | Required | Per channel type | OBMF-ICP 1.0.0 §5.4.1 Table 18, §5.6.1 Table 26, §5.8.1 Table 35, Tables 16, 24, 33 (specification) | The Device SHALL send a request on a GPIO channel only with command 4 or 5, on an I2C Controller channel only with command 4, and on an I3C channel only with 5, 6 or 7. | TS-WIRE-MSG-020 |
| **MSG-029** | Device sends one outstanding request per channel | Required | Per channel type | OBMF-ICP 1.0.0 §3.2 #15; USB class spec §6 (specification) | The Device SHALL NOT send a second request on a channel before the Host answered the first request that needs a response. | TS-WIRE-MSG-021 |
| **MSG-030** | Device sends no Channel 0 request | Required | All devices | OBMF-ICP 1.0.0 §3.2 #27, #28, §4.2 (derived) | The Device SHALL NOT send a request on Channel 0. | TS-WIRE-MSG-015 |
| **MSG-031** | Host rejects an unsupported OBMF-ICP version | Required | Host driver | OBMF-ICP 1.0.0 §3.2 #2, §5.15 Table 64 (specification) | If the OBMF_VER the Device reports is not supported, the Host SHALL reject the Device. | TS-DRV-MSG-001 |
| **MSG-032** | Host does not expose Channel 0 | Required | Host driver | OBMF-ICP 1.0.0 §3.2 #28, §4.2 (derived) | The Host SHALL NOT expose Channel 0. | TS-DRV-MSG-002 |
| **MSG-033** | Host writes reserved bits as zero | Required | Host driver | OBMF-ICP 1.0.0 §5.1 Table 3, §5.15 Table 65 (specification) | The Host SHALL write 0 to every reserved bit and reserved field in the requests and Channel 0 register writes it sends. | TS-DRV-MSG-003 |
| **MSG-034** | Request timeout status source | Optional | Option: Device-side channel timeout | OBMF-ICP 1.0.0 §5.2 Table 4, §6.6; OBMF-ICP 1.0.0 Errata 1 issue 13 (derived) | Where a channel does not complete a requested transaction within a time window defined by the Device implementation, the Device MAY return status 0x02 (Request timeout). | TS-WIRE-MSG-022 (manual) |

### DISC: Discovery (Channel 0)

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **DISC-001** | Channel 0 always present | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #27, §4.2, §5.15 (flow A.1) (specification) | When power-up, a USB bus reset or USB enumeration completes, the Device SHALL answer an MMIO Short Read on Channel 0 with status 0x00 (Success). | TS-WIRE-DISC-001 |
| **DISC-002** | Short transactions with 64-byte payload | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #29, #30, §5.15, §5.3.3 Table 10; OBMF-ICP 1.0.0 Errata 1 issue 1 (specification) | When the Host sends an MMIO Short Write on Channel 0 that carries 64 data bytes, the Device SHALL accept it at any byte address, with no alignment restriction. | TS-WIRE-DISC-003 |
| **DISC-003** | Unsupported Channel 0 transactions | Required | Option: Channel 0 without Long transactions | OBMF-ICP 1.0.0 §5.15, §5.3 Table 5; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If the Device does not implement MMIO Long Read or Long Write on Channel 0 and the Host sends one, the Device SHALL return status 0x01 (Invalid command or parameter) without changing any Channel 0 register. | TS-WIRE-DISC-033 |
| **DISC-004** | OBMF_VER | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64 (specification) | The Device SHALL report OBMF_VER at address 0x00 with VERSION_MINOR_BCD 0x00 in byte 0 and VERSION_MAJOR_BCD 0x01 in byte 1. | TS-WIRE-DISC-004 |
| **DISC-005** | VENDOR_ID and DEVICE_ID | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64 (derived) | The Device SHALL report the same VENDOR_ID and DEVICE_ID after every power cycle and USB bus reset. | TS-WIRE-DISC-005 |
| **DISC-006** | Device name | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | The Device SHALL report OBMF_DEVICE_NAME as a UTF-8 string, padded with 0x00, with byte 31 equal to 0x00. | TS-WIRE-DISC-007 |
| **DISC-007** | Channel count | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | The Device SHALL report NUM_OF_CHANNELS as the number of populated CHANNEL_OFFSET entries, excluding Channel 0. | TS-WIRE-DISC-011 |
| **DISC-008** | Channel offset table | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | The Device SHALL place each channel configuration space so that it overlaps neither another channel configuration space nor the CHANNEL_OFFSET table. | TS-WIRE-DISC-011 |
| **DISC-009** | Channel type values | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | The Device SHALL report each CHANNEL_TYPE as a value from 0x01 to 0x0C or from 0xF8 to 0xFF. | TS-WIRE-DISC-012 |
| **DISC-010** | Channel numbering | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | The Device SHALL report CHANNEL_NUMBER of the channel at the Nth CHANNEL_OFFSET entry as N. | TS-WIRE-DISC-012 |
| **DISC-011** | Channel name | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | The Device SHALL report CHANNEL_NAME as a 16-byte UTF-8 string padded with 0x00 after the string. | TS-WIRE-DISC-012 |
| **DISC-012** | Device role | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #24, §4.2, §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 8 (specification) | The Device SHALL report DEVICE_ROLE of each channel as 0 (Producer), 1 (Consumer) or 2 (Symmetric). | TS-WIRE-DISC-012 |
| **DISC-013** | Health status values | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (derived) | The Device SHALL report HEALTH_STATUS only as 0, 1, 2, 3 or 15. | TS-WIRE-DISC-013 |
| **DISC-014** | Payload size fields | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 8; USB class spec §5.2 (functional descriptor) (derived) | For each enabled channel, the Device SHALL report MAX_REQUEST_PAYLOAD_SIZE from 1 to wMaxWrTransferSize minus 4 and MAX_RESPONSE_PAYLOAD_SIZE from 1 to wMaxRdTransferSize minus 4. | TS-WIRE-DISC-014 |
| **DISC-015** | Config size field | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65, §5.15.2 Tables 75-87; OBMF-ICP 1.0.0 Errata 1 issues 8 and 9 (specification) | The Device SHALL report CONFIG_SIZE equal to the byte length of the CONFIGURATION_DATA layout that the channel type defines. | TS-WIRE-DISC-015 |
| **DISC-016** | Read-only registers | Required | All devices | OBMF-ICP 1.0.0 §5.15 Tables 63-65; OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | If the Host writes to a read-only Channel 0 field, the Device SHALL leave that field and its neighbouring bytes unchanged. | TS-WIRE-DISC-016 |
| **DISC-017** | Reserved registers read zero | Required | All devices | OBMF-ICP 1.0.0 §5.15 Tables 64, 65, 77; OBMF-ICP 1.0.0 Errata 1 issues 2, 7 and 8 (specification) | The Device SHALL return 0 for every reserved bit in CONFIG_STATUS, CONFIG_CONTROL, the channel header and the GPIO configuration entry. | TS-WIRE-DISC-017 |
| **DISC-018** | Channel 0 available from early boot | Required | All devices | OBMF-ICP 1.0.0 §5 (Channel 0 paragraph), §4.3, §5.15 (flow A.1) (specification) | When the Device finishes power-up, the Device SHALL answer Channel 0 requests before the Host enables any other channel. | TS-WIRE-DISC-002 |
| **DISC-019** | Supported layouts | Required | All devices | OBMF-ICP 1.0.0 §5.15 (profile policy) | Every channel mix the product supports SHALL list only channels that the product definition states as capabilities, each capability at most once, with the type, name and role that the capability states. | TS-WIRE-DISC-019, TS-WIRE-DISC-042 |
| **DISC-020** | Disabled channel visibility | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (derived) | While a channel is disabled, the Device SHALL keep describing it in Channel 0 with HEALTH_STATUS 2 and unchanged type, number, name, role and payload limits. | TS-WIRE-DISC-020 |
| **DISC-021** | Short Read of 64 data bytes | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #30, §5.15, §5.3.1-5.3.2 Tables 8-9 (specification) | When the Host sends an MMIO Short Read on Channel 0 with Read Length 64, the Device SHALL return status 0x00 (Success) and 64 data bytes. | TS-WIRE-DISC-003 |
| **DISC-022** | Short transactions without an MMIO channel | Required | Option: Device without MMIO channel | OBMF-ICP 1.0.0 §5.15 (second paragraph), §3.2 Table 1 #30 (specification) | Where the Device exposes no MMIO channel type, the Device SHALL still support MMIO Short Read and Short Write on Channel 0 with 64 data bytes. | TS-WIRE-DISC-034 |
| **DISC-023** | Reserved MMIO transaction types on Channel 0 | Required | All devices | OBMF-ICP 1.0.0 §5.3 Table 5, §5.15 (derived) | If the Host sends MMIO transaction type 4 to 7 on Channel 0, the Device SHALL return status 0x01 (Invalid command or parameter) without changing any Channel 0 register. | TS-WIRE-DISC-022 |
| **DISC-024** | Truncated Channel 0 Short request | Required | All devices | OBMF-ICP 1.0.0 §5.3.1 Table 8, §5.3.3 Table 10, §5.15 (derived) | If a Channel 0 Short Read or Short Write request is shorter than its transaction defines, the Device SHALL return an error status (0x06 or 0x01) without changing any Channel 0 register. | TS-WIRE-DISC-023 |
| **DISC-025** | Non-zero reserved MMIO header bits on Channel 0 | Required | All devices | OBMF-ICP 1.0.0 §5.3 Table 5, §5.15 (derived) | If a Channel 0 request sets a reserved bit in the MMIO header, the Device SHALL return status 0x01 (Invalid command or parameter) and keep every Channel 0 register unchanged. | TS-WIRE-DISC-024 |
| **DISC-026** | Channel 0 out-of-range access | Recommended | All devices | OBMF-ICP 1.0.0 §5.3 Table 7, §5.15 (profile policy) | If a Short Read starts above the Channel 0 register space, the Device SHOULD return status 0x40 (address out of range). | TS-WIRE-DISC-030 |
| **DISC-027** | VENDOR_ID is 0xFFFF only without a PCI-SIG ID | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64 (specification) | If VENDOR_ID reads 0xFFFF, the Device vendor SHALL document that the vendor has no PCI-SIG Vendor ID. | TS-WIRE-DISC-006 |
| **DISC-028** | Device name matches the board definition | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (profile policy) | The Device SHALL report an OBMF_DEVICE_NAME equal to the name in the product definition after power-up. | TS-WIRE-DISC-008 |
| **DISC-029** | Device name write and read-back | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host writes a NUL-padded UTF-8 string to OBMF_DEVICE_NAME and then applies it, the Device SHALL return the same 32 bytes on the next read. | TS-WIRE-DISC-009 |
| **DISC-030** | Device name truncation on write | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | When the Host writes 32 non-zero bytes to OBMF_DEVICE_NAME and applies them, the Device SHALL report byte 31 as 0x00 and keep bytes 0 to 30. | TS-WIRE-DISC-009 |
| **DISC-031** | Device name after power cycle | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | After a power cycle that follows an applied write to OBMF_DEVICE_NAME without persistence, the Device SHALL report the name it held before the write. | TS-WIRE-DISC-010 |
| **DISC-032** | Device name write under manufacturing lock | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | While Channel 0 has CONFIGURATION_LOCKED 1 and RUNTIME_CONFIG_SUPPORTED reads 0, the Device SHALL NOT change OBMF_DEVICE_NAME in response to a write and apply. | TS-WIRE-DISC-035 |
| **DISC-033** | Unused channel offset entries read zero | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64 (derived) | If a CHANNEL_OFFSET entry beyond entry N lies below the lowest channel offset, the Device SHALL report it as 0x00000000. | TS-WIRE-DISC-011 |
| **DISC-034** | Channel offsets resolve to a readable header | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64 (CHANNEL_OFFSET), Table 65 (specification) | The Device SHALL answer Channel 0 Short Reads of the whole configuration space of every listed channel with status 0x00 (Success). | TS-WIRE-DISC-011 |
| **DISC-035** | Channel numbers are unique | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65, §5.1 Table 3 (derived) | The Device SHALL NOT report the same CHANNEL_NUMBER for two listed channels. | TS-WIRE-DISC-012 |
| **DISC-036** | Channel number is never 0 | Recommended | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | The Device SHOULD NOT list a channel with CHANNEL_NUMBER 0. | TS-WIRE-DISC-031 |
| **DISC-037** | Listed channel number is routable | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3, §5.2 Table 4, §5.15 Table 65 (derived) | When the Host sends a request to an enabled listed channel, the Device SHALL NOT answer with status 0x05 (Unknown channel). | TS-WIRE-DISC-025 |
| **DISC-038** | Channel name stable across power cycle | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (derived) | While no write to CHANNEL_NAME has occurred, the Device SHALL report the same CHANNEL_NAME after a power cycle. | TS-WIRE-DISC-026 |
| **DISC-039** | Channel name write and read-back | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | When the Host writes 16 bytes to CHANNEL_NAME, the Device SHALL return the same 16 bytes on the next read. | TS-WIRE-DISC-027 |
| **DISC-040** | Consumer role declared for device-consumed channels | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #24, §4.3 (2) (specification) | The Device SHALL report DEVICE_ROLE 1 for each channel that the Device consumes. | TS-WIRE-DISC-028 |
| **DISC-041** | Health status 15 sets the channel error indicator | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65, flow (manufacturing step 3) (derived) | If HEALTH_STATUS reads 15, the Device SHALL set CHANNEL_ERROR_INDICATOR to 1. | TS-WIRE-DISC-029 |
| **DISC-042** | Vendor configuration offset | Required | Option: No vendor configuration region | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | Where the Device has no Vendor-defined configuration region, the Device SHALL report VENDOR_CONFIGURATION_OFFSET as 0. | TS-WIRE-DISC-037 |
| **DISC-043** | Reserved bits accept a write of zero | Required | All devices | OBMF-ICP 1.0.0 §5.15 Tables 64, 65; OBMF-ICP 1.0.0 Errata 1 issues 7 and 8 (derived) | When the Host writes 0 to a reserved bit of CONFIG_CONTROL or CHANNEL_CONTROL, the Device SHALL return status 0x00 (Success) and keep the bit at 0. | TS-WIRE-DISC-018 |
| **DISC-044** | Reserved bit written as one | Recommended | All devices | OBMF-ICP 1.0.0 §5.15 Tables 64, 65; OBMF-ICP 1.0.0 Errata 1 issues 7 and 8 (derived) | If the Host writes 1 to a reserved bit of CONFIG_CONTROL or CHANNEL_CONTROL, the Device SHOULD keep that bit reading 0. | TS-WIRE-DISC-032 |
| **DISC-045** | Channel 0 usable during faults on other channels | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #14, §5 (channel independence), §5.15 (derived) | While other channels are saturated or in a channel error, the Device SHALL answer Channel 0 requests with status 0x00 (Success). | TS-WIRE-DISC-021 |
| **DISC-046** | CONFIG_SIZE of MMIO channel | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.2 Table 75 (specification) | The Device SHALL report CONFIG_SIZE of an MMIO channel as 12. | TS-WIRE-DISC-038 |
| **DISC-047** | CONFIG_SIZE of GPIO channel | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Tables 76, 77 (specification) | The Device SHALL report CONFIG_SIZE of a GPIO channel as 2 + 50 * GPIO_COUNT. | TS-WIRE-DISC-039 |
| **DISC-048** | CONFIG_SIZE of Serial channel | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15.2 Table 78 (specification) | The Device SHALL report CONFIG_SIZE of a Serial channel as 7. | TS-WIRE-DISC-040 |
| **DISC-049** | CONFIG_SIZE of I2C controller channel | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | The Device SHALL report CONFIG_SIZE of an I2C controller channel as 7. | TS-WIRE-DISC-041 |
| **DISC-059** | Device name volatile override after lock | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | While Channel 0 has CONFIGURATION_LOCKED 1 and RUNTIME_CONFIG_SUPPORTED reads 1, the Device SHALL accept a write and apply of OBMF_DEVICE_NAME and report the name until the next reset. | TS-WIRE-DISC-036 |
| **DISC-060** | Vendor configuration region returns what the Host wrote | Recommended | Option: Vendor configuration region | OBMF-ICP 1.0.0 §5.15 Table 64 (VENDOR_CONFIGURATION_OFFSET) (profile policy) | Where the Device has a Vendor-defined configuration region, the Device SHOULD return the bytes of a Short Write when the Host reads them back from the region. | TS-WIRE-DISC-043 |
| **DISC-061** | Channel 0 write without data | Required | All devices | OBMF-ICP 1.0.0 §5.3.3 Table 10, §5.15; OBMF-ICP 1.0.0 Errata 1 issue 1 (derived) | If a Channel 0 Short Write request carries no Data byte, the Device SHALL return status 0x06 (Request size not supported) without changing any Channel 0 register. | TS-WIRE-DISC-044 |

### CFG: Configuration and Manufacturing Mode

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **CFG-001** | Channel enable | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65, flow (runtime steps 2a and 5); OBMF-ICP 1.0.0 Errata 1 issues 7 and 8 (derived) | When the Host applies a channel that accepts configuration writes and has a valid configuration with CHANNEL_ENABLE 1, the Device SHALL report CHANNEL_ENABLED 1 and, once ready, HEALTH_STATUS 1. | TS-WIRE-CFG-001 |
| **CFG-002** | Configuration writes are buffered | Required | All devices | OBMF-ICP 1.0.0 §5.15 (runtime configuration step 2) (specification) | When the Host writes CONFIGURATION_DATA without APPLY_CONFIGURATION, the Device SHALL keep running the previously applied configuration. | TS-WIRE-CFG-002 |
| **CFG-003** | Apply configuration | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | When the Host writes 1 to APPLY_CONFIGURATION, the Device SHALL apply the written configuration and report the bit as 0 on every read. | TS-WIRE-CFG-004 |
| **CFG-004** | Valid configuration accepted | Required | All devices | OBMF-ICP 1.0.0 §5.15 (runtime configuration step 4) (specification) | When the Host applies a supported configuration to an enabled channel, the Device SHALL report CONFIGURATION_VALID 1, HEALTH_STATUS 1 and CHANNEL_ERROR_INDICATOR 0. | TS-WIRE-CFG-005 |
| **CFG-005** | Invalid configuration rejected | Required | All devices | OBMF-ICP 1.0.0 §5.15 (manufacturing step 3, runtime step 4); OBMF-ICP 1.0.0 Table 78 (specification) | When the Host applies a configuration that the channel does not support, the Device SHALL report CONFIGURATION_VALID 0, HEALTH_STATUS 3 or 15 and CHANNEL_ERROR_INDICATOR 1. | TS-WIRE-CFG-006 |
| **CFG-006** | Runtime configuration status | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64 (CONFIG_STATUS), flow (runtime step 4); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When a valid apply completes on a locked channel, or on a Device without manufacturing mode, the Device SHALL set RUNTIME_CONFIG_APPLIED to 1. | TS-WIRE-CFG-008 |
| **CFG-007** | Runtime configuration reverts on reset | Required | All devices | OBMF-ICP 1.0.0 §5.15 (runtime configuration step 6); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When a Device Reset completes, the Device SHALL discard the runtime configuration and report the persistent or vendor default configuration. | TS-WIRE-CFG-009 |
| **CFG-008** | Clear channel error | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65, flow (runtime step 5) (specification) | When the Host writes 1 to CLEAR_CHANNEL_ERROR after the cause of a channel error is removed, the Device SHALL clear CHANNEL_ERROR_INDICATOR to 0. | TS-WIRE-CFG-007 |
| **CFG-009** | Channel reset | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65, flow (runtime step 5); OBMF-ICP 1.0.0 Errata 1 issue 8 (specification) | When the Host writes 1 to CHANNEL_RESET, the Device SHALL set CHANNEL_RESET_DONE to 1 when the reset completes. | TS-WIRE-CFG-010 |
| **CFG-010** | Configuration read-back | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issues 7 and 8 (specification) | When the Host reads CONFIGURATION_DATA after a valid apply, the Device SHALL return the bytes the Host wrote to read-write fields. | TS-WIRE-CFG-005 |
| **CFG-011** | Repeated configuration | Required | All devices | OBMF-ICP 1.0.0 §5.15 (profile policy) | The Device SHALL accept 50 consecutive write-and-apply cycles on one channel, each with CONFIGURATION_VALID 1. | TS-WIRE-CFG-012 |
| **CFG-012** | Manufacturing capability flag | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64, flow A.2.a; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | Where MANUF_CONFIG_LOCK_SUPPORTED reads 0, the Device SHALL ignore per-channel and global MANUF_CONFIG_LOCK_COMMIT writes. | TS-WIRE-CFG-014 |
| **CFG-013** | Commit configuration to persistent storage | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Tables 64-65, flow (manufacturing steps 4-6); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host writes 1 to MANUF_CONFIG_LOCK_COMMIT, the Device SHALL set CONFIGURATION_LOCKED to 1 on each channel selected for locking. | TS-WIRE-CFG-024 |
| **CFG-014** | Global lock completion | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64, flow (manufacturing step 7); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When a commit leaves Channel 0 and every channel with CONFIGURATION_LOCKED 1, the Device SHALL set MANUF_CONFIG_LOCKED to 1. | TS-WIRE-CFG-026 |
| **CFG-015** | Persistence across reset | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 (flow A.2.b) (specification) | After a power cycle, the Device SHALL report each committed channel's CONFIGURATION_DATA equal to the bytes committed. | TS-WIRE-CFG-028 |
| **CFG-016** | Lock enforcement | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64 (specification) | While MANUF_CONFIG_LOCKED is 1, the Device SHALL keep the persistent image unchanged when the Host requests a commit. | TS-WIRE-CFG-030 |
| **CFG-017** | Partial lock | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 65, flow (manufacturing step 4) (specification) | The Device SHALL NOT write a channel to persistent storage when the Host did not select it before the commit. | TS-WIRE-CFG-027 |
| **CFG-018** | Producer-only device defaults | Recommended | Option: Producer-only channels | OBMF-ICP 1.0.0 §4.3 (3) (derived) | Where every channel is a Producer channel and pre-configured in manufacturing, the Device SHOULD report CHANNEL_ENABLED 1 and HEALTH_STATUS 1 on each channel after power-up. | TS-WIRE-CFG-017 |
| **CFG-019** | Consumer channel enable handshake | Required | Option: Consumer-role channels | OBMF-ICP 1.0.0 §4.3 (2a) (derived) | While CHANNEL_ENABLED is 0 on a channel with DEVICE_ROLE 1 or 2, the Device SHALL NOT send a request on that channel. | TS-WIRE-CFG-018 |
| **CFG-020** | Storage recovery method | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 (note after the manufacturing flow) (specification) | Where the Device keeps its manufacturing configuration in flash, the Device vendor SHALL provide a method to recover that storage. | TS-WIRE-CFG-038 |
| **CFG-022** | Channel disable reports HEALTH_STATUS 2 | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65, flow (runtime steps 2a and 5); OBMF-ICP 1.0.0 Errata 1 issues 7 and 8 (derived) | When the Host applies an enabled channel that accepts configuration writes without CHANNEL_ENABLE, the Device SHALL report CHANNEL_ENABLED 0 and HEALTH_STATUS 2. | TS-WIRE-CFG-001 |
| **CFG-023** | Buffered write leaves validity bits unchanged | Required | All devices | OBMF-ICP 1.0.0 §5.15 (runtime configuration step 2) (specification) | When the Host writes CONFIGURATION_DATA without APPLY_CONFIGURATION, the Device SHALL keep CONFIGURATION_VALID and HEALTH_STATUS at their previous values. | TS-WIRE-CFG-003 |
| **CFG-024** | RUNTIME_CONFIG_APPLIED is 0 after boot | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64, flow A.2.a; OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | After power-up and before any apply, the Device SHALL report RUNTIME_CONFIG_APPLIED 0. | TS-WIRE-CFG-008 |
| **CFG-025** | Rejected apply leaves RUNTIME_CONFIG_APPLIED unchanged | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When a runtime apply is rejected, the Device SHALL leave RUNTIME_CONFIG_APPLIED as it was. | TS-WIRE-CFG-006 |
| **CFG-026** | RUNTIME_CONFIG_APPLIED clears on reset | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64, flow (runtime step 6) (specification) | When a Device Reset completes, the Device SHALL report RUNTIME_CONFIG_APPLIED 0. | TS-WIRE-CFG-009 |
| **CFG-027** | Clear error is refused while the cause persists | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (derived) | If the cause of a channel error is still present, the Device SHALL keep CHANNEL_ERROR_INDICATOR at 1 after the Host writes 1 to CLEAR_CHANNEL_ERROR. | TS-WIRE-CFG-007 |
| **CFG-028** | CLEAR_CHANNEL_ERROR reads zero after the write | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 8 (specification) | After the Host writes 1 to CLEAR_CHANNEL_ERROR, the Device SHALL report that bit as 0. | TS-WIRE-CFG-015 |
| **CFG-029** | CHANNEL_RESET reads as zero | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | After the Host writes 1 to CHANNEL_RESET, the Device SHALL report that bit as 0 on every read. | TS-WIRE-CFG-010 |
| **CFG-030** | Channel reset leaves other channels unchanged | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #14, §5.15 Table 65 (derived) | When the Host resets one channel, the Device SHALL keep the other channels' CHANNEL_CONTROL and CHANNEL_STATUS unchanged. | TS-WIRE-CFG-011 |
| **CFG-031** | Channel state after CHANNEL_RESET | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 8 (derived) | After CHANNEL_RESET_DONE reads 1, the Device SHALL keep CHANNEL_TYPE, CHANNEL_NUMBER and CONFIG_SIZE of the channel unchanged and report a defined HEALTH_STATUS. | TS-WIRE-CFG-011 |
| **CFG-032** | Read-back between write and apply | Required | All devices | OBMF-ICP 1.0.0 §5.15 (manufacturing step 1, runtime configuration step 2), Table 65; OBMF-ICP 1.0.0 Errata 1 issues 7 and 8 (specification) | When the Host reads CONFIGURATION_DATA after a write and before an apply, the Device SHALL return the applied configuration, not the bytes written. | TS-WIRE-CFG-003 |
| **CFG-033** | Read-only configuration fields ignore writes | Required | All devices | OBMF-ICP 1.0.0 §5.15.2 Tables 76-87 (derived) | If the Host writes to a read-only CONFIGURATION_DATA field, the Device SHALL leave that field unchanged. | TS-WIRE-CFG-013 |
| **CFG-034** | Global commit trigger reads zero | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | The Device SHALL report MANUF_CONFIG_LOCK_COMMIT as 0 on every read of CONFIG_CONTROL. | TS-WIRE-CFG-023 |
| **CFG-035** | Per-channel lock selection persists until commit | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 65, flow (manufacturing step 4); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | While no global commit has occurred, the Device SHALL keep a per-channel MANUF_CONFIG_LOCK_REQUEST selection at 1. | TS-WIRE-CFG-023 |
| **CFG-036** | Per-channel lock request clears after commit | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | After a global commit, the Device SHALL report each per-channel MANUF_CONFIG_LOCK_REQUEST bit as 0. | TS-WIRE-CFG-023 |
| **CFG-037** | MANUF_CONFIG_VALID after the first committed channel | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 flow (manufacturing step 5) (specification) | When a commit locks at least one channel, the Device SHALL set MANUF_CONFIG_VALID to 1. | TS-WIRE-CFG-024 |
| **CFG-038** | Commit with nothing selected locks nothing | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64, flow (manufacturing step 6); OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | When the Host writes MANUF_CONFIG_LOCK_COMMIT while no channel and not Channel 0 is selected, the Device SHALL keep every CONFIGURATION_LOCKED at 0. | TS-WIRE-CFG-025 |
| **CFG-039** | MANUF_CONFIG_LOCKED stays 0 while an item is unlocked | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 flow (manufacturing step 7); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | While Channel 0 or at least one channel has CONFIGURATION_LOCKED 0, the Device SHALL report MANUF_CONFIG_LOCKED 0. | TS-WIRE-CFG-026 |
| **CFG-040** | Device without manufacturing mode boots unvalidated | Required | Option: Device without manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64, flow A.2.a (specification) | Where MANUF_CONFIG_LOCK_SUPPORTED reads 0, the Device SHALL report MANUF_CONFIG_VALID 0 after every power-up. | TS-WIRE-CFG-019 |
| **CFG-041** | Committed channel reports locked after reset | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Tables 64-65, flow A.2.b (derived) | After a power cycle, the Device SHALL report CONFIGURATION_LOCKED 1 and MANUF_CONFIG_VALID 1 for a committed channel. | TS-WIRE-CFG-028 |
| **CFG-042** | MANUF_CONFIG_LOCKED persists across reset | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64, flow (manufacturing step 7) (derived) | After a power cycle, the Device SHALL report MANUF_CONFIG_LOCKED 1 once Channel 0 and every channel have been committed. | TS-WIRE-CFG-028 |
| **CFG-043** | Runtime override allowed after lock | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5, §5.15 Tables 64-65, flow (runtime step 2a); OBMF-ICP 1.0.0 Errata 1 issues 6 and 7 (specification) | While a channel has CONFIGURATION_LOCKED 1 and RUNTIME_CONFIG_SUPPORTED reads 1, the Device SHALL accept a volatile runtime configuration write and apply on it. | TS-WIRE-CFG-032 |
| **CFG-044** | Second commit locks the remaining channel | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 flow (manufacturing steps 4-6) (specification) | When a channel left unselected in an earlier commit is selected and committed, the Device SHALL set CONFIGURATION_LOCKED 1 on it and keep the earlier channel's image. | TS-WIRE-CFG-027 |
| **CFG-046** | Host updates control bits by read-modify-write | Recommended | Option: Host driver | OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | When the Host changes one bit of CHANNEL_SPECIFIC_CONTROL, the Host SHOULD read the byte and write it back with only that bit changed. | TS-DRV-CFG-002 |
| **CFG-047** | Runtime configuration supported without manufacturing mode | Required | Option: Device without manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | Where MANUF_CONFIG_LOCK_SUPPORTED reads 0, the Device SHALL report RUNTIME_CONFIG_SUPPORTED 1. | TS-WIRE-CFG-019 |
| **CFG-048** | Runtime configuration available by default | Required | Option: Runtime configuration supported | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | Where the Device supports runtime configuration and no persistent value was committed, the Device SHALL report RUNTIME_CONFIG_SUPPORTED 1 after power-up. | TS-WIRE-CFG-021 |
| **CFG-049** | Runtime configuration disable is writable while unlocked | Required | Option: Runtime configuration supported | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | While Channel 0 has CONFIGURATION_LOCKED 0 on a Device with manufacturing mode, the Device SHALL take RUNTIME_CONFIG_DISABLE 1 and 0 with an apply, show the result in CONFIG_STATUS bit 2, and keep accepting configuration writes and applies. | TS-WIRE-CFG-021 |
| **CFG-050** | Runtime configuration disable persists with a commit | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | After a power cycle that follows a commit of Channel 0, the Device SHALL report the RUNTIME_CONFIG_DISABLE value that was set at the commit. | TS-WIRE-CFG-029 |
| **CFG-051** | Runtime configuration disable is ignored after lock | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | While Channel 0 has CONFIGURATION_LOCKED 1, the Device SHALL ignore writes to RUNTIME_CONFIG_DISABLE. | TS-WIRE-CFG-033 |
| **CFG-052** | Runtime configuration disabled after lock | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5, §5.15 Table 64, flow (runtime step 2a); OBMF-ICP 1.0.0 Errata 1 issues 6 and 7 (specification) | While an item is locked and its RUNTIME_CONFIG_SUPPORTED reads 0 because RUNTIME_CONFIG_DISABLE was committed, the Device SHALL ignore configuration writes and apply requests for that item. | TS-WIRE-CFG-033 |
| **CFG-053** | Locked without runtime configuration support | Required | Option: Runtime configuration not supported | OBMF-ICP 1.0.0 §5, §5.15 Table 64, flow (runtime step 2a); OBMF-ICP 1.0.0 Errata 1 issues 6 and 7 (specification) | Where RUNTIME_CONFIG_SUPPORTED reads 0 for a locked channel, the Device SHALL ignore configuration writes and apply requests for it. | TS-WIRE-CFG-022 |
| **CFG-054** | Apply persists only on request | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Tables 64-65, flow (manufacturing step 2); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host writes 1 to MANUF_PERSIST_ON_APPLY before an apply on a channel that is not locked, the Device SHALL save the applied configuration without locking the channel. | TS-WIRE-CFG-034 |
| **CFG-055** | Persist on apply clears itself | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64, flow (manufacturing step 2); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When an apply completes, the Device SHALL report MANUF_PERSIST_ON_APPLY as 0 and save no later apply. | TS-WIRE-CFG-034 |
| **CFG-056** | Persist on apply ignored without manufacturing mode | Required | Option: Device without manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | Where MANUF_CONFIG_LOCK_SUPPORTED reads 0, the Device SHALL ignore MANUF_PERSIST_ON_APPLY. | TS-WIRE-CFG-020 |
| **CFG-057** | Persist on apply ignored while locked | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | While MANUF_CONFIG_LOCKED is 1, the Device SHALL ignore MANUF_PERSIST_ON_APPLY. | TS-WIRE-CFG-030 |
| **CFG-058** | Persist on apply keeps a locked channel image | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host applies with MANUF_PERSIST_ON_APPLY set, the Device SHALL NOT overwrite the persistent configuration of a channel with CONFIGURATION_LOCKED 1. | TS-WIRE-CFG-031 |
| **CFG-059** | Commit stores the applied Channel 0 configuration | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host writes MANUF_CONFIG_LOCK_COMMIT after selecting Channel 0, the Device SHALL write the applied Channel 0 configuration to persistent storage and lock it. | TS-WIRE-CFG-029 |
| **CFG-060** | Channel 0 apply bit reads as zero | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host writes 1 to CONFIG_CONTROL APPLY_CONFIGURATION, the Device SHALL apply the buffered Channel 0 values and report the bit as 0 on every read. | TS-WIRE-CFG-004 |
| **CFG-061** | Channel reset reapplies the persistent configuration | Recommended | All devices | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 8 (specification) | When CHANNEL_RESET_DONE reads 1, the Device SHOULD report the persistent configuration of the channel, or the default configuration when none exists. | TS-WIRE-CFG-016 |
| **CFG-062** | Host restarts an interrupted configuration sequence | Required | Option: Host driver | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 8 (specification) | If a sequence of configuration writes is interrupted, the Host SHALL restart the sequence from the beginning or reset the channel. | TS-DRV-CFG-001 |
| **CFG-063** | Persist on apply stores the Channel 0 configuration | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host writes 1 to MANUF_PERSIST_ON_APPLY before a Channel 0 apply while Channel 0 is not locked, the Device SHALL save the applied Channel 0 configuration. | TS-WIRE-CFG-035 |
| **CFG-064** | Persist on apply clears on reset | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When a Device Reset completes, the Device SHALL discard a MANUF_PERSIST_ON_APPLY request that no apply has used. | TS-WIRE-CFG-036 |
| **CFG-065** | Rejected apply is not saved | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64, flow (manufacturing step 2); OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | When the Host applies a configuration that the channel rejects with MANUF_PERSIST_ON_APPLY set, the Device SHALL NOT save that configuration. | TS-WIRE-CFG-037 |
| **CFG-066** | Channel 0 lock selection holds until the commit | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | After the Host writes 1 to CONFIG_CONTROL MANUF_CONFIG_LOCK_REQUEST, the Device SHALL report the bit as 1 until the commit. | TS-WIRE-CFG-039 |
| **CFG-067** | Commit locks Channel 0 | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When the Host commits with Channel 0 selected, the Device SHALL set CONFIGURATION_LOCKED of Channel 0 (CONFIG_STATUS bit 6) to 1. | TS-WIRE-CFG-040 |
| **CFG-068** | Channel 0 configuration valid after apply | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | When a valid Channel 0 apply completes, the Device SHALL report CONFIGURATION_VALID (CONFIG_STATUS bit 5) as 1. | TS-WIRE-CFG-041 |
| **CFG-069** | Channel runtime configuration disable | Required | Option: Runtime configuration supported | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issues 7 and 8 (specification) | When the Host applies RUNTIME_CONFIG_DISABLE on an unlocked runtime-capable channel in manufacturing mode, the Device SHALL report RUNTIME_CONFIG_SUPPORTED as 0 until an apply without the disable. | TS-WIRE-CFG-042 |
| **CFG-070** | Apply to an unlocked channel leaves APPLIED at 0 | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | On a Device with manufacturing mode, a valid apply to a channel that is not locked SHALL leave RUNTIME_CONFIG_APPLIED at 0. | TS-WIRE-CFG-043 |
| **CFG-071** | Channel 0 apply sets RUNTIME_CONFIG_APPLIED | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 64; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | On a Device with manufacturing mode, a valid apply to Channel 0 SHALL set RUNTIME_CONFIG_APPLIED to 1, whether or not Channel 0 is locked. | TS-WIRE-CFG-044 |
| **CFG-072** | Configuration valid after boot | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 flow (reset / boot step 2b); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | After power-up, the Device SHALL report CONFIGURATION_VALID 1 for Channel 0 and for each channel whose persistent configuration it loaded. | TS-WIRE-CFG-045 |
| **CFG-073** | Enable and disable need runtime configuration | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 flow (runtime steps 2a and 5); OBMF-ICP 1.0.0 Errata 1 issues 6 and 7 (specification) | Where RUNTIME_CONFIG_SUPPORTED reads 0 for a locked channel, the Device SHALL ignore an apply that changes CHANNEL_ENABLE of that channel. | TS-WIRE-CFG-046 |
| **CFG-074** | Channel reset needs no runtime configuration | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 65, flow (runtime step 5); OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | While a channel is enabled, the Device SHALL accept CHANNEL_RESET whether RUNTIME_CONFIG_SUPPORTED reads 0 or 1 for that channel. | TS-WIRE-CFG-047 |
| **CFG-075** | Clear error needs no runtime configuration | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 65, flow (runtime step 5); OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | While a channel is enabled, the Device SHALL accept CLEAR_CHANNEL_ERROR whether RUNTIME_CONFIG_SUPPORTED reads 0 or 1 for that channel. | TS-WIRE-CFG-048 |
| **CFG-076** | Channel specific control needs no runtime configuration | Required | Option: Manufacturing mode | OBMF-ICP 1.0.0 §5.15 Table 65, flow (runtime step 5); OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | While a channel is enabled, the Device SHALL accept writes to CHANNEL_SPECIFIC_CONTROL whether RUNTIME_CONFIG_SUPPORTED reads 0 or 1 for that channel. | TS-WIRE-CFG-049 |

### MMIO: MMIO Channel (incl. TPM and RTC)

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **MMIO-001** | Short read | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3, §5.3.1, §5.3.2, Tables 5, 8, 9 (specification) | When the Device receives a Short Read request for N bytes inside the MMIO window, the Device SHALL return status 0x00 (Success) with exactly N bytes of MMIO data. | TS-WIRE-MMIO-001 |
| **MMIO-002** | Short write | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.3, §5.3.4, Tables 10, 11; OBMF-ICP 1.0.0 Errata 1 issue 1 (specification) | When the Device receives a Short Write request with N data bytes (Size = N + 6), the Device SHALL store the N bytes at the 32-bit address and return status 0x00 (Success). | TS-WIRE-MMIO-003 |
| **MMIO-003** | Long read | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.5, §5.3.6, Tables 12, 13 (specification) | When the Device receives a Long Read request for N bytes inside the MMIO window, the Device SHALL return status 0x00 (Success) with exactly N bytes of MMIO data. | TS-WIRE-MMIO-002 |
| **MMIO-004** | Long write | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.7, §5.3.8, Tables 14, 15; OBMF-ICP 1.0.0 Errata 1 issue 1 (specification) | When the Device receives a Long Write request with N data bytes (Size = N + 10), the Device SHALL store the N bytes at the 64-bit address and return status 0x00 (Success). | TS-WIRE-MMIO-004 |
| **MMIO-005** | All four transactions supported | Recommended | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 Table 5 (specification) | The Device SHOULD support Short Read, Short Write, Long Read and Long Write on an MMIO channel. | TS-WIRE-MMIO-021 |
| **MMIO-006** | Read and write size bounds | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.2 Table 75; OBMF-ICP 1.0.0 §5.2 Table 4; OBMF-ICP 1.0.0 Errata 1 issue 1 (derived) | If a read length exceeds MAX_MMIO_READ_SIZE or a write data length exceeds MAX_MMIO_WRITE_SIZE, the Device SHALL return status 0x06 (Request size not supported). | TS-WIRE-MMIO-005 |
| **MMIO-007** | Address out of range | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 Table 7; OBMF-ICP 1.0.0 §5.15.2 Table 75 (specification) | If an MMIO request addresses any byte outside the MMIO window, the Device SHALL return status 0x40 (Address out of range). | TS-WIRE-MMIO-006 |
| **MMIO-008** | Access denied | Optional | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 Table 7 (specification) | Where the Device restricts an MMIO address range by privilege level, the Device MAY answer an access to that range with status 0x41 (Access denied for privilege level). | TS-WIRE-MMIO-024 |
| **MMIO-009** | MMIO window configuration | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.2 Table 75 (specification) | The Device SHALL keep MMIO_WINDOW_BASE_ADDRESS and MMIO_WINDOW_SIZE unchanged when the Host writes to them. | TS-WIRE-MMIO-008 |
| **MMIO-010** | Sticky access error | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.1 Table 66 (specification) | When an MMIO request fails with status 0x40 (Address out of range), the Device SHALL set MMIO_ACCESS_ERROR and keep it set through later successful requests. | TS-WIRE-MMIO-009 |
| **MMIO-011** | Data integrity | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 (derived) | After the Device accepts an MMIO write, the Device SHALL return the written bytes on a read of the same addresses. | TS-WIRE-MMIO-012 |
| **MMIO-012** | Device-initiated MMIO requests | Optional | Channel: MMIO | OBMF-ICP 1.0.0 §5.3, Table 6 (specification) | The Device MAY send an MMIO request to the Host on an MMIO channel. | TS-WIRE-MMIO-025 |
| **MMIO-015** | Failed read omits the data field | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.2 Table 9; OBMF-ICP 1.0.0 §5.3.6 Table 13 (specification) | If an MMIO read fails, the Device SHALL omit the data field from the response. | TS-WIRE-MMIO-007 |
| **MMIO-016** | Short write data length from Size | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.3 Table 10; OBMF-ICP 1.0.0 §5.1 Table 3; OBMF-ICP 1.0.0 Errata 1 issue 1 (specification) | The Device SHALL take the data length of a Short Write request as Size minus 6 bytes. | TS-WIRE-MMIO-003 |
| **MMIO-017** | Long write data length from Size | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.7 Table 14; OBMF-ICP 1.0.0 §5.1 Table 3; OBMF-ICP 1.0.0 Errata 1 issue 1 (specification) | The Device SHALL take the data length of a Long Write request as Size minus 10 bytes. | TS-WIRE-MMIO-004 |
| **MMIO-018** | Transfer at the size maximum succeeds | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.2 Table 75 (specification) | The Device SHALL accept a read of MAX_MMIO_READ_SIZE bytes and a write of MAX_MMIO_WRITE_SIZE data bytes. | TS-WIRE-MMIO-005 |
| **MMIO-019** | Size limits follow applied configuration | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.2 Table 75; OBMF-ICP 1.0.0 §5.15 runtime configuration flow (derived) | After the Host applies new MAX_MMIO_READ_SIZE and MAX_MMIO_WRITE_SIZE values, the Device SHALL enforce the applied values. | TS-WIRE-MMIO-011 |
| **MMIO-020** | Rejected write leaves memory unchanged | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.3, §5.3.7, Table 7 (derived) | If an MMIO write fails, the Device SHALL NOT change any byte of the MMIO window. | TS-WIRE-MMIO-006 |
| **MMIO-021** | Access error clears through CLEAR_STATUS | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.1 Table 66 (specification) | When the Host writes 1 to CLEAR_STATUS in MMIO_CONTROL, the Device SHALL clear MMIO_ACCESS_ERROR. | TS-WIRE-MMIO-009 |
| **MMIO-022** | Window ready status | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.1 Table 66; OBMF-ICP 1.0.0 §5.15 Table 65 (specification) | While an MMIO channel is enabled with a valid applied configuration, the Device SHALL report MMIO_WINDOW_READY as 1. | TS-WIRE-MMIO-010 |
| **MMIO-023** | Window size error status | Recommended | Channel: MMIO | OBMF-ICP 1.0.0 §5.15.1 Table 66; OBMF-ICP 1.0.0 §5.15.2 Table 75 (profile policy) | If MMIO_WINDOW_SIZE is smaller than MAX_MMIO_READ_SIZE or MAX_MMIO_WRITE_SIZE, the Device SHOULD set MMIO_WINDOW_SIZE_ERROR. | TS-WIRE-MMIO-022 |
| **MMIO-024** | MMIO configuration size | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 §5.15.2 Table 75 (derived) | The Device SHALL report CONFIG_SIZE 12 for an MMIO channel. | TS-WIRE-MMIO-008 |
| **MMIO-025** | Truncated MMIO request | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 Tables 8, 10, 12, 14; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If an MMIO request is shorter than its transaction needs, the Device SHALL return status 0x06 (Request size not supported) and leave the MMIO window unchanged. | TS-WIRE-MMIO-013 |
| **MMIO-026** | Reserved MMIO transaction types | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 Table 5; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If an MMIO request carries transaction type 4 to 7, the Device SHALL return status 0x01 (Invalid command or parameter) and leave the MMIO window unchanged. | TS-WIRE-MMIO-014 |
| **MMIO-027** | Reserved MMIO header bits set | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 Table 5 (derived) | If an MMIO request sets a reserved header bit, the Device SHALL return status 0x01 (Invalid command or parameter). | TS-WIRE-MMIO-015 |
| **MMIO-028** | Zero read length | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.1 Table 8; OBMF-ICP 1.0.0 §5.3.5 Table 12 (derived) | If an MMIO read request has Read Length 0, the Device SHALL return status 0x06 (Request size not supported). | TS-WIRE-MMIO-016 |
| **MMIO-029** | Short and Long Read agree | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.1, §5.3.5 (derived) | The Device SHALL return the same bytes for a Short Read and a Long Read of the same range. | TS-WIRE-MMIO-017 |
| **MMIO-030** | Any alignment and length | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.1 Table 8, §5.3.5 Table 12 (derived) | The Device SHALL accept a read of any length up to MAX_MMIO_READ_SIZE at any address inside the MMIO window. | TS-WIRE-MMIO-018 |
| **MMIO-031** | A 32-bit range does not wrap | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3 Table 7; OBMF-ICP 1.0.0 §5.3.1 Table 8 (derived) | If a Short Read starts below 2^32 and extends past 2^32, the Device SHALL return status 0x40 (Address out of range). | TS-WIRE-MMIO-019 |
| **MMIO-032** | A read changes nothing | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.1, §5.3.2 (derived) | When the Host reads an MMIO address, the Device SHALL NOT change the data at any MMIO address. | TS-WIRE-MMIO-020 |
| **MMIO-033** | Window covers the region map | Recommended | Channel: MMIO | OBMF-ICP 1.0.0 §5.3, §5.15.2 Table 75 (derived) | The Device SHOULD document every MMIO region inside the MMIO window with its address, size and access. | TS-WIRE-MMIO-023 |
| **MMIO-034** | Host leaves an MMIO channel alone | Required | Host driver: MMIO channel | OBMF-ICP 1.0.0 §5.3, §5.15 (profile policy) | When the Host driver binds to a Device that lists an MMIO channel, the Host driver SHALL NOT send a request to that channel before a client accesses its window. | TS-DRV-MMIO-001 |
| **MMIO-035** | Host reads a window range with one Short Read | Recommended | Host driver: MMIO channel | OBMF-ICP 1.0.0 §5.3.1, Tables 8 and 9 (profile policy) | When a client reads N bytes at an offset of the MMIO window through the Host driver, the Host driver SHOULD send one Short Read request for those N bytes at the address MMIO_WINDOW_BASE_ADDRESS plus the offset. | TS-DRV-MMIO-002 |
| **MMIO-036** | Host writes a window range with one Short Write | Recommended | Host driver: MMIO channel | OBMF-ICP 1.0.0 §5.3.3, Tables 10 and 11; OBMF-ICP 1.0.0 Errata 1 issue 1 (profile policy) | When a client writes N bytes at an offset of the MMIO window through the Host driver, the Host driver SHOULD send one Short Write request that carries those N bytes at the address MMIO_WINDOW_BASE_ADDRESS plus the offset. | TS-DRV-MMIO-003 |
| **MMIO-037** | Write without data | Required | Channel: MMIO | OBMF-ICP 1.0.0 §5.3.3 Table 10, §5.3.7 Table 14; OBMF-ICP 1.0.0 Errata 1 issue 1 (derived) | If an MMIO write request carries no Data byte, the Device SHALL return status 0x06 (Request size not supported) and leave the MMIO window unchanged. | TS-WIRE-MMIO-026 |

### GPIO: GPIO Channel

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **GPIO-001** | Configuration entries | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Tables 76, 77 (specification) | The Device SHALL place exactly GPIO_COUNT entries of 50 bytes after the 2-byte GPIO_COUNT field of the GPIO configuration data. | TS-WIRE-GPIO-001 |
| **GPIO-002** | Line names | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device SHALL report each GPIO_NAME as UTF-8 text padded with NUL bytes to 32 bytes. | TS-WIRE-GPIO-003, TS-DRV-GPIO-001 |
| **GPIO-003** | Get values | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1, §5.4.2, Tables 18, 19 (specification) | When the Device receives Get Values for configured input pins, the Device SHALL return the state of each requested pin in request order. | TS-WIRE-GPIO-005, TS-DRV-GPIO-002 |
| **GPIO-004** | Set values | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1 Table 18 (specification) | When the Device receives Set Values with data 0 or 1 for an output pin, the Device SHALL drive that pin Low or High. | TS-WIRE-GPIO-006, TS-DRV-GPIO-003 |
| **GPIO-005** | Multiple entries per message | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4 (unified format), §5.4.1 (derived) | When a Set Values request carries several valid entries, the Device SHALL apply every entry. | TS-WIRE-GPIO-007 |
| **GPIO-006** | Direction | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 §5.4 Table 17; OBMF-ICP 1.0.0 Errata 1 issue 2 (specification) | While GPIO_DIRECTION of a pin is 0x01 (Input), the Device SHALL return status 0x42 (Invalid operation for the GPIO configuration) for a Set Values request that names that pin. | TS-WIRE-GPIO-008, TS-DRV-GPIO-004 |
| **GPIO-007** | Default output | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | When the Device applies a configuration with GPIO_DEFAULT_OUTPUT 0x00 or 0x01 for an output pin, the Device SHALL drive that pin Low or High. | TS-WIRE-GPIO-011, TS-DRV-GPIO-005 |
| **GPIO-008** | Output drive type | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device MAY implement the open-drain (0x01) and open-source (0x02) output drive types of GPIO_OUTPUT_DRIVE_CONFIG. | TS-WIRE-GPIO-040 (manual), TS-DRV-GPIO-010 |
| **GPIO-009** | Bias pull | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device MAY implement pull-up (0x01) and pull-down (0x02) values of GPIO_BIAS_PULL_CONFIG. | TS-WIRE-GPIO-041, TS-DRV-GPIO-011 |
| **GPIO-010** | Drive strength and slew rate | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device MAY implement non-zero GPIO_OUTPUT_DRIVE_STRENGTH and GPIO_SLEW_RATE values. | TS-WIRE-GPIO-042 |
| **GPIO-011** | Input debounce | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device MAY suppress input pulses shorter than GPIO_INPUT_DEBOUNCE_TIME on an input pin. | TS-WIRE-GPIO-044 (manual), TS-DRV-GPIO-012 |
| **GPIO-012** | Output persistence across reset | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77, Figure 11; OBMF-ICP 1.0.0 §5.4 (specification) | The Device MAY keep the Set Values level of an output pin with GPIO_OUTPUT_PERSIST_STATE 1 through a device reset. | TS-WIRE-GPIO-045 (manual), TS-DRV-GPIO-013 |
| **GPIO-013** | Interrupt configuration | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1, Tables 18, 19 (specification) | The Device SHALL accept Set Interrupt Config modes 0 to 5 and return the mode that was set in Get Interrupt Config. | TS-WIRE-GPIO-013, TS-DRV-GPIO-006, TS-DRV-GPIO-007 |
| **GPIO-014** | Interrupt notify with acknowledgement | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1, Table 18 (specification) | Where the Device has an Interrupt IN endpoint, the Device MAY send an Interrupt Notify (command 4) request that names a pin when a configured interrupt condition occurs. | TS-WIRE-GPIO-046 |
| **GPIO-015** | Interrupt notify datagram | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1, Table 18 (specification) | The Device MAY send Interrupt Notify Datagram (command 5) requests, which need no response. | TS-WIRE-GPIO-047 |
| **GPIO-016** | Interrupt during command | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1; USB class spec §6 (derived) | When an interrupt fires while requests are outstanding on other channels, the Device SHALL deliver every response complete, unchanged and in request order. | TS-WIRE-GPIO-014 (manual), TS-DRV-GPIO-008 |
| **GPIO-017** | GPIO status bits | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.1 Table 67 (specification) | While a persistent output state is held, the Device SHALL report OUTPUT_PERSIST_ACTIVE as 1. | TS-WIRE-GPIO-015 |
| **GPIO-018** | GPIO throughput | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.4 (profile policy) | The Device SHOULD sustain the Set Values and Get Values request rates of the budget set for the Device. | TS-WIRE-GPIO-032 |
| **GPIO-019** | GPIO_COUNT upper bound | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 76 (specification) | The Device SHALL report a GPIO_COUNT between 0 and 4096. | TS-WIRE-GPIO-001 |
| **GPIO-020** | Reported indexes are unique | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 §5.15.1 Table 67 (derived) | The Device SHALL report a different GPIO_INDEX for every entry of a valid configuration. | TS-WIRE-GPIO-002 |
| **GPIO-021** | Duplicate index sets INDEX_ERROR | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.1 Table 67 (specification) | When the Host applies a configuration in which two entries have the same GPIO_INDEX, the Device SHALL set INDEX_ERROR. | TS-WIRE-GPIO-016 |
| **GPIO-022** | Reserved index bits set INDEX_ERROR | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.1 Table 67; OBMF-ICP 1.0.0 §5.15.2 Table 77 (derived) | When the Host applies an entry with a non-zero value in GPIO_INDEX bits 15:12, the Device SHALL set INDEX_ERROR. | TS-WIRE-GPIO-016 |
| **GPIO-023** | Index is programmable over 12 bits | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device SHALL accept any unused GPIO_INDEX from 0 to 4095 for an entry. | TS-WIRE-GPIO-017 |
| **GPIO-024** | Reserved GPIO configuration bits read zero | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 Errata 1 issue 2 (specification) | The Device SHALL report 0 in the reserved bits and bytes of a GPIO entry. | TS-WIRE-GPIO-002 |
| **GPIO-025** | Written name reads back | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device SHALL return a written GPIO_NAME, padded with NUL bytes to 32 bytes, when the entry is read after apply. | TS-WIRE-GPIO-004 |
| **GPIO-026** | Names match the board definition | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (profile policy) | The Device SHOULD report GPIO_NAME values equal to the names in the board definition. | TS-WIRE-GPIO-033 |
| **GPIO-027** | Get Values response format | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.2 Table 19 (specification) | The Device SHALL answer Get Values with command 0 in byte 0 and one 2-byte entry for each requested entry. | TS-WIRE-GPIO-005 |
| **GPIO-028** | Set Values response carries command only | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.2 Table 19 (specification) | The Device SHALL answer Set Values and Set Interrupt Config with a payload that holds only the command byte. | TS-WIRE-GPIO-006 |
| **GPIO-029** | Set Values reserved data rejected | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1 Table 18; OBMF-ICP 1.0.0 §5.2 Table 4; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | If Set Values carries data 2 to 15, the Device SHALL return status 0x01 (Invalid command or parameter). | TS-WIRE-GPIO-020 |
| **GPIO-030** | Unsupported index status 0x40 | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4 Table 17 (specification) | If a GPIO request names an index that no entry holds, the Device SHALL return status 0x40 (GPIO index not supported). | TS-WIRE-GPIO-021 |
| **GPIO-031** | Request size limit | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If a GPIO request is larger than MAX_REQUEST_PAYLOAD_SIZE, the Device SHALL return status 0x06 (Request size not supported). | TS-WIRE-GPIO-022 |
| **GPIO-032** | Mixed valid and invalid entries | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4 Table 17; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | If a Set Values request holds one valid entry and one entry with an unconfigured index, the Device SHALL return status 0x43 (Some requested entries failed) and apply the valid entry. | TS-WIRE-GPIO-023 |
| **GPIO-033** | Odd-length GPIO request | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1 Table 18; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If a GPIO request has a Size that is not 1 + 2 x k, the Device SHALL return status 0x01 (Invalid command or parameter) and change no pin. | TS-WIRE-GPIO-024 |
| **GPIO-034** | Reserved GPIO commands | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1 Table 18; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If a GPIO request carries command 6 to 255, the Device SHOULD return status 0x01 (Invalid command or parameter). | TS-WIRE-GPIO-034 |
| **GPIO-035** | Read on output returns 0x42 | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4 Table 17; OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | While GPIO_DIRECTION of a pin is 0x00 (Output), the Device SHALL return status 0x42 (Invalid operation for the GPIO configuration) for a Get Values request that names that pin. | TS-WIRE-GPIO-008 |
| **GPIO-036** | Disabled direction value | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 Errata 1 issue 2 (specification) | The Device MAY accept GPIO_DIRECTION 0x02 (Disabled) for a pin. | TS-WIRE-GPIO-048 |
| **GPIO-037** | Direction change takes effect on apply | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 §5.4 Table 17; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | After the Host applies a changed GPIO_DIRECTION, the Device SHALL accept and reject requests according to the new direction. | TS-WIRE-GPIO-009 |
| **GPIO-038** | Data commands on a Disabled pin | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 §5.4 Table 17; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | If a Get Values, Set Values or Interrupt Config request names a pin with GPIO_DIRECTION 0x02, the Device SHALL return status 0x42 (Invalid operation for the GPIO configuration). | TS-WIRE-GPIO-010 |
| **GPIO-039** | Enumerated values outside Table 77 | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 §5.15 flow step 3; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | If a GPIO entry holds a value that Table 77 does not list for an enumerated field, the Device SHOULD fail apply with CONFIGURATION_VALID 0. | TS-WIRE-GPIO-035 |
| **GPIO-040** | Hi-Z default output | Required | Channel: GPIO; Option: Hi-Z default supported | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 Errata 1 issue 2 (specification) | Where the Device accepts GPIO_DEFAULT_OUTPUT 0x02 (Hi-Z), the Device SHALL leave an output pin undriven after it applies the configuration. | TS-WIRE-GPIO-026 |
| **GPIO-041** | Default output after reset | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77, Figure 11; OBMF-ICP 1.0.0 §5.15 runtime flow step 6; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | After a device reset, the Device SHALL drive an output pin with GPIO_OUTPUT_PERSIST_STATE 0 to the level of its persisted GPIO_DEFAULT_OUTPUT. | TS-WIRE-GPIO-012, TS-DRV-GPIO-009 |
| **GPIO-042** | Hi-Z default with persistent output | Required | Channel: GPIO; Option: Hi-Z default supported | OBMF-ICP 1.0.0 §5.15.2 Table 77, Figure 11; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | While an output pin has GPIO_OUTPUT_PERSIST_STATE 1 and GPIO_DEFAULT_OUTPUT 0x02, the Device SHALL keep the Set Values level through a device reset. | TS-WIRE-GPIO-027 |
| **GPIO-043** | Bias strength applied or rejected consistently | Optional | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.2 Table 77 (specification) | The Device MAY implement non-zero GPIO_BIAS_PULL_STRENGTH values. | TS-WIRE-GPIO-043 |
| **GPIO-044** | Interrupt not supported status | Required | Channel: GPIO; Option: a pin without interrupt capability | OBMF-ICP 1.0.0 §5.4 Table 17 (specification) | If an interrupt command names a pin that cannot raise interrupts, the Device SHALL return status 0x41 (Interrupt not supported for the GPIO index). | TS-WIRE-GPIO-029 |
| **GPIO-045** | Reserved interrupt modes | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1 Table 18; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If Set Interrupt Config carries mode 6 to 15, the Device SHOULD return status 0x01 (Invalid command or parameter). | TS-WIRE-GPIO-036 |
| **GPIO-046** | Datagram used whenever supported | Required | Channel: GPIO; Option: datagram notifications | OBMF-ICP 1.0.0 §5.4.1 (specification) | Where the Device supports Interrupt Notify Datagram on a GPIO channel, the Device SHALL send every interrupt notification of that channel as command 5. | TS-WIRE-GPIO-030 |
| **GPIO-047** | Notifications over Interrupt IN | Required | Channel: GPIO; Option: Interrupt endpoints | OBMF-ICP 1.0.0 §5.4.1; USB class spec §5.3.4, §6 (specification) | Where an Interrupt IN endpoint is present and the GPIO channel uses it, the Device SHALL send each GPIO interrupt notification over the Interrupt IN endpoint. | TS-WIRE-GPIO-031 |
| **GPIO-048** | Notify entry data is zero | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.4.1 Table 18 (specification) | The Device SHALL set the data bits 15:12 of every entry of an Interrupt Notify or Interrupt Notify Datagram request to 0. | TS-WIRE-GPIO-025 |
| **GPIO-049** | Interrupt pending status | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.1 Table 67 (profile policy) | While an interrupt notification is pending, the Device SHOULD report INTERRUPT_PENDING as 1. | TS-WIRE-GPIO-037 |
| **GPIO-050** | Index error clears through CLEAR_STATUS | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.1 Table 67 (derived) | When the Host writes 1 to CLEAR_STATUS in GPIO_CONTROL, the Device SHALL clear INDEX_ERROR. | TS-WIRE-GPIO-018 |
| **GPIO-051** | Reserved GPIO status bits read zero | Required | Channel: GPIO | OBMF-ICP 1.0.0 §5.15.1 Table 67 (specification) | The Device SHALL report 0 in GPIO_STATUS bits 7:3 and in GPIO_CONTROL bits 7:1. | TS-WIRE-GPIO-019 |
| **GPIO-052** | Channel reset restores default outputs | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.15 Table 65, Table 77; OBMF-ICP 1.0.0 Errata 1 issue 8 (derived) | When CHANNEL_RESET completes on a GPIO channel, the Device SHOULD drive each output pin with GPIO_OUTPUT_PERSIST_STATE 0x00 at its GPIO_DEFAULT_OUTPUT level. | TS-WIRE-GPIO-038 |
| **GPIO-053** | Persistent output survives channel reset | Recommended | Channel: GPIO | OBMF-ICP 1.0.0 §5.15 Table 65, Table 77; OBMF-ICP 1.0.0 Errata 1 issues 2 and 8 (derived) | When CHANNEL_RESET completes on a GPIO channel, the Device SHOULD keep the Set Values level of each output pin with GPIO_OUTPUT_PERSIST_STATE 0x01. | TS-WIRE-GPIO-039 (manual) |
| **GPIO-054** | Hi-Z default after device reset | Required | Channel: GPIO; Option: Hi-Z default supported | OBMF-ICP 1.0.0 §5.15.2 Table 77, Figure 11; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | After a device reset, the Device SHALL leave an output pin with GPIO_OUTPUT_PERSIST_STATE 0 undriven when its persisted GPIO_DEFAULT_OUTPUT is 0x02. | TS-WIRE-GPIO-028 |

### SER: Serial (UART) Channel

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **SER-001** | Line configuration | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15.2 Table 78 (specification) | The Device SHALL accept a Serial configuration with UART_SPEED_HZ, UART_DATA_BITS, UART_STOP_BITS, UART_PARITY and UART_FLOW_CONTROL and read the values back. | TS-WIRE-SER-001, TS-DRV-SER-001 |
| **SER-002** | Baud rate accuracy | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15.2 Table 78 (profile policy) | The Device SHALL generate each UART_SPEED_HZ rate that it accepts with a bit time within 2 percent of 1 / UART_SPEED_HZ. | TS-WIRE-SER-003 (manual), TS-DRV-SER-002 (manual) |
| **SER-003** | Unsupported line settings | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15.2 Table 78; OBMF-ICP 1.0.0 §5.15 flow step 3 (specification) | If a configuration selects a baud rate, stop-bit count, parity or flow control that the device config does not list, the Device SHALL fail apply with CONFIGURATION_VALID 0. | TS-WIRE-SER-004, TS-DRV-SER-003 |
| **SER-004** | Transmit | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1, §5.5.2, Tables 22, 23 (specification) | When the Device receives a Serial request with Character Count N that it can take completely, the Device SHALL return ACK with Accepted Character Count N. | TS-WIRE-SER-005, TS-DRV-SER-004 |
| **SER-005** | Partial accept | Required | Channel: Serial; Option: Flow control with an agent peer | OBMF-ICP 1.0.0 §5.5.2 Table 23, Figure 13; OBMF-ICP 1.0.0 Errata 1 issue 3 (specification) | If the Device cannot take all N characters of a Serial request, the Device SHALL return NACK with an Accepted Character Count below N. | TS-WIRE-SER-006 |
| **SER-006** | Character count versus size | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.1 Table 3 (derived) | If Character Count differs from Size minus 3, the Device SHALL return status 0x06 (Request size not supported) and transmit no character of that request. | TS-WIRE-SER-007 |
| **SER-007** | Receive path | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5, Table 20 (specification) | The Device SHALL deliver the characters it receives on the UART line to the Host in arrival order without loss. | TS-WIRE-SER-008, TS-DRV-SER-005 |
| **SER-008** | Break | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22 (specification) | When a Serial request has bit 0 (Generate Break) set, the Device SHALL drive a break on the UART line. | TS-WIRE-SER-009, TS-DRV-SER-006 |
| **SER-009** | Overrun and carrier events | Optional | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22 (derived) | The Device MAY report Transmit overrun (operation bit 2) in a request when its UART receive buffer overflows. | TS-WIRE-SER-016, TS-DRV-SER-007 |
| **SER-010** | Line timeout status | Optional | Channel: Serial | OBMF-ICP 1.0.0 §5.5 Table 21 (specification) | Where the Device cannot transmit accepted characters on the serial line, the Device MAY report status 0x40 (line timeout) in the Serial response. | TS-WIRE-SER-018 |
| **SER-011** | Line override | Optional | Channel: Serial | OBMF-ICP 1.0.0 §5.15.1 Table 68 (specification) | The Device MAY drive the RX line or the TX line from RX_STATE or TX_STATE while the matching override enable bit is 1. | TS-WIRE-SER-015 |
| **SER-012** | Serial throughput soak | Recommended | Channel: Serial | OBMF-ICP 1.0.0 §5.5 (profile policy) | The Device SHOULD carry sustained bidirectional Serial traffic at its highest accepted rate without loss or reordering. | TS-WIRE-SER-013, TS-DRV-SER-008 |
| **SER-013** | Line settings take effect on apply | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15 runtime flow steps 2 and 3; OBMF-ICP 1.0.0 §5.15.2 Table 78 (derived) | The Device SHALL change the UART line settings only when the Host applies the configuration. | TS-WIRE-SER-002 (manual) |
| **SER-014** | Unsupported baud rate fails apply | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15.2 Table 78; OBMF-ICP 1.0.0 §5.15 flow step 3 (derived) | If the Device cannot generate UART_SPEED_HZ, the Device SHALL fail apply with CONFIGURATION_VALID 0. | TS-WIRE-SER-004 |
| **SER-015** | Reserved parity and flow-control values | Recommended | Channel: Serial | OBMF-ICP 1.0.0 §5.15.2 Table 78; OBMF-ICP 1.0.0 §5.15 flow step 3 (derived) | If UART_PARITY is 5 to 15 or UART_FLOW_CONTROL is 4 to 15, the Device SHOULD fail apply with CONFIGURATION_VALID 0. | TS-WIRE-SER-012 |
| **SER-016** | Impossible data-bit and stop-bit counts | Recommended | Channel: Serial | OBMF-ICP 1.0.0 §5.15.2 Table 78; OBMF-ICP 1.0.0 §5.15 flow step 3 (derived) | If UART_DATA_BITS or UART_STOP_BITS is 255, the Device SHOULD fail apply with CONFIGURATION_VALID 0. | TS-WIRE-SER-012 |
| **SER-017** | Transmitted characters reach the line in order | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.5.2 Table 23 (specification) | The Device SHALL transmit the characters it accepted on the UART line in the order received. | TS-WIRE-SER-005 |
| **SER-018** | Accepted count 0 NACKs the whole request | Required | Channel: Serial; Option: Flow control with an agent peer | OBMF-ICP 1.0.0 §5.5.2 Table 23; OBMF-ICP 1.0.0 Errata 1 issue 3 (specification) | If the Device rejects a whole Serial request, the Device SHALL return NACK with Accepted Character Count 0. | TS-WIRE-SER-006 |
| **SER-019** | Accepted characters are delivered once | Required | Channel: Serial; Option: Flow control with an agent peer | OBMF-ICP 1.0.0 §5.5.2 Table 23, Figure 13; OBMF-ICP 1.0.0 Errata 1 issue 3 (derived) | The Device SHALL transmit each character it accepted exactly once, including characters of a retried request. | TS-WIRE-SER-006 |
| **SER-020** | Count zero request | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.5.2 Table 23 (derived) | If a Serial request has Character Count 0 and no data, the Device SHALL answer it with status 0x00 (Success) and transmit no character. | TS-WIRE-SER-007 |
| **SER-021** | Serial message sizes | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.5.2 Table 23; OBMF-ICP 1.0.0 §5.1 Table 3 (derived) | The Device SHALL set Size to 3 plus the Character Count in every Serial request it sends, and to 3 in every Serial response. | TS-WIRE-SER-008 |
| **SER-022** | Received data fits the request size limit | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1; OBMF-ICP 1.0.0 §5.15 Table 65 (derived) | The Device SHALL NOT send a Serial request larger than MAX_REQUEST_PAYLOAD_SIZE. | TS-WIRE-SER-008 |
| **SER-023** | Break detected event | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22 (specification) | When the UART line carries a break, the Device SHALL send one request with bit 1 (Break detected) set. | TS-WIRE-SER-009 |
| **SER-024** | Carrier down event | Optional | Channel: Serial; Option: carrier detect | OBMF-ICP 1.0.0 §5.5.1 Table 22 (specification) | Where the Device supports carrier detect, the Device MAY send a request with bit 3 (Carrier down) set when the carrier is lost. | TS-WIRE-SER-017 |
| **SER-025** | Override disabled restores operation | Required | Channel: Serial; Option: line override | OBMF-ICP 1.0.0 §5.15.1 Table 68 (specification) | When both override enable bits are cleared, the Device SHALL return the UART lines to normal transmit and receive operation. | TS-WIRE-SER-011 |
| **SER-026** | SERIAL_CONTROL reads back written bits | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15.1 Table 68 (specification) | The Device SHALL return the value written to SERIAL_CONTROL bits 3:0 when it is read. | TS-WIRE-SER-010 |
| **SER-027** | Reserved serial bits read zero | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15.1 Table 68 (specification) | The Device SHALL report 0 in SERIAL_STATUS and in SERIAL_CONTROL bits 7:4. | TS-WIRE-SER-010 |
| **SER-028** | Device sets reserved serial bits to zero | Recommended | Channel: Serial | OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.5.2 Table 23 (derived) | The Device SHOULD set the reserved bits of byte 0 in every Serial request and response it sends to 0. | TS-WIRE-SER-014 |
| **SER-029** | Serial configuration size | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 §5.15.2 Table 78 (derived) | The Device SHALL report CONFIG_SIZE 7 for a Serial channel. | TS-WIRE-SER-001 |
| **SER-030** | Loopback returns transmitted characters | Required | Channel: Serial; Option: UART peer is a loopback | OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.5.2 Table 23 (derived) | Where the UART TX is wired to RX, the Device SHALL deliver every character it transmits back to the Host as received characters, each once and in order. | TS-WIRE-SER-019, TS-DRV-SER-009 |
| **SER-031** | Peer traffic is independent of transmit traffic | Required | Channel: Serial; Option: UART peer is an agent | OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.5.2 Table 23 (derived) | Where the UART peer is an agent, the Device SHALL deliver every character the agent sends to the Host in arrival order, whether the agent sends fewer, as many or more characters than the Host transmitted. | TS-WIRE-SER-020, TS-DRV-SER-010 |

### I2CC: I2C Controller Channel

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **I2CC-001** | Bus speed | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.2 Table 79 (offset 0x00) (specification) | When the Host writes I2C_CONTROLLER_SPEED = 0, 1, 2 or 3 and sets APPLY_CONFIGURATION, the Device SHALL clock SCL at no more than 100 kHz, 400 kHz, 1 MHz or 3.4 MHz respectively. | TS-WIRE-I2CC-002 (manual) |
| **I2CC-002** | I2C/SMBus read | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26; OBMF-ICP 1.0.0 §5.6.2 Table 28 (specification) | When the Host sends command 0 with address A and Read Length N, the Device SHALL read N bytes from the target at A and return them in the response read data. | TS-WIRE-I2CC-007 (manual), TS-DRV-I2CC-002 |
| **I2CC-003** | I2C/SMBus write | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26; OBMF-ICP 1.0.0 §5.6.2 Table 28 (specification) | When the Host sends command 1 with address A and data D, the Device SHALL write D to the target at A and return a response with Read Length 0 and no read data. | TS-WIRE-I2CC-008 (manual), TS-DRV-I2CC-003 |
| **I2CC-004** | Write-read | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26; OBMF-ICP 1.0.0 §5.6.1 Table 27 (specification) | When the Host sends command 3 with address A, write data W and Read Length N, the Device SHALL write W to the target at A, then read N bytes from it and return them. | TS-WIRE-I2CC-009 (manual), TS-DRV-I2CC-004 |
| **I2CC-005** | SMBus operation mapping | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Write Byte as command 1 with Read Length 0 and a write field of command code plus one data byte, the Device SHALL write both bytes to the target. | TS-WIRE-I2CC-013 (manual), TS-DRV-I2CC-005 |
| **I2CC-006** | SMBus block read | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26; OBMF-ICP 1.0.0 §5.6.2 Table 28; OBMF-ICP 1.0.0 Errata 1 issue 4 (profile policy) | When the Host sends command 2 with Read Length 0 and a write field of one command code, the Device SHALL return the count byte followed by the data bytes the target sent. | TS-WIRE-I2CC-015 (manual), TS-DRV-I2CC-006 |
| **I2CC-007** | PEC passthrough | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 (text after Table 26) (derived) | When the Host extends a write field by one PEC byte, the Device SHALL send that PEC byte to the target unchanged. | TS-WIRE-I2CC-016 (manual), TS-DRV-I2CC-007 |
| **I2CC-008** | NACK handling | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6 Table 25; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | If the target does not acknowledge its address, the Device SHALL return status 0x43 (NACK) with no read data. | TS-WIRE-I2CC-020 (manual), TS-DRV-I2CC-001 |
| **I2CC-009** | Bus timeout | Required | Channel: I2C Controller; Option: bus timeouts supported | OBMF-ICP 1.0.0 §5.6 Table 25; OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | If a target holds SCL low longer than SCL_LOW_TIMEOUT_MS or SDA low longer than SDA_LOW_TIMEOUT_MS, the Device SHALL return status 0x40 (SMBus/I2C timeout) with no read data. | TS-WIRE-I2CC-026 (manual), TS-DRV-I2CC-012 |
| **I2CC-010** | Arbitration lost and bus busy | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6 Table 25; OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When the Device loses arbitration during a transaction, the Device SHALL return status 0x41 (Arbitration lost) with no read data. | TS-WIRE-I2CC-022 (manual), TS-DRV-I2CC-010 |
| **I2CC-011** | Transfer length bounds | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.2 Table 4; OBMF-ICP 1.0.0 §5.15 Table 65 (derived) | If the payload of an I2C write request exceeds MAX_REQUEST_PAYLOAD_SIZE, the Device SHALL return status 0x06 (Request size not supported). | TS-WIRE-I2CC-018 (manual), TS-DRV-I2CC-008 |
| **I2CC-012** | Data integrity | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6 (derived) | The Device SHALL return, unchanged, data that the Host wrote to a target through the same channel. | TS-WIRE-I2CC-017, TS-DRV-I2CC-009 |
| **I2CC-013** | Bus recovery | Required | Option: I2C bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | Where BUS_RECOVERY_SUPPORTED = 1, when the Host writes 1 to TRIGGER_BUS_RECOVERY while a target holds SDA low, the Device SHALL set BUS_RECOVERY_SUCCESS after it frees SDA. | TS-WIRE-I2CC-034 (manual) |
| **I2CC-014** | Automatic bus recovery | Required | Option: I2C auto bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | Where AUTO_BUS_RECOVERY_SUPPORTED = 1, when AUTO_BUS_RECOVERY_ENABLE = 1 and SDA stays low past SDA_LOW_TIMEOUT_MS, the Device SHALL start bus recovery without a Host request. | TS-WIRE-I2CC-038 (manual) |
| **I2CC-015** | Manual bus override | Required | Option: I2C bus override | OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 §5.15.2 Table 79 (specification) | Where BUS_OVERRIDE_SUPPORTED = 1, while SDA_OVERRIDE_ENABLE = 1, the Device SHALL drive SDA to the level in SDA_STATE (0 low, 1 released). | TS-WIRE-I2CC-040 (manual) |
| **I2CC-016** | Capability bits are truthful | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (derived) | The Device SHALL set each of BUS_RECOVERY_SUPPORTED, AUTO_BUS_RECOVERY_SUPPORTED and BUS_OVERRIDE_SUPPORTED to 1 only if the feature works. | TS-WIRE-I2CC-004 |
| **I2CC-017** | Timeout status bits | Required | Channel: I2C Controller; Option: bus timeouts supported | OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When SDA stays low past SDA_LOW_TIMEOUT_MS, the Device SHALL hold SDA_LOW_TIMEOUT at 1 until the Host writes 1 to CLEAR_STATUS. | TS-WIRE-I2CC-030 (manual) |
| **I2CC-018** | SMBus Host Notify | Required | Option: SMBus Host Notify | OBMF-ICP 1.0.0 §5.6.1 Table 26 (command 4, bytes 1, 3:2, N:4); OBMF-ICP 1.0.0 Table 27; OBMF-ICP 1.0.0 Errata 1 issue 4 (specification) | Where SMBUS_HOST_NOTIFY_SUPPORTED is 1, when a target sends a Host Notify, the Device SHALL send a request on Bulk IN with command 4, the target address and the 16-bit device status. | TS-WIRE-I2CC-042 (manual) |
| **I2CC-019** | SMBALERT# via GPIO | Required | Option: SMBALERT# | OBMF-ICP 1.0.0 §5.6.1 (text after Table 26); OBMF-ICP 1.0.0 §5.4.1 (specification) | Where SMBALERT# is used, when SMBALERT# is asserted, the Device SHALL send a GPIO Interrupt Notify on the GPIO channel. | TS-WIRE-I2CC-044 (manual) |
| **I2CC-020** | I2C throughput | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6 (profile policy) | The Device SHALL sustain the read and write throughput budget set for the Device at each supported speed. | TS-WIRE-I2CC-025, TS-DRV-I2CC-011 (manual) |
| **I2CC-021** | Reserved speed codes are rejected | Recommended | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 §5.15 Table 65 and configuration flow; OBMF-ICP 1.0.0 Errata 1 issue 9 (derived) | If the Host applies an I2C_CONTROLLER_SPEED in the reserved range 4 to 255, the Device SHOULD set CONFIGURATION_VALID = 0. | TS-WIRE-I2CC-047 |
| **I2CC-022** | Response header reserved bits are zero | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.2 Table 28 (specification) | When the Device answers an I2C Controller request, the Device SHALL set response byte 0 bit 7 and response byte 3 to 0. | TS-WIRE-I2CC-011 |
| **I2CC-023** | Response command field echoes the request | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.2 Table 28; OBMF-ICP 1.0.0 §5.6.1 Table 26 (derived) | When the Device answers an I2C Controller request with status 0x00 (Success), the Device SHALL set the response command field to the request command. | TS-WIRE-I2CC-011 |
| **I2CC-024** | Response Read Length matches the data returned | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.2 Table 28 (specification) | When the Device returns read data, the Device SHALL set response bytes 2:1 to the number of bytes in the read data field. | TS-WIRE-I2CC-007 (manual) |
| **I2CC-025** | Reserved commands 5 to 127 are invalid | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | When the Host sends an I2C Controller command in the range 5 to 127, the Device SHALL return status 0x01 (Invalid command or parameter). | TS-WIRE-I2CC-019 (manual) |
| **I2CC-026** | Control register reserved bit reads as 0 | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.1 Table 69 (specification) | When the Host writes 0 to I2C_CONTROLLER_CONTROL bit 7, the Device SHALL return 0 in that bit on read. | TS-WIRE-I2CC-006 (manual) |
| **I2CC-027** | Status register reserved bits read as 0 | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.1 Table 69 (specification) | The Device SHALL return 0 in I2C_CONTROLLER_STATUS bits 7:4 on every read. | TS-WIRE-I2CC-006 (manual) |
| **I2CC-028** | CLEAR_STATUS clears recovery status bits | Required | Option: I2C bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69 (Sticky status; CLEAR_STATUS) (specification) | When the Host writes 1 to CLEAR_STATUS, the Device SHALL clear BUS_RECOVERY_SUCCESS and BUS_RECOVERY_FAILED. | TS-WIRE-I2CC-037 (manual) |
| **I2CC-029** | Configuration size is 7 bytes | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15 Table 65 (CONFIG_SIZE); OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (derived) | The Device SHALL report CONFIG_SIZE = 7 in the I2C Controller channel common header. | TS-WIRE-I2CC-001 |
| **I2CC-030** | Filter, timeout and retry fields default to 0 | Recommended | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (profile policy) | After a power cycle and before any configuration write, the Device SHOULD report 0 in GLITCH_FILTER_WIDTH_NS, SCL_LOW_TIMEOUT_MS, SDA_LOW_TIMEOUT_MS and ARBITRATION_RETRIES. | TS-WIRE-I2CC-048 |
| **I2CC-031** | Glitch filter width round trip | Required | Channel: I2C Controller; Option: glitch filter supported | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When the Host writes a 16-bit GLITCH_FILTER_WIDTH_NS at offset 0x02 and applies it, the Device SHALL read back the value written. | TS-WIRE-I2CC-032 |
| **I2CC-032** | Timeout and retry fields round trip | Required | Channel: I2C Controller; Option: bus timeouts supported | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When the Host writes SCL_LOW_TIMEOUT_MS, SDA_LOW_TIMEOUT_MS and ARBITRATION_RETRIES at offsets 0x04 to 0x06 and applies them, the Device SHALL read back the values written. | TS-WIRE-I2CC-027 |
| **I2CC-033** | SCL low timeout limit | Required | Channel: I2C Controller; Option: bus timeouts supported | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 §5.6 Table 25; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When a target holds SCL low longer than SCL_LOW_TIMEOUT_MS, the Device SHALL report the timeout status 0x40 (SMBus/I2C timeout) to the Host. | TS-WIRE-I2CC-028 (manual) |
| **I2CC-034** | SDA low timeout limit | Required | Channel: I2C Controller; Option: bus timeouts supported | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 §5.6 Table 25; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When a target holds SDA low longer than SDA_LOW_TIMEOUT_MS after a transaction completes or aborts, the Device SHALL report the timeout status 0x40 (SMBus/I2C timeout) to the Host. | TS-WIRE-I2CC-029 (manual) |
| **I2CC-035** | SCL_LOW_TIMEOUT status bit is sticky | Required | Channel: I2C Controller; Option: bus timeouts supported | OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When SCL stays low past SCL_LOW_TIMEOUT_MS, the Device SHALL hold SCL_LOW_TIMEOUT at 1 until the Host writes 1 to CLEAR_STATUS. | TS-WIRE-I2CC-030 (manual) |
| **I2CC-036** | Arbitration retries exhausted returns 0x41 | Required | Channel: I2C Controller; Option: multi-controller arbitration supported | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 §5.6 Table 25; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | When arbitration is lost on every attempt and the retries allowed by ARBITRATION_RETRIES are used up, the Device SHALL return status 0x41 (Arbitration lost). | TS-WIRE-I2CC-031 (manual) |
| **I2CC-037** | Arbitration won within the retry limit | Required | Channel: I2C Controller; Option: multi-controller arbitration supported | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (derived) | When arbitration is lost fewer times than ARBITRATION_RETRIES allows, the Device SHALL complete the transaction with status 0x00 (Success). | TS-WIRE-I2CC-031 (manual) |
| **I2CC-038** | Glitch filter suppresses narrow spikes | Required | Channel: I2C Controller; Option: glitch filter supported | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | Where GLITCH_FILTER_WIDTH_NS is non-zero, the Device SHALL suppress spikes on SDA and SCL no wider than GLITCH_FILTER_WIDTH_NS. | TS-WIRE-I2CC-033 (manual) |
| **I2CC-039** | No automatic recovery when disabled | Required | Option: I2C auto bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | While AUTO_BUS_RECOVERY_ENABLE = 0, the Device SHALL NOT start bus recovery after an SDA low timeout. | TS-WIRE-I2CC-039 (manual) |
| **I2CC-040** | Bus busy returns 0x42 | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6 Table 25 (specification) | If another controller holds the bus when the Host sends a request, the Device SHALL return status 0x42 (Bus busy) with no read data. | TS-WIRE-I2CC-023 (manual) |
| **I2CC-041** | Device stays responsive after a timeout | Required | Channel: I2C Controller; Option: bus timeouts supported | OBMF-ICP 1.0.0 §3.2 Table 1 #14; OBMF-ICP 1.0.0 §5.6 Table 25 (specification) | After a transaction ends with status 0x40 (SMBus/I2C timeout), the Device SHALL continue to answer requests on Channel 0. | TS-WIRE-I2CC-024 (manual) |
| **I2CC-042** | Write-read sends STOP when bit 7 is clear | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26 (Send STOP between transactions) (profile policy) | When the Host sends command 3 with byte 0 bit 7 = 0, the Device SHALL send a STOP between the write phase and the read phase. | TS-WIRE-I2CC-010 (manual) |
| **I2CC-043** | Write-read sends no STOP when bit 7 is set | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26 (Send STOP between transactions) (profile policy) | When the Host sends command 3 with byte 0 bit 7 = 1, the Device SHALL NOT send a STOP between the write phase and the read phase. | TS-WIRE-I2CC-010 (manual) |
| **I2CC-044** | Data NACK returns 0x43 | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6 Table 25; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | If the target does not acknowledge a data byte, the Device SHALL return status 0x43 (NACK) with no read data. | TS-WIRE-I2CC-021 (manual) |
| **I2CC-045** | Bus is idle after a NACK | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6 Table 25 (derived) | After returning status 0x43 (NACK), the Device SHALL leave SDA and SCL released. | TS-WIRE-I2CC-021 (manual) |
| **I2CC-046** | PEC byte on read is returned unchanged | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 (text after Table 26) (derived) | When the Host extends a Read Length by one PEC byte, the Device SHALL return the PEC byte the target sent unchanged. | TS-WIRE-I2CC-016 (manual) |
| **I2CC-047** | Block read with PEC | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26 (Read Length); OBMF-ICP 1.0.0 §5.6.1 Table 27 (profile policy) | When the Host sends command 2 with Read Length 1, the Device SHALL read one byte more than the count byte and the data bytes, and return it. | TS-WIRE-I2CC-015 (manual) |
| **I2CC-048** | Block write-block read process call | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27 (Block Write-Block Read Process Call); OBMF-ICP 1.0.0 Errata 1 issue 4 (profile policy) | When the Host sends command 2 with a write field of command code, count and data, the Device SHALL write that field and then return the block the target sent. | TS-WIRE-I2CC-015 (manual) |
| **I2CC-049** | SMBus Quick Command write | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus address-only write as command 1 with Read Length 0 and no write data, the Device SHALL generate START, the address with R/W = 0, STOP. | TS-WIRE-I2CC-012 (manual) |
| **I2CC-050** | SMBus Quick Command read | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus address-only read as command 0 with Read Length 0 and no write data, the Device SHALL generate START, the address with R/W = 1, STOP. | TS-WIRE-I2CC-012 (manual) |
| **I2CC-051** | SMBus Send Byte | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Send Byte as command 1 with Read Length 0 and one data byte, the Device SHALL generate START, the address with R/W = 0, the data byte, STOP. | TS-WIRE-I2CC-012 (manual) |
| **I2CC-052** | SMBus Receive Byte | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Receive Byte as command 0 with Read Length 1 and no write data, the Device SHALL generate START, the address with R/W = 1, one data byte, STOP. | TS-WIRE-I2CC-012 (manual) |
| **I2CC-053** | SMBus Write Word | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Write Word as command 1 with Read Length 0 and a write field of command code plus two data bytes, the Device SHALL generate START, the address with R/W = 0, the command code, two data bytes, STOP. | TS-WIRE-I2CC-013 (manual) |
| **I2CC-054** | SMBus Read Byte | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Read Byte as command 3 with Read Length 1 and a write field of one command code, the Device SHALL generate a write of the command code followed by a read of one byte. | TS-WIRE-I2CC-014 (manual) |
| **I2CC-055** | SMBus Read Word | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Read Word as command 3 with Read Length 2 and a write field of one command code, the Device SHALL generate a write of the command code followed by a read of two bytes. | TS-WIRE-I2CC-014 (manual) |
| **I2CC-056** | SMBus Process Call | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Process Call as command 3 with Read Length 2 and a write field of command code plus two data bytes, the Device SHALL generate a write of the command code and two data bytes followed by a read of two bytes. | TS-WIRE-I2CC-014 (manual) |
| **I2CC-057** | SMBus Block Write | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 27; OBMF-ICP 1.0.0 §5.6.1 Table 26 (specification) | When the Host sends the SMBus Block Write as command 1 with Read Length 0 and a write field of command code, count and data bytes, the Device SHALL generate START, the address with R/W = 0, the command code, the count, the data bytes, STOP. | TS-WIRE-I2CC-013 (manual) |
| **I2CC-058** | Read length bound | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.2 Table 4; OBMF-ICP 1.0.0 §5.15 Table 65 (derived) | If the response to an I2C read request would exceed MAX_RESPONSE_PAYLOAD_SIZE, the Device SHALL return status 0x06 (Request size not supported). | TS-WIRE-I2CC-018 (manual) |
| **I2CC-059** | Recovery failure is reported | Required | Option: I2C bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69 (specification) | Where BUS_RECOVERY_SUPPORTED = 1, if SDA stays low after TRIGGER_BUS_RECOVERY, the Device SHALL set BUS_RECOVERY_FAILED and leave BUS_RECOVERY_SUCCESS at 0. | TS-WIRE-I2CC-035 (manual) |
| **I2CC-060** | Last recovery outcome replaces the previous one | Required | Option: I2C bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69 ('Last bus recovery attempt') (derived) | Where BUS_RECOVERY_SUPPORTED = 1, the Device SHALL report only the outcome of the last recovery attempt in BUS_RECOVERY_SUCCESS and BUS_RECOVERY_FAILED. | TS-WIRE-I2CC-036 (manual) |
| **I2CC-061** | TRIGGER_BUS_RECOVERY reads back as 0 | Recommended | Option: I2C bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69 (derived) | After a recovery attempt ends, the Device SHOULD return 0 in TRIGGER_BUS_RECOVERY. | TS-WIRE-I2CC-049 (manual) |
| **I2CC-062** | SCL manual override | Required | Option: I2C bus override | OBMF-ICP 1.0.0 §5.15.1 Table 69; OBMF-ICP 1.0.0 §5.15.2 Table 79 (specification) | Where BUS_OVERRIDE_SUPPORTED = 1, while SCL_OVERRIDE_ENABLE = 1, the Device SHALL drive SCL to the level in SCL_STATE (0 low, 1 released). | TS-WIRE-I2CC-040 (manual) |
| **I2CC-063** | Override state ignored while disabled | Required | Option: I2C bus override | OBMF-ICP 1.0.0 §5.15.1 Table 69 (SDA_STATE, SCL_STATE: effective only when the override is enabled) (specification) | While SDA_OVERRIDE_ENABLE = 0 and SCL_OVERRIDE_ENABLE = 0, the Device SHALL NOT change the lines when SDA_STATE or SCL_STATE is written. | TS-WIRE-I2CC-041 (manual) |
| **I2CC-064** | Unsupported control bits have no effect | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 §5.15.1 Table 69 (derived) | If a *_SUPPORTED bit in I2C_CONTROLLER_OPTIONS is 0, the Device SHALL ignore the control bit of that feature. | TS-WIRE-I2CC-005 (manual) |
| **I2CC-065** | Host Notify capability bit | Required | Option: SMBus Host Notify | OBMF-ICP 1.0.0 §5.15.2 Table 79 (derived) | Where the Device forwards SMBus Host Notify, the Device SHALL set bit 3 of I2C_CONTROLLER_OPTIONS to 1. | TS-WIRE-I2CC-043 |
| **I2CC-066** | Address bit 7 is reserved | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6.1 Table 26 (byte 1); OBMF-ICP 1.0.0 Errata 1 issue 4 (derived) | If an I2C request carries an address byte with bit 7 set, the Device SHALL return status 0x01 (Invalid command or parameter). | TS-WIRE-I2CC-051 (manual) |
| **I2CC-067** | Bus recovery clock | Required | Option: I2C bus recovery | OBMF-ICP 1.0.0 §5.15.1 Table 69; DMTF DSP0237 (derived) | When the Device runs bus recovery, the Device SHALL generate nine SCL clock pulses at no more than 100 kHz. | TS-WIRE-I2CC-034 (manual) |
| **I2CC-068** | Host answers Host Notify | Required | Host: SMBus Host Notify | OBMF-ICP 1.0.0 §5.6.1 Tables 26-28 (derived) | The Host SHALL answer each SMBus Host Notify request with an I2C Controller response that has command 4 and Read Length 0. | TS-DRV-I2CC-015 |
| **I2CC-069** | EEPROM write cycle shows as NACK, then ACK | Required | Channel: I2C Controller; Option: EEPROM target on the bus | OBMF-ICP 1.0.0 §5.6 Table 25; EEPROM data sheets (acknowledge polling) (profile policy) | While an EEPROM target is in its write cycle, the Device SHALL return status 0x43 (NACK) for a request to its address, and status 0x00 (Success) for the same request after the cycle. | TS-WIRE-I2CC-045, TS-DRV-I2CC-013 |
| **I2CC-070** | Whole EEPROM image reads back in chunks | Required | Channel: I2C Controller; Option: EEPROM target on the bus | OBMF-ICP 1.0.0 §5.6.1 Table 26 (profile policy) | When the Host reads a whole EEPROM with requests that each fit MAX_RESPONSE_PAYLOAD_SIZE, the Device SHALL return every byte of the image, in order. | TS-WIRE-I2CC-046, TS-DRV-I2CC-014 |
| **I2CC-071** | Unsupported speed code is refused | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15.2 Table 79; OBMF-ICP 1.0.0 §5.15 Table 65 and configuration flow (profile policy) | If the Host applies an I2C_CONTROLLER_SPEED of 0 to 3 that the Device does not support, the Device SHALL set CONFIGURATION_VALID = 0. | TS-WIRE-I2CC-003 |
| **I2CC-072** | I2C throughput by transfer size | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.6; OBMF-ICP 1.0.0 §5.15 Table 65 (profile policy) | At 100 kHz and at 400 kHz, for transfers of 1 byte, 8 bytes and the largest size the channel allows, the Device SHALL meet the request-rate and throughput budget set for the Device. | TS-WIRE-I2CC-050, TS-DRV-I2CC-016 |

### MLTI: Multi-channel

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **MLTI-001** | Concurrent mixed channels | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #14, #15; OBMF-ICP 1.0.0 §5 introduction; USB class spec §6 (specification) | While one request is outstanding on each of the GPIO, I2C Controller and Serial channels, the Device SHALL answer each request with a response that carries its own channel number, status and data. | TS-WIRE-MLTI-001, TS-DRV-MLTI-001 |
| **MLTI-002** | Same-channel serialisation | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #15; OBMF-ICP 1.0.0 §3.3 assumption 2; USB class spec §6 (derived) | When the Host sends each request on a channel after receiving the response to the previous one, the Device SHALL execute the requests in the order sent. | TS-WIRE-MLTI-002 |
| **MLTI-003** | Blocked channel isolation | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §3.2 Table 1 #14; OBMF-ICP 1.0.0 §5 introduction; OBMF-ICP 1.0.0 §5.6 Table 25, Table 69; OBMF-ICP 1.0.0 §6.5; OBMF-ICP 1.0.0 Errata 1 issue 9 (specification) | While an I2C Controller channel is stalled by SDA held low, the Device SHALL answer valid requests on every other enabled channel with status 0x00 (Success). | TS-WIRE-MLTI-006 (manual), TS-DRV-MLTI-005 (manual) |
| **MLTI-004** | Interrupt traffic during bulk traffic | Required | Option: Interrupt endpoints | USB class spec §6, §6.1 item 4; OBMF-ICP 1.0.0 §5.4.1 (delivery of GPIO Interrupt Notify) (derived) | Where the Device implements an Interrupt IN endpoint, the Device SHALL deliver each notification message unaltered on that endpoint while bulk requests are in flight. | TS-WIRE-MLTI-008 |
| **MLTI-005** | Channel 0 under load | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #14, #27, #29; OBMF-ICP 1.0.0 §5.15 (derived) | While a maximum-size request is outstanding on every other enabled channel, the Device SHALL answer an MMIO Short Read on Channel 0 with status 0x00 (Success) and the register contents. | TS-WIRE-MLTI-003 |
| **MLTI-006** | Channel prioritisation policy | Recommended | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #17 (profile policy) | The Device vendor documentation SHOULD state the Device's channel prioritisation policy, or state that it has none. | TS-WIRE-MLTI-010 |
| **MLTI-007** | Serial full buffer isolation | Required | Channel: Serial | OBMF-ICP 1.0.0 §3.2 Table 1 #14; OBMF-ICP 1.0.0 §5.5.2 Table 23; OBMF-ICP 1.0.0 §6.5 (specification) | While the Serial channel answers NACK because its transmit buffer is full, the Device SHALL answer valid requests on every other enabled channel with status 0x00 (Success). | TS-WIRE-MLTI-007 (manual), TS-DRV-MLTI-006 (manual) |
| **MLTI-008** | No channel starves under saturation | Recommended | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #14, #17 (profile policy) | While one channel is saturated with maximum-size requests, the Device SHOULD answer a request on every other channel in each round. | TS-WIRE-MLTI-009 |
| **MLTI-009** | Disabled channel isolation | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #15; OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 §5 introduction (derived) | While the Host disables and enables one channel, the Device SHALL answer valid requests on every other enabled channel with status 0x00 (Success). | TS-WIRE-MLTI-005 |
| **MLTI-010** | Responses are not interleaved | Required | All devices | USB class spec §6.1; OBMF-ICP 1.0.0 §3.2 Table 1 #15 (derived) | While requests are outstanding on several channels, the Device SHALL send each response as one complete Bulk IN message, with no packet of another message inside it. | TS-WIRE-MLTI-004 |
| **MLTI-011** | Host serves other channels while one waits | Required | Host driver | OBMF-ICP 1.0.0 §3.2 Table 1 #15; USB class spec §6 (derived) | While a request on one channel is waiting for its response, the Host SHALL send requests on the other channels without waiting for that response. | TS-DRV-MLTI-002 |
| **MLTI-012** | Host matches responses to channels | Required | Host driver | OBMF-ICP 1.0.0 §3.2 Table 1 #15; OBMF-ICP 1.0.0 §5.1 Table 3 (derived) | When the Device answers requests in a different order than they were sent, the Host SHALL deliver each response to the requester of its channel. | TS-DRV-MLTI-003 |
| **MLTI-013** | Host keeps one request per channel | Required | Host driver | OBMF-ICP 1.0.0 §3.2 Table 1 #15; MSG-012 (derived) | While a request on a channel is unanswered, the Host SHALL NOT send a second request on that channel. | TS-DRV-MLTI-004 |

### RAS: Reliability and Error Handling

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **RAS-001** | Endpoint halt recovery | Required | All devices | USB class spec §8.2 item 1 (appendix headed Informative); OBMF-ICP 1.0.0 §5.15 Table 64 (specification) | When the Host issues CLEAR_FEATURE(ENDPOINT_HALT) on a bulk endpoint, the Device SHALL handle the next OBMF-ICP message as a new message. | TS-WIRE-RAS-001 |
| **RAS-002** | Port and bus reset recovery | Required | All devices | USB class spec §8.2 item 2 (appendix headed Informative); OBMF-ICP 1.0.0 §5.15 Table 64 (specification) | After a USB port reset or a USB bus reset, the Device SHALL answer an MMIO Short Read of OBMF_VER on Channel 0. | TS-WIRE-RAS-002 |
| **RAS-003** | Interrupted transfer discarded | Required | All devices | USB class spec §8.1 (appendix headed Informative) (specification) | When a Bulk OUT transfer is interrupted or incomplete under USB rules, the Device SHALL discard the OBMF-ICP message without sending a response. | TS-WIRE-RAS-003 |
| **RAS-004** | Short header | Required | All devices | OBMF-ICP 1.0.0 §5.1 Table 3; USB class spec §6.1 item 1 (derived) | If a Bulk OUT transfer is shorter than the 4-byte OBMF-ICP header, the Device SHALL discard it without a response. | TS-WIRE-RAS-004 |
| **RAS-005** | Oversized message | Required | All devices | USB class spec §5.2 (wMaxWrTransferSize), §8.1; OBMF-ICP 1.0.0 §5.2 Table 4 (derived) | If a Bulk OUT transfer is larger than wMaxWrTransferSize, the Device SHALL NOT execute the message it carries. | TS-WIRE-RAS-005 |
| **RAS-006** | Unexpected zero-length packet | Required | All devices | USB class spec §6.1 item 1 (derived) | When a zero-length packet arrives on Bulk OUT while no message is in progress, the Device SHALL answer the next valid request correctly. | TS-WIRE-RAS-006 |
| **RAS-007** | Malformed request handling | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4; OBMF-ICP 1.0.0 §5.3 Table 5; OBMF-ICP 1.0.0 §5.4.1 Table 18; OBMF-ICP 1.0.0 §5.5.1 Table 22; OBMF-ICP 1.0.0 §5.6.1 Table 26 (derived) | If the Device receives a request with a reserved command value, an inconsistent Size or an unknown channel number, the Device SHALL answer the next valid request correctly and leave its state unchanged. | TS-WIRE-RAS-007 |
| **RAS-008** | Service after fault | Required | All devices | OBMF-ICP 1.0.0 §5.2 Table 4; USB class spec §6.1, §8.1, §8.2 item 1 (derived) | When the Host clears the halt on both bulk endpoints after an injected transfer fault, the Device SHALL answer valid requests on every enabled channel without a power cycle. | TS-WIRE-RAS-008 |
| **RAS-009** | Safe state on reset | Required | All devices | OBMF-ICP 1.0.0 §5.4 (text before Table 18, Figure 11); OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | When the Device resets, the Device SHALL drive an output pin whose GPIO_OUTPUT_PERSIST_STATE is 0x00 at its GPIO_DEFAULT_OUTPUT level 0x00 (Low) or 0x01 (High). | TS-WIRE-RAS-012 |
| **RAS-010** | Channel reset mid-transaction | Recommended | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (CHANNEL_CONTROL, CHANNEL_STATUS); OBMF-ICP 1.0.0 Errata 1 issue 8 (derived) | When CHANNEL_RESET is written while a request on that channel is unanswered, the Device SHOULD drop that request and send no response to it. | TS-WIRE-RAS-024 (manual) |
| **RAS-011** | Host reboot | Required | All devices | OBMF-ICP 1.0.0 §5.15 (Reset / Boot entry; runtime configuration step 6); OBMF-ICP 1.0.0 §5.15 Table 64 (RUNTIME_CONFIG_APPLIED) (derived) | When the Device resets, the Device SHALL discard runtime configuration and return each channel to its persistent configuration. | TS-WIRE-RAS-011 |
| **RAS-012** | Repeatability | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #12, #15; OBMF-ICP 1.0.0 §5.2 Table 4 (profile policy) | The Device SHALL return byte-identical responses for every repetition of a fixed reference request sequence. | TS-WIRE-RAS-016 |
| **RAS-013** | Halt clear discards abandoned response | Required | All devices | USB class spec §8.2 item 1 (appendix headed Informative); USB class spec §6.1 item 2 (derived) | When the Host clears the halt on Bulk IN after abandoning a multi-packet response, the Device SHALL NOT deliver any byte of the abandoned response. | TS-WIRE-RAS-009 |
| **RAS-014** | New message after a discarded transfer | Required | All devices | USB class spec §8.1 (appendix headed Informative) (specification) | After the Host recovers the interface from a discarded transfer, the Device SHALL treat the next Bulk OUT transfer as a new OBMF-ICP message. | TS-WIRE-RAS-003 |
| **RAS-015** | USB reset during an active transfer | Required | All devices | USB class spec §8.2 item 2 (appendix headed Informative) (derived) | When a USB port reset occurs while a Bulk transfer is in progress, the Device SHALL answer an MMIO Short Read of OBMF_VER after it re-enumerates. | TS-WIRE-RAS-010 |
| **RAS-016** | Request above channel size limit | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.2 Table 4; OBMF-ICP 1.0.0 §5.15 Table 65 (MAX_REQUEST_PAYLOAD_SIZE) (derived) | If a request's Size exceeds the channel's MAX_REQUEST_PAYLOAD_SIZE, the Device SHALL answer with status 0x06 (Request size not supported). | TS-WIRE-RAS-021 |
| **RAS-017** | Line overrides released by reset | Required | Channel: I2C Controller | OBMF-ICP 1.0.0 §5.15 (runtime configuration step 6); OBMF-ICP 1.0.0 §5.15.1 Table 68, Table 69 (derived) | When the Device resets, the Device SHALL release each line held through a channel override control. | TS-WIRE-RAS-022 |
| **RAS-018** | Persisted output keeps its level | Required | All devices | OBMF-ICP 1.0.0 §5.15.2 Table 77 (GPIO_OUTPUT_PERSIST_STATE); OBMF-ICP 1.0.0 §5.4 Figure 11; OBMF-ICP 1.0.0 Errata 1 issue 2 (specification) | When the Device resets, the Device SHALL keep an output pin whose GPIO_OUTPUT_PERSIST_STATE is 0x01 at the level last set by Set Values. | TS-WIRE-RAS-013 |
| **RAS-019** | No glitch on a persisted output | Required | All devices | OBMF-ICP 1.0.0 §5.15.2 Table 77 (GPIO_OUTPUT_PERSIST_STATE) (specification) | While the Device resets, the Device SHALL NOT change the level of an output pin whose GPIO_OUTPUT_PERSIST_STATE is 0x01. | TS-WIRE-RAS-020 (manual) |
| **RAS-020** | Hi-Z default after reset | Required | All devices | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | When the Device resets, the Device SHALL leave an output pin whose GPIO_OUTPUT_PERSIST_STATE is 0x00 and GPIO_DEFAULT_OUTPUT is 0x02 undriven (Hi-Z). | TS-WIRE-RAS-014 |
| **RAS-021** | Disabled pin stays inactive | Required | All devices | OBMF-ICP 1.0.0 §5.15.2 Table 77; OBMF-ICP 1.0.0 Errata 1 issue 2 (derived) | When the Device resets, the Device SHALL NOT drive a pin whose GPIO_DIRECTION is 0x02 (Disabled). | TS-WIRE-RAS-015 |
| **RAS-024** | Channel reset leaves other channels unchanged | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (CHANNEL_CONTROL, CHANNEL_STATUS) (derived) | When CHANNEL_RESET is written on one channel, the Device SHALL leave CHANNEL_STATUS, configuration data and traffic of every other channel unchanged. | TS-WIRE-RAS-017 |
| **RAS-025** | Channel reset completion and self-clear | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65 (CHANNEL_STATUS bit 4, CHANNEL_CONTROL bit 1); OBMF-ICP 1.0.0 Errata 1 issue 8 (specification) | When CHANNEL_RESET = 1 is written, the Device SHALL report completion in CHANNEL_STATUS[CHANNEL_RESET_DONE]. | TS-WIRE-RAS-018 |
| **RAS-026** | Interrupt endpoint halt recovery | Required | Option: Interrupt endpoints | USB class spec §8.2; USB class spec §6.2 (derived) | Where the Device implements an Interrupt IN endpoint, the Device SHALL deliver the next notification after the Host clears ENDPOINT_HALT on that endpoint. | TS-WIRE-RAS-023 |
| **RAS-027** | Repeated channel reset | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 Errata 1 issue 8 (derived) | After each of repeated CHANNEL_RESET writes on one channel, the Device SHALL answer a valid request on that channel with status 0x00 (Success). | TS-WIRE-RAS-019 |
| **RAS-028** | USB suspend and resume | Recommended | All devices | USB class spec 2.0 §9.1.1.6; USB class spec §8 (profile policy) | After a USB suspend and resume, the Device SHOULD answer an MMIO Short Read of OBMF_VER on Channel 0 without enumerating again. | TS-WIRE-RAS-025 |
| **RAS-029** | Host reads discovery again after a reset | Required | Host driver | OBMF-ICP 1.0.0 §5.15; USB class spec §8.2 (derived) | When the Device enumerates again after a USB reset, the Host SHALL read the Channel 0 discovery data again before it sends a request on any other channel. | TS-DRV-RAS-001 |
| **RAS-030** | Host removes interfaces when the Device leaves | Required | Host driver | USB class spec §8.2; OBMF-ICP 1.0.0 §5.15 (derived) | When the Device leaves the bus, the Host SHALL remove every interface it created for the channels of that Device. | TS-DRV-RAS-002 |
| **RAS-031** | Host recovers without a rebind | Required | Host driver | USB class spec §8.2; USB class spec §6 (derived) | After the Host clears the halt on both bulk endpoints, the Host SHALL complete the next client request without the driver being unbound. | TS-DRV-RAS-003 |

### SEC: Security

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **SEC-001** | Channel isolation | Required | All devices | OBMF-ICP 1.0.0 §6.5; OBMF-ICP 1.0.0 §3.2 Table 1 #14 (specification) | While the Host sends a flood of malformed requests to one channel, the Device SHALL return correct responses on every other enabled channel. | TS-WIRE-SEC-002 |
| **SEC-002** | Persistent configuration protection | Required | Option: Manufacturing Mode | OBMF-ICP 1.0.0 §5.15 Table 64 (MANUF_CONFIG_LOCKED); OBMF-ICP 1.0.0 §5.15 flow, manufacturing steps 5 and 6; OBMF-ICP 1.0.0 Errata 1 issue 7 (specification) | While MANUF_CONFIG_LOCKED is 1, the Device SHALL NOT change its persistent configuration in response to any OBMF-ICP message. | TS-WIRE-SEC-004 |
| **SEC-006** | Firmware update path | Recommended | All devices | OBMF-ICP 1.0.0 §6.4 (headed Informative) (profile policy) | The Device vendor documentation SHOULD state whether OBMF-ICP is ROM-only or firmware-based and name the update path used in production. | TS-WIRE-SEC-010 |
| **SEC-007** | Manufacturing trace | Optional | All devices | OBMF-ICP 1.0.0 §5.15 Table 64 (VENDOR_ID, DEVICE_ID, OBMF_VER); OBMF-ICP 1.0.0 Errata 1 issue 7 (profile policy) | The Device MAY keep VENDOR_ID, DEVICE_ID and OBMF_VER unchanged by writes, channel activity and resets, so a unit can be traced to a build. | TS-WIRE-SEC-011 |
| **SEC-008** | Channel abuse does not slow other channels | Required | All devices | OBMF-ICP 1.0.0 §6.5 (specification) | While the Host sends malformed requests to one channel, the Device SHALL NOT raise the median round trip of Channel 0 reads above the isolation budget. | TS-WIRE-SEC-003 |
| **SEC-009** | Refused access leaves the owning channel unchanged | Required | Profile: hub node with shared pads | OBMF-ICP 1.0.0 §5.4 Table 17; OBMF-ICP 1.0.0 §6.5 (profile policy) | If a GPIO request names a pad owned by another enabled channel, the Device SHALL answer with status 0x40 (GPIO index not supported) and leave the owning channel unchanged. | TS-WIRE-SEC-008 |
| **SEC-010** | No message clears the lock | Required | Option: Manufacturing Mode | OBMF-ICP 1.0.0 §5.15 Table 64 (MANUF_CONFIG_LOCKED); OBMF-ICP 1.0.0 Table 65 (CONFIGURATION_LOCKED); OBMF-ICP 1.0.0 note after manufacturing step 6 (derived) | While MANUF_CONFIG_LOCKED is 1, the Device SHALL keep MANUF_CONFIG_LOCKED and each CONFIGURATION_LOCKED bit at 1 after every OBMF-ICP message. | TS-WIRE-SEC-005 |
| **SEC-011** | Runtime override allowed while locked | Required | Option: Manufacturing Mode | OBMF-ICP 1.0.0 §5 introduction; OBMF-ICP 1.0.0 §5.15 Table 64 (MANUF_CONFIG_LOCKED), Table 65 (CONFIGURATION_LOCKED), flow (runtime step 2a); OBMF-ICP 1.0.0 Errata 1 issues 6 and 7 (specification) | While MANUF_CONFIG_LOCKED is 1 and RUNTIME_CONFIG_SUPPORTED reads 1, the Device SHALL accept a runtime configuration write followed by APPLY_CONFIGURATION. | TS-WIRE-SEC-006 |
| **SEC-013** | SPDM session for whole-payload protection | Required | Option: Whole-payload encapsulation | OBMF-ICP 1.0.0 §6.2; OBMF-ICP 1.0.0 §3.2 Table 1 #10, #20 (specification) | Where the whole OBMF-ICP payload is carried inside an SPDM session, the Device SHALL support an SPDM session as defined by the binding for its transport. | TS-WIRE-SEC-009 |
| **SEC-014** | Vendor region readable for trace data | Optional | Option: Vendor configuration region | OBMF-ICP 1.0.0 §5.15 Table 64 (VENDOR_CONFIGURATION_OFFSET) (profile policy) | Where VENDOR_CONFIGURATION_OFFSET is non-zero, the Device MAY return the vendor-defined region on a Short Read at that offset. | TS-WIRE-SEC-001 |
| **SEC-015** | Channel reset keeps the lock | Required | Option: Manufacturing Mode | OBMF-ICP 1.0.0 §5.15 Tables 64, 65; OBMF-ICP 1.0.0 Errata 1 issue 8 (derived) | While MANUF_CONFIG_LOCKED is 1, the Device SHALL keep each channel's CONFIGURATION_DATA unchanged when CHANNEL_RESET is written. | TS-WIRE-SEC-007 |
| **SEC-016** | Host leaves lock and commit bits alone | Required | Host driver | OBMF-ICP 1.0.0 §5.15 Tables 64, 65; OBMF-ICP 1.0.0 §6.5 (profile policy) | The Host SHALL NOT set a lock request or commit bit of CONFIG_CONTROL or CHANNEL_CONTROL while it serves client requests. | TS-DRV-SEC-001 |
| **SEC-017** | Host never persists a runtime change | Required | Host driver | OBMF-ICP 1.0.0 §5.15; OBMF-ICP 1.0.0 Errata 1 issue 7 (profile policy) | When the Host applies a configuration, the Host SHALL NOT set the persist-on-apply bit of CONFIG_CONTROL. | TS-DRV-SEC-002 |
| **SEC-018** | MMIO window is for privileged users | Recommended | Host driver: MMIO channel | OBMF-ICP 1.0.0 §5.3; OBMF-ICP 1.0.0 §6.5 (profile policy) | The Host SHOULD create the MMIO window device node with permissions that deny read and write access to users without privilege. | TS-DRV-SEC-004 |
| **SEC-019** | Host discards a malformed response | Required | Host driver | USB class spec §6.1; OBMF-ICP 1.0.0 §5.1 Table 3; USB-031 (derived) | If a response has a Size that disagrees with its length, a channel number that the Device did not list, or no request that it answers, the Host SHALL discard it and complete later requests. | TS-DRV-SEC-003 |

### STRS: Stress and Performance

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **STRS-001** | Long-duration soak | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #14, #15 (profile policy) | While mixed traffic runs on every advertised channel for the soak duration, the Device SHALL answer every request correctly. | TS-WIRE-STRS-001 |
| **STRS-002** | Hotplug cycling | Required | All devices | USB class spec §5, §5.4; OBMF-ICP 1.0.0 §3.2 Table 1 #27; OBMF-ICP 1.0.0 §5.15 (Reset / Boot entry step 1) (profile policy) | After each USB reconnect, the Device SHALL enumerate with the same descriptors and return the same Channel 0 discovery data. | TS-WIRE-STRS-002 |
| **STRS-003** | Power cycling | Required | Option: Manufacturing Mode | OBMF-ICP 1.0.0 §5.15 (Reset / Boot entry; runtime configuration step 6); OBMF-ICP 1.0.0 §5.15 Table 64 (profile policy) | After each power cycle, the Device SHALL return to its persistent configuration with unchanged Channel 0 identity and channel table. | TS-WIRE-STRS-009 |
| **STRS-004** | Packet fuzz soak | Optional | All devices | OBMF-ICP 1.0.0 §5.1, §5.2 Table 4; USB class spec §8.1 (profile policy) | While random malformed frames are interleaved with valid requests, the Device MAY answer every valid request correctly. | TS-WIRE-STRS-012 |
| **STRS-005** | Latency benchmark | Required | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #18 (profile policy) | The Device SHALL answer a Channel 0 MMIO Short Read of 8 bytes within the latency budget at the 50th, 95th and 99th percentile. | TS-WIRE-STRS-005 (manual) |
| **STRS-006** | Bandwidth benchmark | Required | All devices | OBMF-ICP 1.0.0 §5.1 (rate limiting and QoS are outside OBMF-ICP) (profile policy) | The Device SHALL sustain on each channel at least the per-channel throughput budget. | TS-WIRE-STRS-006 |
| **STRS-007** | Packet-boundary sweep | Required | All devices | USB class spec §6.1 item 1; OBMF-ICP 1.0.0 §5.1 Table 3 (derived) | For Bulk OUT transfers of N x wMaxPacketSize - 1, N x wMaxPacketSize and N x wMaxPacketSize + 1 bytes, the Device SHALL answer each message once. | TS-WIRE-STRS-003 |
| **STRS-008** | Aggregate bandwidth benchmark | Required | All devices | OBMF-ICP 1.0.0 §5.1 (rate limiting and QoS are outside OBMF-ICP) (profile policy) | While all channels carry maximum-size requests, the Device SHALL sustain at least the aggregate throughput budget. | TS-WIRE-STRS-007 |
| **STRS-009** | Packet-boundary sweep, device to host | Required | All devices | USB class spec §6.1 item 2; OBMF-ICP 1.0.0 §5.1 Table 3 (derived) | For Bulk IN messages of N x wMaxPacketSize - 1, N x wMaxPacketSize and N x wMaxPacketSize + 1 bytes, the Device SHALL end an exact multiple with a zero-length packet. | TS-WIRE-STRS-004 |
| **STRS-010** | Channel enable cycling | Required | All devices | OBMF-ICP 1.0.0 §5.15 Table 65; OBMF-ICP 1.0.0 §3.2 Table 1 #14 (profile policy) | After each of repeated disable and enable cycles of one channel, the Device SHALL answer a valid request on that channel with status 0x00 (Success). | TS-WIRE-STRS-008 |
| **STRS-011** | Per-channel latency | Recommended | All devices | OBMF-ICP 1.0.0 §3.2 Table 1 #18 (profile policy) | The Device SHOULD answer a request on each data channel within the latency budget at the 95th percentile. | TS-WIRE-STRS-010 |
| **STRS-012** | Notification burst | Recommended | Option: Interrupt endpoints | OBMF-ICP 1.0.0 §5.4.1; USB class spec §6.2 (profile policy) | Where the Device implements an Interrupt IN endpoint, the Device SHOULD deliver one notification for each edge of a burst of input edges. | TS-WIRE-STRS-011 |
| **STRS-013** | Driver soak | Required | Host driver | OBMF-ICP 1.0.0 §3.2 Table 1 #14; USB class spec §6 (profile policy) | While clients use every exposed channel interface for the soak duration, the Host SHALL complete every client request without a kernel warning or error. | TS-DRV-STRS-001 |
| **STRS-014** | Driver rebind cycling | Required | Host driver | OBMF-ICP 1.0.0 §5.15; USB class spec §6 (profile policy) | After each of repeated unbind and bind cycles of the driver, the Host SHALL expose the same channel interfaces. | TS-DRV-STRS-002 |
| **STRS-015** | Driver hotplug cycling | Required | Host driver | USB class spec §8.2; OBMF-ICP 1.0.0 §5.15 (profile policy) | After each reconnect of the Device, the Host SHALL bind the driver and expose the same channel interfaces. | TS-DRV-STRS-003 |
| **STRS-016** | Throughput under combined load | Required | All devices | OBMF-ICP 1.0.0 §5.1 (rate limiting and QoS are outside OBMF-ICP) (profile policy) | While GPIO, I2C Controller and Serial all carry maximum-size requests, each channel SHALL keep at least the loaded share of the rate it reaches alone, with every response correct. | TS-WIRE-STRS-013 |
| **STRS-017** | UART bit time under combined load | Required | Channel: Serial | OBMF-ICP 1.0.0 §5.5; SER-002 (derived) | While GPIO and I2C Controller carry maximum-size requests, the Serial channel SHALL keep its UART bit time within the baud tolerance of the configured rate. | TS-WIRE-STRS-014 (manual) |
| **STRS-018** | Driver throughput under combined load | Required | Host driver | OBMF-ICP 1.0.0 §5.1 (rate limiting and QoS are outside OBMF-ICP) (profile policy) | While clients load the gpiochip, the I2C adapter and the tty together, each client SHALL keep at least the loaded share of the rate it reaches alone. | TS-DRV-STRS-004 |

### EXT: Vendor Extensions

| Id | Title | Level | Applies to | Source | Requirement | Test cases |
|---|---|---|---|---|---|---|
| **EXT-001** | Vendor configuration region | Optional | Option: Vendor configuration region | OBMF-ICP 1.0.0 §5.15 Table 64 (VENDOR_CONFIGURATION_OFFSET); OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | Where the Device supports vendor extensions, the Device MAY report in VENDOR_CONFIGURATION_OFFSET the start of a vendor-defined configuration region inside the Channel 0 configuration space. | TS-WIRE-EXT-002 |
| **EXT-005** | Vendor region avoids channel spaces | Required | Option: Vendor configuration region | OBMF-ICP 1.0.0 §5.15 Table 64 (CHANNEL_OFFSET, VENDOR_CONFIGURATION_OFFSET); OBMF-ICP 1.0.0 Errata 1 issue 7 (derived) | Where VENDOR_CONFIGURATION_OFFSET is non-zero, the Device SHALL place the vendor-defined region outside every channel configuration space. | TS-WIRE-EXT-001 |

## Test cases

### Device: USB

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-USB-001** | OBMF-ICP descriptor structure | wire | USB-004, USB-001, USB-002, USB-005, USB-022, USB-006, USB-007, USB-009, USB-021, USB-010 |
| **TS-WIRE-USB-002** | Transfer size fields and version | wire | USB-011, USB-012, USB-013 |
| **TS-WIRE-USB-003** | Zero-length packet ends an exact-multiple request | wire | USB-029, USB-014 |
| **TS-WIRE-USB-004** | Bulk IN message termination | manual | USB-015, USB-028 |
| **TS-WIRE-USB-005** | Messages longer than one packet | wire | USB-016 |
| **TS-WIRE-USB-006** | Response size limit | wire | USB-038 |
| **TS-WIRE-USB-007** | One interface for one node | wire | USB-003 |
| **TS-WIRE-USB-008** | Bulk packet size at each speed | manual | USB-023 |
| **TS-WIRE-USB-009** | Interrupt endpoint descriptors | manual | USB-024, USB-025, USB-027 |
| **TS-WIRE-USB-010** | Interrupt endpoints are justified in the design | wire | USB-008 |
| **TS-WIRE-USB-011** | Interrupt IN carries notifications only | wire | USB-035, USB-036 |
| **TS-WIRE-USB-012** | Interrupt message fits one transfer | wire | USB-017 |
| **TS-WIRE-USB-013** | GPIO notifications use Interrupt IN | wire | USB-037 |
| **TS-WIRE-USB-014** | Interrupt packet size recommendation | wire | USB-026 |
| **TS-WIRE-USB-015** | Interface string | wire | USB-020 |
| **TS-WIRE-USB-016** | Bulk IN is idle when nothing is pending | wire | USB-018 |
| **TS-WIRE-USB-017** | Enumeration at each claimed speed | manual | USB-019 |
| **TS-WIRE-USB-018** | One interface for each node | wire | USB-039 |
| **TS-WIRE-USB-019** | Bulk IN message termination at the current speed | wire | USB-015, USB-028 |
| **TS-WIRE-USB-020** | Server hub endpoint set | wire | USB-040 |

### Device: MSG

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-MSG-001** | Header layout and byte order | wire | MSG-001, MSG-002 |
| **TS-WIRE-MSG-002** | Size field must match the transfer | wire | MSG-003 |
| **TS-WIRE-MSG-003** | Response header echoes the request | wire | MSG-004 |
| **TS-WIRE-MSG-004** | Valid requests succeed on every channel type | wire | MSG-005 |
| **TS-WIRE-MSG-005** | Unknown channel and reserved command | wire | MSG-006, MSG-007 |
| **TS-WIRE-MSG-006** | Request size limit | manual | MSG-018, MSG-008 |
| **TS-WIRE-MSG-007** | Marked and empty requests | wire | MSG-023, MSG-024 |
| **TS-WIRE-MSG-008** | Status codes stay in the defined ranges | wire | MSG-010, MSG-020 |
| **TS-WIRE-MSG-009** | Reserved fields and bits are zero | wire | MSG-011, MSG-021 |
| **TS-WIRE-MSG-010** | One outstanding request per channel | wire | MSG-012 |
| **TS-WIRE-MSG-011** | Channels do not affect each other | wire | MSG-013 |
| **TS-WIRE-MSG-012** | Responses arrive in order, none lost or repeated | wire | MSG-014 |
| **TS-WIRE-MSG-013** | Messages up to the advertised size | manual | MSG-015 |
| **TS-WIRE-MSG-014** | Responses stay within the response size limit | wire | MSG-019 |
| **TS-WIRE-MSG-015** | Device sends no request on Channel 0 | wire | MSG-030 |
| **TS-WIRE-MSG-016** | Not-ready statuses | wire | MSG-009, MSG-027 |
| **TS-WIRE-MSG-017** | Status for a request with two defects | wire | MSG-025 |
| **TS-WIRE-MSG-018** | Permanent error is not reported on a healthy channel | wire | MSG-026 |
| **TS-WIRE-MSG-019** | Response time | wire | MSG-017 |
| **TS-WIRE-MSG-020** | Device-initiated requests are well formed | wire | MSG-022, MSG-028 |
| **TS-WIRE-MSG-021** | One Device request outstanding per channel | wire | MSG-029 |
| **TS-WIRE-MSG-022** | Channel timeout reports Status 0x02 | manual | MSG-034 |
| **TS-WIRE-MSG-023** | Messages up to the advertised size at the current speed | wire | MSG-015 |

### Device: DISC

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-DISC-001** | Channel 0 answers after every reset | wire | DISC-001 |
| **TS-WIRE-DISC-002** | Channel 0 usable before any channel is enabled | wire | DISC-018 |
| **TS-WIRE-DISC-003** | Short transactions of 64 data bytes | wire | DISC-021, DISC-002 |
| **TS-WIRE-DISC-004** | OBMF_VER | wire | DISC-004 |
| **TS-WIRE-DISC-005** | VENDOR_ID and DEVICE_ID are stable | wire | DISC-005 |
| **TS-WIRE-DISC-006** | VENDOR_ID matches the product definition | wire | DISC-027 |
| **TS-WIRE-DISC-007** | Device name is NUL-padded UTF-8 | wire | DISC-006 |
| **TS-WIRE-DISC-008** | Device name matches the product definition | wire | DISC-028 |
| **TS-WIRE-DISC-009** | Device name write and read-back | wire | DISC-029, DISC-030 |
| **TS-WIRE-DISC-010** | Device name after power cycle | wire | DISC-031 |
| **TS-WIRE-DISC-011** | Channel list and offset table | wire | DISC-007, DISC-008, DISC-033, DISC-034 |
| **TS-WIRE-DISC-012** | Channel header values | wire | DISC-009, DISC-010, DISC-035, DISC-011, DISC-012 |
| **TS-WIRE-DISC-013** | Health status uses defined values | wire | DISC-013 |
| **TS-WIRE-DISC-014** | Payload size fields fit the transfer limits | wire | DISC-014 |
| **TS-WIRE-DISC-015** | Config size and configuration data readable | wire | DISC-015 |
| **TS-WIRE-DISC-016** | Read-only registers ignore writes | wire | DISC-016 |
| **TS-WIRE-DISC-017** | Reserved registers read zero | wire | DISC-017 |
| **TS-WIRE-DISC-018** | Reserved bits accept a write of zero | wire | DISC-043 |
| **TS-WIRE-DISC-019** | Supported layouts | wire | DISC-019 |
| **TS-WIRE-DISC-020** | Disabled channel stays described | wire | DISC-020 |
| **TS-WIRE-DISC-021** | Channel 0 usable during faults on other channels | wire | DISC-045 |
| **TS-WIRE-DISC-022** | Reserved MMIO transaction types on Channel 0 | wire | DISC-023 |
| **TS-WIRE-DISC-023** | Truncated Channel 0 Short request | wire | DISC-024 |
| **TS-WIRE-DISC-024** | Non-zero reserved MMIO header bits on Channel 0 | wire | DISC-025 |
| **TS-WIRE-DISC-025** | Listed channel number is routable | wire | DISC-037 |
| **TS-WIRE-DISC-026** | Channel name stable across power cycle | wire | DISC-038 |
| **TS-WIRE-DISC-027** | Channel name write and read-back | wire | DISC-039 |
| **TS-WIRE-DISC-028** | Consumer role declared for device-consumed channels | wire | DISC-040 |
| **TS-WIRE-DISC-029** | Health status 15 sets the channel error indicator | wire | DISC-041 |
| **TS-WIRE-DISC-030** | Channel 0 out-of-range access | wire | DISC-026 |
| **TS-WIRE-DISC-031** | Channel number is never 0 | wire | DISC-036 |
| **TS-WIRE-DISC-032** | Reserved bit written as one | wire | DISC-044 |
| **TS-WIRE-DISC-033** | Unsupported Long transactions on Channel 0 | wire | DISC-003 |
| **TS-WIRE-DISC-034** | Short transactions without an MMIO channel | wire | DISC-022 |
| **TS-WIRE-DISC-035** | Device name write under manufacturing lock | wire | DISC-032 |
| **TS-WIRE-DISC-036** | Device name volatile override after lock | wire | DISC-059 |
| **TS-WIRE-DISC-037** | Vendor configuration offset | wire | DISC-042 |
| **TS-WIRE-DISC-038** | CONFIG_SIZE of MMIO channel | wire | DISC-046 |
| **TS-WIRE-DISC-039** | CONFIG_SIZE of GPIO channel | wire | DISC-047 |
| **TS-WIRE-DISC-040** | CONFIG_SIZE of Serial channel | wire | DISC-048 |
| **TS-WIRE-DISC-041** | CONFIG_SIZE of I2C controller channel | wire | DISC-049 |
| **TS-WIRE-DISC-042** | Channel names match the device config | wire | DISC-019 |
| **TS-WIRE-DISC-043** | Vendor configuration region holds what is written | wire | DISC-060 |
| **TS-WIRE-DISC-044** | Channel 0 write without data | wire | DISC-061 |

### Device: CFG

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-CFG-001** | Channel enable and disable | wire | CFG-022, CFG-001 |
| **TS-WIRE-CFG-002** | Configuration write is buffered until apply | wire | CFG-002 |
| **TS-WIRE-CFG-003** | Buffered write leaves status and read-back unchanged | wire | CFG-023, CFG-032 |
| **TS-WIRE-CFG-004** | Apply bits read as zero | wire | CFG-003, CFG-060 |
| **TS-WIRE-CFG-005** | Valid configuration accepted and read back | wire | CFG-004, CFG-010 |
| **TS-WIRE-CFG-006** | Invalid configuration rejected | wire | CFG-005, CFG-025 |
| **TS-WIRE-CFG-007** | Clear channel error | wire | CFG-027, CFG-008 |
| **TS-WIRE-CFG-008** | Runtime configuration status after boot and apply | wire | CFG-024, CFG-006 |
| **TS-WIRE-CFG-009** | Runtime configuration reverts on reset | wire | CFG-007, CFG-026 |
| **TS-WIRE-CFG-010** | Channel reset sets RESET_DONE and reads as zero | wire | CFG-029, CFG-009 |
| **TS-WIRE-CFG-011** | Channel reset keeps identity and other channels | wire | CFG-031, CFG-030 |
| **TS-WIRE-CFG-012** | Repeated configuration | wire | CFG-011 |
| **TS-WIRE-CFG-013** | Read-only configuration fields ignore writes | wire | CFG-033 |
| **TS-WIRE-CFG-014** | Commit is inert without manufacturing mode | wire | CFG-012 |
| **TS-WIRE-CFG-015** | CLEAR_CHANNEL_ERROR reads zero after the write | wire | CFG-028 |
| **TS-WIRE-CFG-016** | Channel reset reapplies the persistent configuration | wire | CFG-061 |
| **TS-WIRE-CFG-017** | Producer-only channels are on after boot | wire | CFG-018 |
| **TS-WIRE-CFG-018** | Consumer channels stay quiet until enabled | wire | CFG-019 |
| **TS-WIRE-CFG-019** | Device without manufacturing mode boots unvalidated | wire | CFG-047, CFG-040 |
| **TS-WIRE-CFG-020** | Persist on apply ignored without manufacturing mode | wire | CFG-056 |
| **TS-WIRE-CFG-021** | Runtime configuration disable | wire | CFG-048, CFG-049 |
| **TS-WIRE-CFG-022** | Locked without runtime configuration support | wire | CFG-053 |
| **TS-WIRE-CFG-023** | Lock selection bits | wire | CFG-035, CFG-034, CFG-036 |
| **TS-WIRE-CFG-024** | Commit locks the selected channel | wire | CFG-013, CFG-037 |
| **TS-WIRE-CFG-025** | Commit with nothing selected locks nothing | wire | CFG-038 |
| **TS-WIRE-CFG-026** | Global lock follows the last item | wire | CFG-039, CFG-014 |
| **TS-WIRE-CFG-027** | Partial lock | wire | CFG-017, CFG-044 |
| **TS-WIRE-CFG-028** | Committed configuration survives a power cycle | wire | CFG-015, CFG-041, CFG-042 |
| **TS-WIRE-CFG-029** | Commit stores the Channel 0 configuration | wire | CFG-059, CFG-050 |
| **TS-WIRE-CFG-030** | Locked image cannot be changed | wire | CFG-016, CFG-057 |
| **TS-WIRE-CFG-031** | Persist on apply keeps a locked channel image | wire | CFG-058 |
| **TS-WIRE-CFG-032** | Runtime override after lock | wire | CFG-043 |
| **TS-WIRE-CFG-033** | Runtime configuration disable after lock | wire | CFG-051, CFG-052 |
| **TS-WIRE-CFG-034** | Persist on apply stores the image | wire | CFG-055, CFG-054 |
| **TS-WIRE-CFG-035** | Persist on apply stores the Channel 0 configuration | wire | CFG-063 |
| **TS-WIRE-CFG-036** | Persist on apply clears on reset | wire | CFG-064 |
| **TS-WIRE-CFG-037** | Rejected apply is not saved | wire | CFG-065 |
| **TS-WIRE-CFG-038** | Storage recovery method | wire | CFG-020 |
| **TS-WIRE-CFG-039** | Channel 0 lock selection | wire | CFG-066 |
| **TS-WIRE-CFG-040** | Commit locks Channel 0 | wire | CFG-067 |
| **TS-WIRE-CFG-041** | Channel 0 configuration valid after apply | wire | CFG-068 |
| **TS-WIRE-CFG-042** | Channel runtime configuration disable | wire | CFG-069 |
| **TS-WIRE-CFG-043** | Apply to an unlocked channel leaves APPLIED at 0 | wire | CFG-070 |
| **TS-WIRE-CFG-044** | Channel 0 apply sets APPLIED | wire | CFG-071 |
| **TS-WIRE-CFG-045** | Configuration valid after boot | wire | CFG-072 |
| **TS-WIRE-CFG-046** | Enable and disable need runtime configuration | wire | CFG-073 |
| **TS-WIRE-CFG-047** | Channel reset needs no runtime configuration | wire | CFG-074 |
| **TS-WIRE-CFG-048** | Clear error needs no runtime configuration | wire | CFG-075 |
| **TS-WIRE-CFG-049** | Channel specific control needs no runtime configuration | wire | CFG-076 |

### Device: MMIO

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-MMIO-001** | Short Read returns the bytes | wire | MMIO-001 |
| **TS-WIRE-MMIO-002** | Long Read returns the bytes | wire | MMIO-003 |
| **TS-WIRE-MMIO-003** | Short Write stores the bytes | wire | MMIO-002, MMIO-016 |
| **TS-WIRE-MMIO-004** | Long Write stores the bytes | wire | MMIO-004, MMIO-017 |
| **TS-WIRE-MMIO-005** | Sizes above the maximum are refused, the maximum works | wire | MMIO-006, MMIO-018 |
| **TS-WIRE-MMIO-006** | Out of range answers 0x40 and writes nothing | wire | MMIO-007, MMIO-020 |
| **TS-WIRE-MMIO-007** | A failed read carries no data | wire | MMIO-015 |
| **TS-WIRE-MMIO-008** | Window configuration fields are read-only | wire | MMIO-024, MMIO-009 |
| **TS-WIRE-MMIO-009** | Access error is sticky and clears on request | wire | MMIO-010, MMIO-021 |
| **TS-WIRE-MMIO-010** | Window ready after apply | wire | MMIO-022 |
| **TS-WIRE-MMIO-011** | Size limits follow the applied configuration | wire | MMIO-019 |
| **TS-WIRE-MMIO-012** | Data integrity over a span | wire | MMIO-011 |
| **TS-WIRE-MMIO-013** | Truncated MMIO request | wire | MMIO-025 |
| **TS-WIRE-MMIO-014** | Reserved MMIO transaction types | wire | MMIO-026 |
| **TS-WIRE-MMIO-015** | Non-zero reserved MMIO header bits | wire | MMIO-027 |
| **TS-WIRE-MMIO-016** | Zero read length | wire | MMIO-028 |
| **TS-WIRE-MMIO-017** | Short Read and Long Read agree | wire | MMIO-029 |
| **TS-WIRE-MMIO-018** | Any alignment and length | wire | MMIO-030 |
| **TS-WIRE-MMIO-019** | A 32-bit range does not wrap | wire | MMIO-031 |
| **TS-WIRE-MMIO-020** | A read changes nothing | wire | MMIO-032 |
| **TS-WIRE-MMIO-021** | All four transactions see the same memory | wire | MMIO-005 |
| **TS-WIRE-MMIO-022** | Window size error status | wire | MMIO-023 |
| **TS-WIRE-MMIO-023** | Window and regions are documented | wire | MMIO-033 |
| **TS-WIRE-MMIO-024** | Access denied range | wire | MMIO-008 |
| **TS-WIRE-MMIO-025** | Device-initiated MMIO request | wire | MMIO-012 |
| **TS-WIRE-MMIO-026** | MMIO write without data | wire | MMIO-037 |

### Device: SER

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-SER-001** | Serial configuration read-back | wire | SER-001, SER-029 |
| **TS-WIRE-SER-002** | Line settings change only on apply | manual | SER-013 |
| **TS-WIRE-SER-003** | Baud rate accuracy | manual | SER-002 |
| **TS-WIRE-SER-004** | Unsupported settings refuse apply | wire | SER-003, SER-014 |
| **TS-WIRE-SER-005** | Transmit request accepted in full | wire | SER-004, SER-017 |
| **TS-WIRE-SER-006** | Transmit under back-pressure | wire | SER-005, SER-018, SER-019 |
| **TS-WIRE-SER-007** | Malformed transmit requests | wire | SER-006, SER-020 |
| **TS-WIRE-SER-008** | Receive path | wire | SER-007, SER-021, SER-022 |
| **TS-WIRE-SER-009** | Break generated and detected | wire | SER-008, SER-023 |
| **TS-WIRE-SER-010** | Serial control and status registers | wire | SER-026, SER-027 |
| **TS-WIRE-SER-011** | Override disabled restores operation | wire | SER-025 |
| **TS-WIRE-SER-012** | Reserved parity and flow-control values | wire | SER-015, SER-016 |
| **TS-WIRE-SER-013** | Serial throughput soak | wire | SER-012 |
| **TS-WIRE-SER-014** | Reserved bits in serial messages | wire | SER-028 |
| **TS-WIRE-SER-015** | Line override drives the lines | wire | SER-011 |
| **TS-WIRE-SER-016** | Receive overrun event | wire | SER-009 |
| **TS-WIRE-SER-017** | Carrier-down event | wire | SER-024 |
| **TS-WIRE-SER-018** | Line timeout condition is documented | wire | SER-010 |
| **TS-WIRE-SER-019** | Loopback returns transmitted characters | wire | SER-030 |
| **TS-WIRE-SER-020** | Agent traffic is independent of transmit | wire | SER-031 |

### Device: GPIO

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-GPIO-001** | Configuration size and entry layout | wire | GPIO-001, GPIO-019 |
| **TS-WIRE-GPIO-002** | Indexes are unique and reserved bits are zero | wire | GPIO-020, GPIO-024 |
| **TS-WIRE-GPIO-003** | Line names are UTF-8 padded with NUL | wire | GPIO-002 |
| **TS-WIRE-GPIO-004** | Written name reads back | wire | GPIO-025 |
| **TS-WIRE-GPIO-005** | Get Values returns the level of each pin in order | wire | GPIO-003, GPIO-027 |
| **TS-WIRE-GPIO-006** | Set Values drives the pad and answers with the command | wire | GPIO-004, GPIO-028 |
| **TS-WIRE-GPIO-007** | Set Values applies every entry of one request | wire | GPIO-005 |
| **TS-WIRE-GPIO-008** | Direction decides which pins can be read and written | wire | GPIO-006, GPIO-035 |
| **TS-WIRE-GPIO-009** | Direction change takes effect on apply | wire | GPIO-037 |
| **TS-WIRE-GPIO-010** | Data commands on a Disabled pin return 0x42 | wire | GPIO-038 |
| **TS-WIRE-GPIO-011** | Default output is driven when the configuration is applied | wire | GPIO-007 |
| **TS-WIRE-GPIO-012** | Default output after a device reset | wire | GPIO-041 |
| **TS-WIRE-GPIO-013** | Interrupt configuration reads back the mode that was set | wire | GPIO-013 |
| **TS-WIRE-GPIO-014** | Interrupt during commands on other channels | manual | GPIO-016 |
| **TS-WIRE-GPIO-015** | Persistent-output status bit | wire | GPIO-017 |
| **TS-WIRE-GPIO-016** | Duplicate and out-of-range indexes set INDEX_ERROR | wire | GPIO-021, GPIO-022 |
| **TS-WIRE-GPIO-017** | Index is programmable over 12 bits | wire | GPIO-023 |
| **TS-WIRE-GPIO-018** | Index error clears through CLEAR_STATUS | wire | GPIO-050 |
| **TS-WIRE-GPIO-019** | Reserved status and control bits read zero | wire | GPIO-051 |
| **TS-WIRE-GPIO-020** | Set Values with reserved data is rejected | wire | GPIO-029 |
| **TS-WIRE-GPIO-021** | Unconfigured index returns 0x40 | wire | GPIO-030 |
| **TS-WIRE-GPIO-022** | GPIO request size limit | wire | GPIO-031 |
| **TS-WIRE-GPIO-023** | Mixed valid and unconfigured entries | wire | GPIO-032 |
| **TS-WIRE-GPIO-024** | Odd-length GPIO request is refused | wire | GPIO-033 |
| **TS-WIRE-GPIO-025** | Notification entries carry zero data | wire | GPIO-048 |
| **TS-WIRE-GPIO-026** | Hi-Z default output after apply | wire | GPIO-040 |
| **TS-WIRE-GPIO-027** | Hi-Z default with a persistent output after reset | wire | GPIO-042 |
| **TS-WIRE-GPIO-028** | Hi-Z default after a device reset | wire | GPIO-054 |
| **TS-WIRE-GPIO-029** | Interrupt commands on a pin without interrupts | wire | GPIO-044 |
| **TS-WIRE-GPIO-030** | Datagram used for every notification | wire | GPIO-046 |
| **TS-WIRE-GPIO-031** | Notifications over Interrupt IN | wire | GPIO-047 |
| **TS-WIRE-GPIO-032** | GPIO request rate | wire | GPIO-018 |
| **TS-WIRE-GPIO-033** | Names match the board definition | wire | GPIO-026 |
| **TS-WIRE-GPIO-034** | Reserved GPIO commands are refused | wire | GPIO-034 |
| **TS-WIRE-GPIO-035** | Enumerated values outside Table 77 fail apply | wire | GPIO-039 |
| **TS-WIRE-GPIO-036** | Reserved interrupt modes are refused | wire | GPIO-045 |
| **TS-WIRE-GPIO-037** | Interrupt-pending status | wire | GPIO-049 |
| **TS-WIRE-GPIO-038** | Channel reset restores the default output | wire | GPIO-052 |
| **TS-WIRE-GPIO-039** | Persistent output survives a channel reset | manual | GPIO-053 |
| **TS-WIRE-GPIO-040** | Output drive types | manual | GPIO-008 |
| **TS-WIRE-GPIO-041** | Input bias pull | wire | GPIO-009 |
| **TS-WIRE-GPIO-042** | Drive strength and slew rate | wire | GPIO-010 |
| **TS-WIRE-GPIO-043** | Bias strength applied or rejected the same way twice | wire | GPIO-043 |
| **TS-WIRE-GPIO-044** | Input debounce | manual | GPIO-011 |
| **TS-WIRE-GPIO-045** | Output persistence across a device reset | manual | GPIO-012 |
| **TS-WIRE-GPIO-046** | Interrupt notify with acknowledgement | wire | GPIO-014 |
| **TS-WIRE-GPIO-047** | Interrupt notify datagram | wire | GPIO-015 |
| **TS-WIRE-GPIO-048** | Disabled direction value | wire | GPIO-036 |

### Device: I2CC

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-I2CC-001** | Configuration size is 7 bytes | wire | I2CC-029 |
| **TS-WIRE-I2CC-002** | Speed code sets the SCL clock | manual | I2CC-001 |
| **TS-WIRE-I2CC-003** | Unsupported speed code is refused | wire | I2CC-071 |
| **TS-WIRE-I2CC-004** | Capability bits are truthful | wire | I2CC-016 |
| **TS-WIRE-I2CC-005** | Unsupported features ignore their control bits | manual | I2CC-064 |
| **TS-WIRE-I2CC-006** | Reserved register bits read as 0 | manual | I2CC-026, I2CC-027 |
| **TS-WIRE-I2CC-007** | Read returns the target's bytes | manual | I2CC-002, I2CC-024 |
| **TS-WIRE-I2CC-008** | Write stores the bytes | manual | I2CC-003 |
| **TS-WIRE-I2CC-009** | Write-read returns the bytes at the pointer | manual | I2CC-004 |
| **TS-WIRE-I2CC-010** | Write-read STOP between phases follows bit 7 | manual | I2CC-042, I2CC-043 |
| **TS-WIRE-I2CC-011** | Response header fields | wire | I2CC-022, I2CC-023 |
| **TS-WIRE-I2CC-012** | SMBus address-only, Send Byte and Receive Byte | manual | I2CC-049, I2CC-050, I2CC-051, I2CC-052 |
| **TS-WIRE-I2CC-013** | SMBus byte, word and block writes | manual | I2CC-005, I2CC-053, I2CC-057 |
| **TS-WIRE-I2CC-014** | SMBus Read Byte, Read Word and Process Call | manual | I2CC-054, I2CC-055, I2CC-056 |
| **TS-WIRE-I2CC-015** | SMBus block read and block process call | manual | I2CC-006, I2CC-047, I2CC-048 |
| **TS-WIRE-I2CC-016** | PEC byte passes through unchanged | manual | I2CC-007, I2CC-046 |
| **TS-WIRE-I2CC-017** | Data survives every speed and length | wire | I2CC-012 |
| **TS-WIRE-I2CC-018** | Request and response size bounds | manual | I2CC-011, I2CC-058 |
| **TS-WIRE-I2CC-019** | Invalid requests return 0x01 without bus activity | manual | I2CC-025 |
| **TS-WIRE-I2CC-020** | Address NACK returns 0x43 | manual | I2CC-008 |
| **TS-WIRE-I2CC-021** | Data NACK returns 0x43 and the bus is idle | manual | I2CC-044, I2CC-045 |
| **TS-WIRE-I2CC-022** | Arbitration lost returns 0x41 | manual | I2CC-010 |
| **TS-WIRE-I2CC-023** | Bus busy returns 0x42 | manual | I2CC-040 |
| **TS-WIRE-I2CC-024** | Channel 0 answers after a bus timeout | manual | I2CC-041 |
| **TS-WIRE-I2CC-025** | I2C throughput at every speed | wire | I2CC-020 |
| **TS-WIRE-I2CC-026** | Bus timeout returns 0x40 | manual | I2CC-009 |
| **TS-WIRE-I2CC-027** | Timeout and retry fields round trip | wire | I2CC-032 |
| **TS-WIRE-I2CC-028** | SCL low timeout limit | manual | I2CC-033 |
| **TS-WIRE-I2CC-029** | SDA low timeout limit | manual | I2CC-034 |
| **TS-WIRE-I2CC-030** | Timeout status bits stay set until cleared | manual | I2CC-017, I2CC-035 |
| **TS-WIRE-I2CC-031** | Arbitration retries | manual | I2CC-037, I2CC-036 |
| **TS-WIRE-I2CC-032** | Glitch filter width round trip | wire | I2CC-031 |
| **TS-WIRE-I2CC-033** | Glitch filter suppresses narrow spikes | manual | I2CC-038 |
| **TS-WIRE-I2CC-034** | Bus recovery frees SDA | manual | I2CC-013, I2CC-067 |
| **TS-WIRE-I2CC-035** | Recovery failure is reported | manual | I2CC-059 |
| **TS-WIRE-I2CC-036** | Last recovery outcome replaces the previous one | manual | I2CC-060 |
| **TS-WIRE-I2CC-037** | CLEAR_STATUS clears the recovery status bits | manual | I2CC-028 |
| **TS-WIRE-I2CC-038** | Automatic bus recovery starts without a request | manual | I2CC-014 |
| **TS-WIRE-I2CC-039** | No automatic recovery while it is disabled | manual | I2CC-039 |
| **TS-WIRE-I2CC-040** | Manual override drives SDA and SCL | manual | I2CC-015, I2CC-062 |
| **TS-WIRE-I2CC-041** | Override state is ignored while disabled | manual | I2CC-063 |
| **TS-WIRE-I2CC-042** | Host Notify arrives on Bulk IN | manual | I2CC-018 |
| **TS-WIRE-I2CC-043** | Host Notify capability bit | wire | I2CC-065 |
| **TS-WIRE-I2CC-044** | SMBALERT# raises a GPIO interrupt, the ARA read releases it | manual | I2CC-019 |
| **TS-WIRE-I2CC-045** | EEPROM write cycle shows as NACK, then ACK | wire | I2CC-069 |
| **TS-WIRE-I2CC-046** | Whole EEPROM image reads back in chunks | wire | I2CC-070 |
| **TS-WIRE-I2CC-047** | Reserved speed codes are rejected | wire | I2CC-021 |
| **TS-WIRE-I2CC-048** | Filter, timeout and retry fields default to 0 | wire | I2CC-030 |
| **TS-WIRE-I2CC-049** | TRIGGER_BUS_RECOVERY reads back as 0 | manual | I2CC-061 |
| **TS-WIRE-I2CC-050** | I2C throughput by speed and transfer size | wire | I2CC-072 |
| **TS-WIRE-I2CC-051** | Address bit 7 is reserved | manual | I2CC-066 |

### Device: EXT

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-EXT-001** | Vendor region avoids channel spaces | wire | EXT-005 |
| **TS-WIRE-EXT-002** | Vendor configuration region is readable | wire | EXT-001 |

### Device: MLTI

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-MLTI-001** | Concurrent mixed channels | wire | MLTI-001 |
| **TS-WIRE-MLTI-002** | Same-channel serialisation | wire | MLTI-002 |
| **TS-WIRE-MLTI-003** | Channel 0 under load | wire | MLTI-005 |
| **TS-WIRE-MLTI-004** | Responses are not interleaved | wire | MLTI-010 |
| **TS-WIRE-MLTI-005** | Disabled channel isolation | wire | MLTI-009 |
| **TS-WIRE-MLTI-006** | Blocked channel isolation | manual | MLTI-003 |
| **TS-WIRE-MLTI-007** | Serial full buffer isolation | manual | MLTI-007 |
| **TS-WIRE-MLTI-008** | Interrupt traffic during bulk traffic | wire | MLTI-004 |
| **TS-WIRE-MLTI-009** | No channel starves under saturation | wire | MLTI-008 |
| **TS-WIRE-MLTI-010** | Channel prioritisation policy | wire | MLTI-006 |

### Device: RAS

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-RAS-001** | Endpoint halt recovery | wire | RAS-001 |
| **TS-WIRE-RAS-002** | Port and bus reset recovery | wire | RAS-002 |
| **TS-WIRE-RAS-003** | Interrupted transfer is discarded | wire | RAS-003, RAS-014 |
| **TS-WIRE-RAS-004** | Short header is discarded | wire | RAS-004 |
| **TS-WIRE-RAS-005** | Oversized message is not executed | wire | RAS-005 |
| **TS-WIRE-RAS-006** | Unexpected zero-length packet | wire | RAS-006 |
| **TS-WIRE-RAS-007** | Malformed request handling | wire | RAS-007 |
| **TS-WIRE-RAS-008** | Service after fault | wire | RAS-008 |
| **TS-WIRE-RAS-009** | Halt clear discards an abandoned response | wire | RAS-013 |
| **TS-WIRE-RAS-010** | USB reset during an active transfer | wire | RAS-015 |
| **TS-WIRE-RAS-011** | Runtime configuration discarded on reset | wire | RAS-011 |
| **TS-WIRE-RAS-012** | GPIO default level on reset | wire | RAS-009 |
| **TS-WIRE-RAS-013** | Persisted output keeps its level | wire | RAS-018 |
| **TS-WIRE-RAS-014** | Hi-Z default after reset | wire | RAS-020 |
| **TS-WIRE-RAS-015** | Disabled pin stays inactive | wire | RAS-021 |
| **TS-WIRE-RAS-016** | Repeatability | wire | RAS-012 |
| **TS-WIRE-RAS-017** | Channel reset leaves other channels unchanged | wire | RAS-024 |
| **TS-WIRE-RAS-018** | Channel reset completion and self-clear | wire | RAS-025 |
| **TS-WIRE-RAS-019** | Repeated channel reset | wire | RAS-027 |
| **TS-WIRE-RAS-020** | No glitch on a persisted output | manual | RAS-019 |
| **TS-WIRE-RAS-021** | Request above channel size limit | wire | RAS-016 |
| **TS-WIRE-RAS-022** | Line overrides released by reset | wire | RAS-017 |
| **TS-WIRE-RAS-023** | Interrupt endpoint halt recovery | wire | RAS-026 |
| **TS-WIRE-RAS-024** | Channel reset mid-transaction | manual | RAS-010 |
| **TS-WIRE-RAS-025** | USB suspend and resume | wire | RAS-028 |

### Device: SEC

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-SEC-001** | Vendor region readable for trace data | wire | SEC-014 |
| **TS-WIRE-SEC-002** | Channel isolation under a malformed flood | wire | SEC-001 |
| **TS-WIRE-SEC-003** | Channel abuse does not slow other channels | wire | SEC-008 |
| **TS-WIRE-SEC-004** | Persistent configuration is protected | wire | SEC-002 |
| **TS-WIRE-SEC-005** | No message clears the lock | wire | SEC-010 |
| **TS-WIRE-SEC-006** | Runtime override allowed while locked | wire | SEC-011 |
| **TS-WIRE-SEC-007** | Channel reset keeps the lock | wire | SEC-015 |
| **TS-WIRE-SEC-008** | Refused access leaves the owning channel unchanged | wire | SEC-009 |
| **TS-WIRE-SEC-009** | SPDM session for whole-payload protection | wire | SEC-013 |
| **TS-WIRE-SEC-010** | Firmware update path | wire | SEC-006 |
| **TS-WIRE-SEC-011** | Manufacturing trace | wire | SEC-007 |

### Device: STRS

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-WIRE-STRS-001** | Long-duration soak | wire | STRS-001 |
| **TS-WIRE-STRS-002** | Hotplug cycling | wire | STRS-002 |
| **TS-WIRE-STRS-003** | Packet-boundary sweep, host to device | wire | STRS-007 |
| **TS-WIRE-STRS-004** | Packet-boundary sweep, device to host | wire | STRS-009 |
| **TS-WIRE-STRS-005** | Latency benchmark | manual | STRS-005 |
| **TS-WIRE-STRS-006** | Bandwidth benchmark | wire | STRS-006 |
| **TS-WIRE-STRS-007** | Aggregate bandwidth benchmark | wire | STRS-008 |
| **TS-WIRE-STRS-008** | Channel enable cycling | wire | STRS-010 |
| **TS-WIRE-STRS-009** | Power cycling | wire | STRS-003 |
| **TS-WIRE-STRS-010** | Per-channel latency | wire | STRS-011 |
| **TS-WIRE-STRS-011** | Notification burst | wire | STRS-012 |
| **TS-WIRE-STRS-012** | Packet fuzz soak | wire | STRS-004 |
| **TS-WIRE-STRS-013** | Throughput alone and under combined load | wire | STRS-016 |
| **TS-WIRE-STRS-014** | UART bit time under combined load | manual | STRS-017 |

### Linux driver: USB

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-USB-001** | Host ends a Bulk OUT message with a zero-length packet | driver | USB-030 |
| **TS-DRV-USB-002** | Host escalates USB error recovery | driver | USB-033 |
| **TS-DRV-USB-003** | Host checks a Bulk IN length against Size | driver | USB-031 |
| **TS-DRV-USB-004** | Host keeps a Bulk IN read pending | driver | USB-032 |
| **TS-DRV-USB-005** | Host reports a fatal transport error | driver | USB-034 |

### Linux driver: CFG

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-CFG-001** | Host restarts an interrupted configuration sequence | driver | CFG-062 |
| **TS-DRV-CFG-002** | Host updates control bits by read-modify-write | driver | CFG-046 |

### Linux driver: MSG

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-MSG-001** | Host rejects an unsupported OBMF-ICP version | driver | MSG-031 |
| **TS-DRV-MSG-002** | Host does not expose Channel 0 | driver | MSG-032 |
| **TS-DRV-MSG-003** | Host writes reserved bits as zero | driver | MSG-033 |

### Linux driver: MMIO

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-MMIO-001** | Host leaves an MMIO channel alone at bind | driver | MMIO-034 |
| **TS-DRV-MMIO-002** | Linux read of the window is one Short Read | driver | MMIO-035 |
| **TS-DRV-MMIO-003** | Linux write of the window is one Short Write | driver | MMIO-036 |

### Linux driver: GPIO

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-GPIO-001** | Line names through gpioinfo | driver | GPIO-002 |
| **TS-DRV-GPIO-002** | Input levels through gpioget | driver | GPIO-003 |
| **TS-DRV-GPIO-003** | Output levels through gpioset | driver | GPIO-004 |
| **TS-DRV-GPIO-004** | Direction through gpioinfo and gpioset | driver | GPIO-006 |
| **TS-DRV-GPIO-005** | Default outputs after the driver binds | driver | GPIO-007 |
| **TS-DRV-GPIO-006** | Interrupt edges through gpiomon | driver | GPIO-013 |
| **TS-DRV-GPIO-007** | Interrupt arming through gpiomon | driver | GPIO-013 |
| **TS-DRV-GPIO-008** | Interrupts while the other lines are in use | driver | GPIO-016 |
| **TS-DRV-GPIO-009** | Default output after a device reset through the driver | driver | GPIO-041 |
| **TS-DRV-GPIO-010** | Output drive type through gpioinfo | driver | GPIO-008 |
| **TS-DRV-GPIO-011** | Input bias through gpioget | driver | GPIO-009 |
| **TS-DRV-GPIO-012** | Input debounce through gpiomon | driver | GPIO-011 |
| **TS-DRV-GPIO-013** | Output persistence across a device reset through the driver | driver | GPIO-012 |

### Linux driver: SER

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-SER-001** | Line settings through stty | driver | SER-001 |
| **TS-DRV-SER-002** | Baud rate accuracy through the tty | manual | SER-002 |
| **TS-DRV-SER-003** | Unsupported settings through stty | driver | SER-003 |
| **TS-DRV-SER-004** | Transmit through the tty | driver | SER-004 |
| **TS-DRV-SER-005** | Receive through the tty | driver | SER-007 |
| **TS-DRV-SER-006** | Break through the tty | driver | SER-008 |
| **TS-DRV-SER-007** | Serial overrun reaches the driver | driver | SER-009 |
| **TS-DRV-SER-008** | Serial soak through the tty | driver | SER-012 |
| **TS-DRV-SER-009** | Loopback through the tty | driver | SER-030 |
| **TS-DRV-SER-010** | Agent traffic through the tty | driver | SER-031 |

### Linux driver: I2CC

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-I2CC-001** | Absent target through i2cdetect and i2cget | driver | I2CC-008 |
| **TS-DRV-I2CC-002** | Reads through i2ctransfer | driver | I2CC-002 |
| **TS-DRV-I2CC-003** | Writes through i2ctransfer | driver | I2CC-003 |
| **TS-DRV-I2CC-004** | Write-read through i2ctransfer | driver | I2CC-004 |
| **TS-DRV-I2CC-005** | SMBus Write Byte through i2cset | driver | I2CC-005 |
| **TS-DRV-I2CC-006** | SMBus block read through i2cget | driver | I2CC-006 |
| **TS-DRV-I2CC-007** | PEC byte through i2cset | driver | I2CC-007 |
| **TS-DRV-I2CC-008** | Write size bound through i2ctransfer | driver | I2CC-011 |
| **TS-DRV-I2CC-009** | Data integrity through i2ctransfer | driver | I2CC-012 |
| **TS-DRV-I2CC-010** | Arbitration loss reaches the user as an error | driver | I2CC-010 |
| **TS-DRV-I2CC-011** | I2C throughput through i2ctransfer | manual | I2CC-020 |
| **TS-DRV-I2CC-012** | Bus timeout reaches the user as an error | driver | I2CC-009 |
| **TS-DRV-I2CC-013** | EEPROM write cycle through the at24 driver | driver | I2CC-069 |
| **TS-DRV-I2CC-014** | Whole EEPROM image through the at24 driver | driver | I2CC-070 |
| **TS-DRV-I2CC-015** | Host answers Host Notify | driver | I2CC-068 |
| **TS-DRV-I2CC-016** | I2C request rate by transfer size through i2ctransfer | driver | I2CC-072 |

### Linux driver: MLTI

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-MLTI-001** | Concurrent mixed channels through Linux | driver | MLTI-001 |
| **TS-DRV-MLTI-002** | Host serves other channels while one waits | driver | MLTI-011 |
| **TS-DRV-MLTI-003** | Host matches responses to channels | driver | MLTI-012 |
| **TS-DRV-MLTI-004** | Host keeps one request per channel | driver | MLTI-013 |
| **TS-DRV-MLTI-005** | Blocked I2C bus through Linux | manual | MLTI-003 |
| **TS-DRV-MLTI-006** | Full tty buffer through Linux | manual | MLTI-007 |

### Linux driver: RAS

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-RAS-001** | Host reads discovery again after a reset | driver | RAS-029 |
| **TS-DRV-RAS-002** | Host removes interfaces when the Device leaves | driver | RAS-030 |
| **TS-DRV-RAS-003** | Host recovers without a rebind | driver | RAS-031 |

### Linux driver: SEC

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-SEC-001** | Host leaves lock and commit bits alone | driver | SEC-016 |
| **TS-DRV-SEC-002** | Host never persists a runtime change | driver | SEC-017 |
| **TS-DRV-SEC-003** | Host discards a malformed response | driver | SEC-019 |
| **TS-DRV-SEC-004** | MMIO window is for privileged users | driver | SEC-018 |

### Linux driver: STRS

| Id | Title | Kind | Covers |
|---|---|---|---|
| **TS-DRV-STRS-001** | Driver soak | driver | STRS-013 |
| **TS-DRV-STRS-002** | Driver rebind cycling | driver | STRS-014 |
| **TS-DRV-STRS-003** | Driver hotplug cycling | driver | STRS-015 |
| **TS-DRV-STRS-004** | Driver throughput alone and under combined load | driver | STRS-018 |
