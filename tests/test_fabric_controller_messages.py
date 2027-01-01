"""What a CORE controller line counts as, and which BMC controller a map names (#2040, #1996).

The controller texts are the ones FreeBSD's mpr(4) driver prints (sys/dev/mpr,
releases 11.3 to 14.1) with made-up values.
"""

from __future__ import annotations

import json
import re
import unittest

from app.config import SystemConfig, TrueNASConfig
from app.models.domain import InventorySnapshot, SasFabricSnapshot, SlotState, SlotView
from app.services.inventory import InventoryService
from app.services.sas_fabric import (
    CORE_MPR_DMESG_EVENTS_COMMAND,
    EARLIER_CORE_MPR_DMESG_EVENTS_COMMAND,
    build_sas_fabric_snapshot,
)
from app.services.sas_fabric_parsers import parse_mpr_dmesg_events
from app.services.ssh_probe import SSHCommandResult

NORMAL = (
    "<Avago Technologies (LSI) SAS3008> port 0xe000-0xe0ff mem 0xfb240000-0xfb24ffff irq 26 at device 0.0 on pci1",
    "<Broadcom Inc. (LSI) SAS3816> mem 0xfb000000-0xfb0fffff at device 0.0 numa-domain 1 on pci9",
    "Firmware: 16.00.12.00, Driver: 23.00.00.00-fbsd",
    "IOCCapabilities: 7a85c<ScsiTaskFull,DiagTrace,SnapBuf,EEDP,TransRetry,EventReplay,MSIXIndex,HostDisc>",
    "HBA is in Configurable Secure mode",
    "Found device <401<SspTarg>,End Device> <12.0Gbps> handle<0x000b> enclosureHandle<0x0002> slot 3",
    "Found PCIe device <20<NvmeDev>,End Device> <8.0GT/s> handle<0x0011> enclosureHandle<0x0002> slot 1",
    "At enclosure level 0 and connector name (    )",
    "SAS Address for SATA device = 112233445566778",
    "LUN 0 for target ID 4 is formatted for EEDP support.",
    "Sending StopUnit: path (xpt0:mpr0:0:4:ffffffff):  handle 11",
    "Incrementing SSU count",
    "Completing stop unit for (xpt0:mpr0:0:4:ffffffff):",
    "Decrementing SSU count.",
)
FAULTS = (
    "IOC Fault 0x40002651, Resetting",
    "IOC in unknown state 0x50000000",
    "Failed to get IOC Facts with error 6, exit",
    "Doorbell handshake failed",
    "Temperature Threshold flags 0     exceeded for Sensor: 0 !!!",
    "Current Temp in Celsius: 106",
    "Reinitializing controller",
    "Calling Reinit from mpr_wait_command, timeout=60, elapsed=60",
    "Command timeout on target 4(0x000b), 60000 set, 60.1 elapsed",
    "Sending logical unit reset to target 4 lun 0",
    "mprsas_prepare_remove: Sending reset for target ID 4",
    "clearing target 4 handle 0x000b",
    "No pending commands: starting remove_device",
    "SMP command timed out during discovery for expander with SAS Address 112233445566778 and handle 0x9.",
    "PCIe Host Reset failed on DevHandle 0x11",
    "HBA is in Non Secure mode",
    "Controller reported scsi ioc terminated tgt 4 SMID 1021 loginfo 31080000",
    "log_info(0x31120303): originator(PL), code(0x12), sub_code(0x0303)",
    # A normal beginning does not hide a fault behind it.
    "Found device <401<SspTarg>,End Device> <Speed Negotiation Failed> handle<0x000b> enclosureHandle<0x0002> slot 3",
    "Firmware: 16.00.12.00, Driver: 23.00.00.00-fbsd failed to start",
)
UNKNOWN = (
    "a text no list knows",
    "Out of chain frames, consider increasing hw.mpr.max_chains.",
    "Found device <401<SspTarg>,End Device> <LinkRate Unknown> handle<0x000b> enclosureHandle<0x0002> slot 3",
    "Firmware: 16.00.12.00, Driver: 23.00.00.00-fbsd and something else",
)

# The same for the lines about one disk (sys/cam).
DISK_NORMAL = (
    "CAM status: CCB request completed without error",
    "SCSI status: OK",
    "SCSI sense: NO SENSE asc:0,0 (No additional sense information)",
    "SCSI sense: NO SENSE asc:0,16 (Operation in progress)",
    "SCSI sense: NO SENSE asc:0,1c (Verify operation in progress)",
    "SCSI sense: NO SENSE asc:0,1d (ATA pass through information available)",
    "SCSI sense: NO SENSE asc:0,1f (Logical unit transitioning to another power condition)",
    "SCSI sense: NO SENSE asc:0,20 (Extended copy information available)",
    "SCSI sense: UNIT ATTENTION asc:2a,1 (Mode parameters changed)",
    "READ(10). CDB: 28 00 00 00 10 00 00 00 08 00 ",
    "Info: 0x1000",
    "Field Replaceable Unit: 2",
)
DISK_ERRORS = (
    # The disk is gone.
    "CAM status: Device Not Present",
    "CAM status: Selection Timeout",
    "CAM status: Initiator/Target Nexus Lost",
    "Invalidating pack",
    "Periph destroyed",
    "SCSI sense: NOT READY asc:5,0 (Logical unit does not respond to selection)",
    "SCSI sense: ILLEGAL REQUEST asc:25,0 (Logical unit not supported)",
    "SCSI sense: UNIT ATTENTION asc:29,7 (I_T nexus loss occurred)",
    "Error 5, Periph was invalidated",
    # The kernel's own name of the key; no rule knows the code.
    "SCSI sense: HARDWARE FAILURE asc:7f,7e (Unknown text)",
    # A command line with more behind it is not only the command.
    "READ(10). CDB: 28 00 00 00 10 00 00 00 08 00 length 4096 SMID 9 Command timeout on target 11(0x000b)",
)
DISK_WARNINGS = (
    # Printed only when the kernel did not requeue the command.
    "CAM status: Unconditionally Re-queue Request",
    "CAM status: Auto-Sense Retrieval Failed",
    "CAM status: SCSI Bus Reset Sent/Received",
    "CAM status: Unknown (0x1f)",
    "SCSI status: Queue Full",
    "SCSI status: Unknown 0x1f",
    "SCSI sense: NOT READY asc:3a,0 (Medium not present)",
    "SCSI sense: ILLEGAL REQUEST asc:24,0 (Invalid field in CDB)",
    "SCSI sense: UNIT ATTENTION asc:29,1 (Power on occurred)",
    "SCSI sense: No sense data present",
    "SCSI sense: NO SENSE asc:zz,0 (No additional sense information)",
    "SCSI sense: NO SENSE asc:38,7 (Thin provisioning soft threshold reached)",
    "SCSI sense: NO SENSE asc:0,17 (Cleaning requested)",
    "SCSI sense: NO SENSE asc:7f,7e (Unknown text)",
    "Attempting to start unit",
    "a text no list knows",
)


def severities(line: str) -> tuple[str, str, str, dict]:
    """The severity of one line in each place that shows it, and its controller's summary."""
    parsed = parse_mpr_dmesg_events(line)
    summary = parsed["by_controller"]["mpr0"]
    return (
        parsed["recent_events"][0]["severity"],
        summary["recent_events"][0]["severity"],
        summary["event_table"]["rows"][0]["severity"],
        summary,
    )


class ControllerMessageTests(unittest.TestCase):
    def assert_counts_as(self, line: str, severity: str) -> dict:
        *shown, summary = severities(line)
        self.assertEqual(shown, [severity] * 3)
        self.assertEqual(summary["error_count"], int(severity == "error"))
        self.assertEqual(summary["warning_count"], int(severity == "warning"))
        return summary

    def test_a_controller_line_counts_as_what_it_says(self) -> None:
        for severity, messages in (("info", NORMAL), ("error", FAULTS), ("warning", UNKNOWN)):
            for message in messages:
                with self.subTest(severity=severity, message=message):
                    self.assert_counts_as(f"mpr0: {message}", severity)

    def test_a_disk_line_is_quiet_only_when_it_is_known_to_be_normal(self) -> None:
        for severity, messages in (("info", DISK_NORMAL), ("error", DISK_ERRORS), ("warning", DISK_WARNINGS)):
            for message in messages:
                with self.subTest(severity=severity, message=message):
                    self.assert_counts_as(f"(da3:mpr0:0:11:0): {message}", severity)

    def test_the_summary_line_says_how_many_controller_lines_are_errors(self) -> None:
        start = "\n".join(f"mpr0: {message}" for message in NORMAL[2:4])
        healthy = parse_mpr_dmesg_events(start)["by_controller"]["mpr0"]
        faulty = parse_mpr_dmesg_events(f"{start}\nmpr0: {FAULTS[0]}")["by_controller"]["mpr0"]
        unknown = parse_mpr_dmesg_events(f"{start}\nmpr0: {UNKNOWN[0]}")["by_controller"]["mpr0"]
        self.assertEqual(healthy["operator_summary"], "Kernel reported 2 MPR/CAM events")
        self.assertEqual(unknown["operator_summary"], "Kernel reported 3 MPR/CAM events: 1 warning")
        self.assertEqual(faulty["operator_summary"], "Kernel reported 3 MPR/CAM events: 1 error")

    def test_the_summary_line_names_a_disks_warnings_when_it_has_no_error(self) -> None:
        warning = "(da3:mpr0:0:11:0): SCSI sense: UNIT ATTENTION asc:29,1 (Power on occurred)"
        error = "(da3:mpr0:0:11:0): CAM status: CCB request aborted by the host"
        for lines, end in (
            ([warning], ": 0 errors, 0 retries, 1 warning"),
            ([warning, warning], ": 0 errors, 0 retries, 2 warnings"),
            ([warning, error], ": 1 errors, 0 retries"),
        ):
            with self.subTest(lines=len(lines), end=end):
                summary = parse_mpr_dmesg_events("\n".join(lines))["by_device"]["da3"]["operator_summary"]
                self.assertTrue(summary.endswith(end), summary)

    def test_a_line_under_another_name_belongs_to_the_disk_at_that_target(self) -> None:
        message = "CAM status: Command timeout"
        for stamp in ("", "[12.5] ", "Jan  1 00:00:00 nas kernel: ", "Jan  1 00:00:00 nas "):
            for name in ("pass3", "probe0", "noperiph"):
                with self.subTest(stamp=stamp, name=name):
                    parsed = parse_mpr_dmesg_events(f"{stamp}({name}:mpr0:0:11:0): {message}")
                    self.assertEqual(list(parsed["by_controller_target"]), ["mpr0:11"])
                    disk = parsed["by_controller_target"]["mpr0:11"]
                    self.assertEqual((disk["error_count"], disk["targets"]), (1, ["11"]))
                    self.assertEqual(parsed["by_controller"]["mpr0"]["error_count"], 1)
                    # It is no disk's own name, so no disk is named by it.
                    self.assertEqual((disk["devices"], parsed["by_device"]), ([], {}))
        # The driver prints this number where a command has no target.
        parsed = parse_mpr_dmesg_events(f"(noperiph:mpr0:0:4294967295:0): {message}")
        self.assertEqual(parsed["event_count"], 1)
        self.assertEqual(parsed["by_controller_target"], {})
        self.assertEqual(parsed["by_controller"]["mpr0"]["targets"], [])

    def test_the_log_is_filtered_by_the_names_that_are_read(self) -> None:
        pattern = re.compile(CORE_MPR_DMESG_EVENTS_COMMAND.split("egrep '", 1)[1].split("'", 1)[0])
        self.assertEqual(CORE_MPR_DMESG_EVENTS_COMMAND.count(pattern.pattern), 2)
        for name in ("da3", "pass3", "probe0", "noperiph"):
            self.assertTrue(pattern.search(f"Jan  1 00:00:00 nas kernel: ({name}:mpr0:0:11:0): text"), name)
        self.assertFalse(pattern.search("Jan  1 00:00:00 nas kernel: (ada3:ahcich0:0:0:0): text"))

    def test_a_sense_event_has_its_decoded_severity_everywhere(self) -> None:
        cases = {
            "UNIT ATTENTION asc:29,7 (I_T nexus loss occurred)": "error",
            "UNIT ATTENTION asc:29,1 (Power on occurred)": "warning",
            # No rule for the code: the disk's own word stands.
            "HARDWARE ERROR asc:7f,7e (Unknown hardware fault)": "error",
            "NO SENSE asc:0,0 (No additional sense information)": "info",
        }
        for sense, severity in cases.items():
            with self.subTest(sense=sense):
                self.assert_counts_as(f"(da3:mpr0:0:11:0): SCSI sense: {sense}", severity)

    def test_a_saved_list_with_the_earlier_log_command_reads_the_new_one_once(self) -> None:
        service = object.__new__(InventoryService)
        service.system = SystemConfig(id="core", truenas=TrueNASConfig(platform="core"))
        # The adapters are answered, so no read of theirs comes first.
        answered = ["sudo -n /usr/sbin/mprutil show adapters", EARLIER_CORE_MPR_DMESG_EVENTS_COMMAND]
        for _ in range(2):
            results = [SSHCommandResult(command=command, ok=True, stdout="") for command in answered]
            answered += service._ssh_inventory_enrichment_probe_commands(results)
        self.assertEqual(answered.count(CORE_MPR_DMESG_EVENTS_COMMAND), 1)
        # A command that someone wrote for this system stays the only one.
        own = EARLIER_CORE_MPR_DMESG_EVENTS_COMMAND.replace("4000", "9000")
        self.assertEqual(service._core_mpr_dmesg_probe_commands([SSHCommandResult(command=own, ok=True, stdout="")]), [])


class BmcControllerNumberTests(unittest.TestCase):
    def fabric(self, *controller_ids: int | None) -> SasFabricSnapshot:
        slots = [
            SlotView(
                slot=index, slot_label=f"{index:02d}", row_index=0, column_index=index, present=True,
                state=SlotState.healthy, raw_status={"bmc_physical_index": index, "bmc_controller_id": number},
            )
            for index, number in enumerate(controller_ids)
        ]
        return build_sas_fabric_snapshot(
            system=SystemConfig(id="bmc", label="BMC", truenas=TrueNASConfig(platform="ipmi")),
            snapshot=InventorySnapshot(slots=slots, refresh_interval_seconds=30),
            ssh_outputs={},
        )

    def test_any_mix_of_bmc_controller_numbers_draws_the_map(self) -> None:
        cases = {
            (None,): ("ipmi", {"BMC slot inventory": [0]}),
            (0,): ("0", {"BMC controller 0": [0]}),
            (1,): ("1", {"BMC controller 1": [0]}),
            (1, 0): ("0, 1", {"BMC controller 0": [1], "BMC controller 1": [0]}),
            (None, 0, 10, 2): (
                "0, 2, 10",
                {"BMC slot inventory": [0], "BMC controller 0": [1], "BMC controller 10": [2], "BMC controller 2": [3]},
            ),
        }
        for numbers, (name, paths) in cases.items():
            with self.subTest(controller_ids=numbers):
                # Through the JSON the page and the API are given.
                payload = json.loads(self.fabric(*numbers).model_dump_json())
                controllers = [node for node in payload["nodes"] if node["kind"] == "controller"]
                self.assertEqual([node["raw_id"] for node in controllers], [name])
                self.assertEqual(controllers[0]["raw"]["device"], name)
                self.assertEqual({path["label"]: path["slots"] for path in payload["paths"]}, paths)
                bays = {node["slot"]: node["raw"]["bmc_controller_id"] for node in payload["nodes"] if node["kind"] == "bay"}
                self.assertEqual(bays, dict(enumerate(numbers)))


if __name__ == "__main__":
    unittest.main()
