"""Unit tests for Xiaomi/Redmi RCSP protocol packets and Linux desktop service."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from controllers.bluetooth.rcsp import RcspPacket
from controllers.bluetooth.redmi_buds_8_pro import (
    OPCODE_GET_CONFIG,
    OPCODE_GET_DEVICE_INFO,
    OPCODE_GET_DEVICE_RUN_INFO,
    RedmiBuds8ProService,
    build_adaptive_sound_frame,
    build_adaptive_volume_frame,
    build_auto_answer_frame,
    build_dual_connection_frame,
    build_find_earbuds_frame,
    build_immersive_commute_frame,
    build_in_ear_detection_frame,
    build_press_hold_cycle_frame,
    build_smart_anc_frame,
    build_spatial_audio_frame,
    build_spatial_scene_frame,
    decode_noise_cycle_mask,
    encode_noise_cycle_mask,
)


class RedmiBuds8ProProtocolTests(unittest.TestCase):
    def test_smart_anc_frames(self):
        self.assertEqual(build_smart_anc_frame(0x12, True).hex(), "fedcbac4f200051203002501ef")
        self.assertEqual(build_smart_anc_frame(0x13, False).hex(), "fedcbac4f200051303002500ef")

    def test_immersive_commute_frames(self):
        self.assertEqual(build_immersive_commute_frame(0x20, "off").hex(), "fedcbac4f200052003004a00ef")
        self.assertEqual(build_immersive_commute_frame(0x21, "airplane").hex(), "fedcbac4f200052103004a01ef")
        self.assertEqual(build_immersive_commute_frame(0x22, "public_transit").hex(), "fedcbac4f200052203004a02ef")
        self.assertEqual(build_immersive_commute_frame(0x23, "train").hex(), "fedcbac4f200052303004a03ef")

    def test_press_hold_cycle_bitmask_matches_xiaomitws(self):
        # Transparency (bit 2 = 4) + Off (bit 0 = 1) => 0x05; right unchanged => 0xFF
        mask = encode_noise_cycle_mask(["transparency", "off"])
        self.assertEqual(mask, 0x05)
        self.assertEqual(decode_noise_cycle_mask(mask), ["transparency", "off"])
        frame = build_press_hold_cycle_frame(0x30, "left", ["transparency", "off"])
        self.assertEqual(frame.hex(), "fedcbac4f200063004000a05ffef")
        with self.assertRaises(ValueError):
            encode_noise_cycle_mask(["off"])

    def test_spatial_audio_and_other_configs(self):
        self.assertEqual(build_spatial_audio_frame(0x40, False, False).hex(), "fedcbac4f200054003001d02ef")
        self.assertEqual(build_spatial_audio_frame(0x41, True, False).hex(), "fedcbac4f200054103001d03ef")
        self.assertEqual(build_spatial_audio_frame(0x42, True, True).hex(), "fedcbac4f200054203001d0bef")
        self.assertEqual(build_spatial_scene_frame(0x43, "music").hex(), "fedcbac4f20006430400360102ef")
        self.assertEqual(build_adaptive_sound_frame(0x44, True).hex(), "fedcbac4f200054403002901ef")
        self.assertEqual(build_in_ear_detection_frame(0x45, False).hex(), "fedcbac408000445020601ef")
        self.assertEqual(build_dual_connection_frame(0x46, True).hex(), "fedcbac4f200054603000401ef")
        self.assertEqual(build_auto_answer_frame(0x47, True).hex(), "fedcbac4f200054703000301ef")
        self.assertEqual(build_adaptive_volume_frame(0x48, True).hex(), "fedcbac4f200054803004801ef")
        self.assertEqual(build_find_earbuds_frame(0x49, True, "left").hex(), "fedcbac4f20006490400090101ef")

    def test_clean_disconnected_defaults_and_preferences_only_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_file = Path(tmp) / "preferences.json"
            svc = RedmiBuds8ProService(state_path=prefs_file, enable_bluetooth_auto=False, enable_audio=False)
            state = svc.get_state()

            # Zero fake placeholders when disconnected
            self.assertFalse(state["device"]["connected"])
            self.assertEqual(state["device"]["mode"], "disconnected")
            self.assertEqual(state["device"]["firmware"], "")
            self.assertEqual(state["device"]["serial"], "")
            self.assertIsNone(state["battery"]["left"])
            self.assertIsNone(state["battery"]["right"])
            self.assertIsNone(state["battery"]["case"])

            # Hardware controls require a live connection by default
            with self.assertRaises(ConnectionError):
                svc.set_noise_control(mode="anc")

            # UI preferences work offline and persist without personal device telemetry
            updated = svc.set_additional_settings(color="blue", show_case=True)
            self.assertEqual(updated["device"]["color"], "blue")
            self.assertTrue(updated["battery"]["show_case"])

            raw = json.loads(prefs_file.read_text(encoding="utf-8"))
            self.assertEqual(set(raw.keys()), {"color", "show_case", "commute_volume", "theme"})

            svc2 = RedmiBuds8ProService(state_path=prefs_file, enable_bluetooth_auto=False, enable_audio=False)
            reloaded = svc2.get_state()
            self.assertEqual(reloaded["device"]["color"], "blue")
            self.assertTrue(reloaded["battery"]["show_case"])

    def test_service_state_transitions_and_custom_eq_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs_file = Path(tmp) / "preferences.json"
            svc = RedmiBuds8ProService(
                state_path=prefs_file,
                enable_bluetooth_auto=False,
                allow_offline=True,
                enable_audio=False,
            )

            s = svc.set_noise_control(mode="anc", anc_level=15, smart_anc=True)
            self.assertEqual(s["noise"]["mode"], "anc")
            self.assertEqual(s["noise"]["anc_level"], 15)
            self.assertTrue(s["noise"]["smart_anc"])

            s = svc.set_noise_control(mode="transparency", transparency_level=2)
            self.assertEqual(s["noise"]["mode"], "transparency")
            self.assertEqual(s["noise"]["transparency_level"], 2)

            s = svc.set_immersive_commute("train")
            self.assertEqual(s["immersive_commute"], "train")
            self.assertEqual(s["noise"]["mode"], "anc")

            s = svc.set_gesture("swipe", "left", "none")
            self.assertEqual(s["gestures"]["swipe"]["left"], "none")
            self.assertIn("05 00 02 05 08 FF EF", s["bluetooth"]["last_tx_hex"])

            s = svc.set_press_hold_modes("left", ["anc", "transparency", "off"])
            self.assertEqual(s["gestures"]["hold_modes"]["left"], ["anc", "transparency", "off"])

            # Custom EQ (profile 10) must be rejected
            with self.assertRaises(ValueError):
                svc.set_audio_effects(eq_preset="custom")

    def test_rx_decoders_identity_run_info_and_wearing(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )

            # DeviceInfo response (0x02): fw 3.2.2.6 (0x3226), VID 0x2717 / PID 0x50E5, battery L=90 R=85+chg Case=70
            dev_info_payload = bytes([
                0x00, 0x10,
                0x03, 0x01, 0x32, 0x26,
                0x05, 0x03, 0x27, 0x17, 0x50, 0xE5,
                0x04, 0x07, 90, 0x80 | 85, 70,
            ])
            svc._handle_rx_packet(None, RcspPacket(0x04, OPCODE_GET_DEVICE_INFO, dev_info_payload))

            st = svc.get_state()
            self.assertEqual(st["device"]["firmware"], "3.2.2.6")
            self.assertEqual(st["device"]["vid"], "0x2717")
            self.assertEqual(st["device"]["pid"], "0x50E5")
            self.assertEqual(st["device"]["model_id"], "miwear.headphone.p76gl")
            self.assertEqual(st["device"]["sale_model"], "M2535E1")
            self.assertEqual(st["battery"]["left"], 90)
            self.assertFalse(st["battery"]["left_charging"])
            self.assertEqual(st["battery"]["right"], 85)
            self.assertTrue(st["battery"]["right_charging"])
            self.assertEqual(st["battery"]["case"], 70)
            self.assertTrue(st["battery"]["case_available"])

            # RunInfo response (0x09): tag 0x09 (1-byte mode=anc), tag 0x0A (in-ear detection off = 0x01)
            run_info_payload = bytes([0x00, 0x11, 0x02, 0x09, 0x01, 0x02, 0x0A, 0x01])
            svc._handle_rx_packet(None, RcspPacket(0x04, OPCODE_GET_DEVICE_RUN_INFO, run_info_payload))
            st = svc.get_state()
            self.assertEqual(st["noise"]["mode"], "anc")
            self.assertFalse(st["additional_settings"]["in_ear_detection"])

            # Config 0x000C (InEarState): left in_ear (0x08), right in_case (0x01)
            in_ear_payload = bytes([0x00, 0x12, 0x03, 0x00, 0x0C, 0x09])
            svc._handle_rx_packet(None, RcspPacket(0x04, OPCODE_GET_CONFIG, in_ear_payload))
            st = svc.get_state()
            self.assertEqual(st["device"]["wearing"], {"left": "in_ear", "right": "in_case"})

    def test_scan_bluetooth_filters_mac_beacons_and_sorts_supported_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )

            def fake_btctl(args, timeout=8.0):
                if args == ["power", "on"]:
                    return (0, "Changing power on succeeded")
                if args[:1] == ["--timeout"] and args[2:] == ["scan", "bredr"]:
                    return (0, "SetDiscoveryFilter success\nDiscovery started")
                if args == ["devices", "Connected"]:
                    return (0, "")
                if args == ["devices", "Paired"]:
                    return (0, "Device 11:22:33:44:55:66 Speaker Box\n")
                if args == ["devices"]:
                    return (
                        0,
                        "\n".join([
                            "Device 11:22:33:44:55:66 Speaker Box",
                            "Device AA:BB:CC:DD:EE:FF AA-BB-CC-DD-EE-FF",
                            "Device 10:20:30:40:50:60 REDMI Buds 8 Pro",
                        ]),
                    )
                return (0, "")

            with (
                patch("controllers.bluetooth.redmi_buds_8_pro.sys.platform", "linux"),
                patch.object(svc, "_run_bluetoothctl", side_effect=fake_btctl),
            ):
                devs = svc.scan_bluetooth_devices(active_discovery=True, discovery_seconds=4)

            self.assertEqual([d["name"] for d in devs], ["REDMI Buds 8 Pro", "Speaker Box"])
            self.assertTrue(devs[0]["supported"])
            self.assertFalse(devs[0]["paired"])
            self.assertFalse(devs[0]["connected"])
            self.assertTrue(devs[1]["paired"])

    def test_ensure_bluez_pairs_trusts_and_connects_unpaired_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            calls = []
            state = {"paired": False, "trusted": False, "connected": False}

            def fake_btctl(args, timeout=8.0):
                calls.append(args)
                if args == ["info", "10:20:30:40:50:60"]:
                    return (
                        0,
                        f"Device 10:20:30:40:50:60 (public)\n"
                        f"\tPaired: {'yes' if state['paired'] else 'no'}\n"
                        f"\tTrusted: {'yes' if state['trusted'] else 'no'}\n"
                        f"\tConnected: {'yes' if state['connected'] else 'no'}\n",
                    )
                if "pair" in args:
                    state["paired"] = True
                    return (0, "Pairing successful")
                if args == ["trust", "10:20:30:40:50:60"]:
                    state["trusted"] = True
                    return (0, "trust succeeded")
                if "connect" in args:
                    state["connected"] = True
                    return (0, "Connection successful")
                return (0, "")

            with patch.object(svc, "_run_bluetoothctl", side_effect=fake_btctl), patch("time.sleep"):
                fresh = svc._ensure_bluez_paired_and_connected("10:20:30:40:50:60")

            self.assertTrue(fresh)
            self.assertIn(["pairable", "on"], calls)
            self.assertIn(["--agent", "NoInputNoOutput", "pair", "10:20:30:40:50:60"], calls)
            self.assertIn(["trust", "10:20:30:40:50:60"], calls)
            self.assertIn(["connect", "10:20:30:40:50:60"], calls)

    def test_ensure_bluez_resets_adapter_on_socket_error_when_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            calls = []
            connect_attempts = {"count": 0}
            connected = {"value": False}

            def fake_btctl(args, timeout=8.0):
                calls.append(args)
                if args == ["info", "10:20:30:40:50:60"]:
                    return (
                        0,
                        f"Device 10:20:30:40:50:60 (public)\n"
                        f"\tPaired: yes\n\tTrusted: yes\n"
                        f"\tConnected: {'yes' if connected['value'] else 'no'}\n",
                    )
                if args == ["devices", "Connected"]:
                    return (0, "")
                if args == ["connect", "10:20:30:40:50:60"]:
                    connect_attempts["count"] += 1
                    if connect_attempts["count"] == 1:
                        return (1, "Failed to connect: org.bluez.Error.Failed br-connection-create-socket")
                    connected["value"] = True
                    return (0, "Connection successful")
                return (0, "")

            with patch.object(svc, "_run_bluetoothctl", side_effect=fake_btctl), patch("time.sleep"):
                fresh = svc._ensure_bluez_paired_and_connected("10:20:30:40:50:60")

            self.assertTrue(fresh)
            self.assertEqual(connect_attempts["count"], 2)
            self.assertIn(["power", "off"], calls)
            self.assertGreaterEqual(calls.count(["power", "on"]), 2)

    def test_ensure_bluez_skips_adapter_reset_when_other_device_connected(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            calls = []

            def fake_btctl(args, timeout=8.0):
                calls.append(args)
                if args == ["info", "10:20:30:40:50:60"]:
                    return (0, "Device 10:20:30:40:50:60 (public)\n\tPaired: yes\n\tTrusted: yes\n\tConnected: no\n")
                if args == ["devices", "Connected"]:
                    return (0, "Device AA:BB:CC:DD:EE:01 Bluetooth Mouse\n")
                if args == ["connect", "10:20:30:40:50:60"]:
                    return (1, "Failed to connect: org.bluez.Error.Failed br-connection-create-socket")
                return (0, "")

            with patch.object(svc, "_run_bluetoothctl", side_effect=fake_btctl), patch("time.sleep"):
                with self.assertRaises(RuntimeError) as ctx:
                    svc._ensure_bluez_paired_and_connected("10:20:30:40:50:60")

            self.assertNotIn(["power", "off"], calls)
            self.assertIn("br-connection-create-socket", str(ctx.exception))
            self.assertIn("Re-pair", str(ctx.exception))

    def test_ensure_bluez_force_repair_removes_scans_and_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            calls = []
            scan_calls = []
            state = {"exists": True, "paired": True, "trusted": True, "connected": False}

            def fake_scan(mode, seconds, *, stop_on_supported=False, stop_on_address=None):
                scan_calls.append((mode, seconds, stop_on_supported, stop_on_address))
                state["exists"] = True
                return (0, "[NEW] Device 10:20:30:40:50:60 REDMI Buds 8 Pro", True)

            def fake_btctl(args, timeout=8.0):
                calls.append(args)
                if args == ["remove", "10:20:30:40:50:60"]:
                    state.update({"exists": False, "paired": False, "trusted": False, "connected": False})
                    return (0, "Device has been removed")
                if args == ["info", "10:20:30:40:50:60"]:
                    if not state["exists"]:
                        return (1, "Device 10:20:30:40:50:60 not available")
                    return (
                        0,
                        f"Device 10:20:30:40:50:60 (public)\n"
                        f"\tPaired: {'yes' if state['paired'] else 'no'}\n"
                        f"\tTrusted: {'yes' if state['trusted'] else 'no'}\n"
                        f"\tConnected: {'yes' if state['connected'] else 'no'}\n",
                    )
                if "pair" in args:
                    state["paired"] = True
                    return (0, "Pairing successful")
                if args == ["trust", "10:20:30:40:50:60"]:
                    state["trusted"] = True
                    return (0, "trust succeeded")
                if args == ["connect", "10:20:30:40:50:60"]:
                    state["connected"] = True
                    return (0, "Connection successful")
                return (0, "")

            with (
                patch.object(svc, "_run_bluetoothctl", side_effect=fake_btctl),
                patch.object(svc, "_run_bluetoothctl_scan", side_effect=fake_scan),
                patch("time.sleep"),
            ):
                fresh = svc._ensure_bluez_paired_and_connected("10:20:30:40:50:60", force_repair=True)

            self.assertTrue(fresh)
            self.assertIn(["remove", "10:20:30:40:50:60"], calls)
            self.assertIn(["pairable", "on"], calls)
            self.assertEqual(scan_calls, [("bredr", 6, False, "10:20:30:40:50:60")])
            self.assertIn(["--agent", "NoInputNoOutput", "pair", "10:20:30:40:50:60"], calls)
            self.assertIn(["trust", "10:20:30:40:50:60"], calls)
            self.assertIn(["connect", "10:20:30:40:50:60"], calls)

    def test_scan_line_matching_and_error_detail_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            self.assertTrue(
                svc._match_scan_line("[NEW] Device 10:20:30:40:50:60 REDMI Buds 8 Pro", stop_on_supported=True)
            )
            self.assertTrue(
                svc._match_scan_line("[CHG] Device 10:20:30:40:50:60 Name: REDMI Buds 8 Pro", stop_on_supported=True)
            )
            self.assertFalse(
                svc._match_scan_line("[NEW] Device 11:22:33:44:55:66 Random Speaker", stop_on_supported=True)
            )
            self.assertTrue(
                svc._match_scan_line(
                    "[CHG] Device 10:20:30:40:50:60 RSSI: -60",
                    stop_on_address="10:20:30:40:50:60",
                )
            )
            detail = svc._extract_bluez_error_detail(
                "Attempting to connect to 10:20:30:40:50:60\n"
                "Failed to connect: org.bluez.Error.Failed br-connection-create-socket\n"
                "[CHG] Device 10:20:30:40:50:60 Connected: no\n"
            )
            self.assertIn("br-connection-create-socket", detail)

    def test_ensure_bluez_handles_in_progress_connect(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "preferences.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            info_calls = {"n": 0}

            def fake_btctl(args, timeout=8.0):
                if args == ["info", "10:20:30:40:50:60"]:
                    info_calls["n"] += 1
                    is_conn = info_calls["n"] >= 3
                    return (
                        0,
                        f"Device 10:20:30:40:50:60 (public)\n"
                        f"\tPaired: yes\n\tTrusted: yes\n"
                        f"\tConnected: {'yes' if is_conn else 'no'}\n",
                    )
                if args == ["connect", "10:20:30:40:50:60"]:
                    return (1, "Failed to connect: org.bluez.Error.InProgress br-connection-busy")
                return (0, "")

            with patch.object(svc, "_run_bluetoothctl", side_effect=fake_btctl), patch("time.sleep"):
                fresh = svc._ensure_bluez_paired_and_connected("10:20:30:40:50:60")

            self.assertTrue(fresh)


if __name__ == "__main__":
    unittest.main()
