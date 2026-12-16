"""Unit tests verifying the Windows port (discovery, WinMM audio, DWM theme, HTTP bridge, shortcuts)."""

from __future__ import annotations

from array import array
import ctypes
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.request import Request, urlopen

from controllers.audio.commute_sound import (
    CALLBACK_EVENT,
    CHUNK_BYTES,
    MMSYSERR_NOERROR,
    NUM_WINMM_BUFFERS,
    WHDR_DONE,
    WHDR_PREPARED,
    CommuteAudioPlayer,
    _WAVEFORMATEX,
    _WAVEHDR,
    _scale_pcm_chunk,
    _slice_loop,
    _synthesize_loop_pcm,
)
from controllers.bluetooth import windows_discovery
from controllers.bluetooth.redmi_buds_8_pro import (
    APP_DEFAULT_NAME,
    RedmiBuds8ProService,
    _default_prefs_path,
)
import mibuds_app
from mibuds_server import start_background_server
from tools import install_windows_shortcut


class WindowsDiscoveryTests(unittest.TestCase):
    def test_format_mac_handles_integers_and_strings(self):
        self.assertEqual(windows_discovery.format_mac(0xAABBCCDDEEFF), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(windows_discovery.format_mac("aa-bb-cc-dd-ee-ff"), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(windows_discovery.format_mac("aabbccddeeff"), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(windows_discovery.format_mac(0), "")
        self.assertEqual(windows_discovery.format_mac("invalid"), "")

    def test_bthprops_enumeration_returns_paired_and_connected_deduped(self):
        records = [
            ("REDMI Buds 8 Pro", 0x112233445566, True, True, True),
            ("Logitech Mouse", 0xAABBCCDDEEFF, False, True, True),
            ("REDMI Buds 8 Pro", 0x112233445566, False, True, True),
        ]
        idx = {"pos": 0}
        last_err = {"code": 0}

        def fill_info(info_ptr, rec):
            info = info_ptr._obj
            info.szName = rec[0]
            info.Address = rec[1]
            info.fConnected = int(rec[2])
            info.fAuthenticated = int(rec[3])
            info.fRemembered = int(rec[4])

        def fake_first(params_ptr, info_ptr):
            params = params_ptr._obj
            self.assertEqual(params.dwSize, ctypes.sizeof(windows_discovery._SearchParams))
            self.assertTrue(params.fReturnConnected)
            self.assertTrue(params.fReturnRemembered)
            self.assertTrue(params.fReturnAuthenticated)
            fill_info(info_ptr, records[0])
            idx["pos"] = 1
            return 0x1234

        def fake_next(handle, info_ptr):
            self.assertEqual(handle, 0x1234)
            if idx["pos"] >= len(records):
                last_err["code"] = 259  # ERROR_NO_MORE_ITEMS
                return 0
            fill_info(info_ptr, records[idx["pos"]])
            idx["pos"] += 1
            return 1

        api = MagicMock()
        api.BluetoothFindFirstDevice.side_effect = fake_first
        api.BluetoothFindNextDevice.side_effect = fake_next
        api.BluetoothFindDeviceClose.return_value = 1

        with (
            patch.object(windows_discovery, "_load_bthprops", return_value=api),
            patch.object(windows_discovery, "_get_last_win_error", side_effect=lambda: last_err["code"]),
            patch.object(windows_discovery, "_set_last_win_error", side_effect=lambda c: last_err.__setitem__("code", c)),
        ):
            peers = windows_discovery.get_bluetooth_devices(connected_only=False)

        self.assertEqual(len(peers), 2)
        self.assertEqual(peers[0].name, "REDMI Buds 8 Pro")
        self.assertEqual(peers[0].address, "11:22:33:44:55:66")
        self.assertTrue(peers[0].connected)
        self.assertEqual(peers[1].name, "Logitech Mouse")
        self.assertFalse(peers[1].connected)
        api.BluetoothFindDeviceClose.assert_called_once_with(0x1234)

    def test_parse_pnp_json_merges_duplicate_endpoints(self):
        payload = json.dumps([
            {"Name": "REDMI Buds 8 Pro Avrcp Transport", "Address": "112233445566", "Connected": False},
            {"Name": "REDMI Buds 8 Pro", "Address": "11:22:33:44:55:66", "Connected": True},
            {"Name": "NoAddrAdapter", "Address": "", "Connected": True},
        ])
        peers = windows_discovery.parse_pnp_json(payload)
        self.assertEqual(len(peers), 1)
        self.assertEqual(peers[0].name, "REDMI Buds 8 Pro")
        self.assertEqual(peers[0].address, "11:22:33:44:55:66")
        self.assertTrue(peers[0].connected)

    def test_list_all_devices_uses_pnp_only_when_needed(self):
        connected_peer = windows_discovery.WindowsBluetoothPeer("REDMI Buds 8 Pro", "11:22:33:44:55:66", True)
        with (
            patch.object(windows_discovery, "get_bluetooth_devices", return_value=(connected_peer,)),
            patch.object(windows_discovery, "list_pnp_bluetooth_devices") as mock_pnp,
        ):
            res = windows_discovery.list_all_devices(allow_pnp_fallback=True)
        self.assertEqual(res, [connected_peer])
        mock_pnp.assert_not_called()

        with (
            patch.object(windows_discovery, "get_bluetooth_devices", side_effect=OSError("bthprops unavailable")),
            patch.object(windows_discovery, "list_pnp_bluetooth_devices", return_value=(connected_peer,)) as mock_pnp2,
        ):
            res2 = windows_discovery.list_all_devices(allow_pnp_fallback=True)
        self.assertEqual(res2, [connected_peer])
        mock_pnp2.assert_called_once()

    def test_windows_pairing_struct_sizes_and_mac_to_uint64(self):
        self.assertEqual(windows_discovery.mac_to_uint64("9C:CD:42:49:34:0C"), 0x9CCD4249340C)
        self.assertEqual(ctypes.sizeof(windows_discovery._DeviceInfo), 560)
        self.assertEqual(ctypes.sizeof(windows_discovery._AuthCallbackParams), 576)
        self.assertEqual(ctypes.sizeof(windows_discovery._AuthenticateResponse), 48)
        self.assertEqual(ctypes.sizeof(windows_discovery._GUID), 16)
        with self.assertRaises(ValueError):
            windows_discovery.mac_to_uint64("not-a-mac")

    def test_discover_nearby_devices_early_stops_on_first_match(self):
        unpaired_buds = windows_discovery.WindowsBluetoothPeer(
            "REDMI Buds 8 Pro", "10:20:30:40:50:60", connected=False, authenticated=False, remembered=False
        )
        other = windows_discovery.WindowsBluetoothPeer(
            "Generic TV", "AA:BB:CC:DD:EE:01", connected=False, authenticated=False, remembered=False
        )
        with patch.object(
            windows_discovery,
            "get_bluetooth_devices",
            side_effect=[(other,), (other, unpaired_buds)],
        ) as mock_enum:
            found = windows_discovery.discover_nearby_devices(
                discovery_seconds=8,
                stop_predicate=lambda p: "redmi" in p.name.casefold(),
            )
        self.assertEqual(mock_enum.call_count, 2)
        self.assertFalse(mock_enum.call_args_list[0].kwargs["issue_inquiry"])
        self.assertTrue(mock_enum.call_args_list[1].kwargs["issue_inquiry"])
        self.assertEqual([p.name for p in found], ["Generic TV", "REDMI Buds 8 Pro"])
        self.assertFalse(found[1].paired)


class WindowsServiceTests(unittest.TestCase):
    def test_default_name_and_appdata_preferences_path(self):
        self.assertEqual(APP_DEFAULT_NAME, "MiBuds Windows")
        with (
            patch("controllers.bluetooth.redmi_buds_8_pro.sys.platform", "win32"),
            patch.dict(os.environ, {"APPDATA": "/fake/AppData/Roaming"}, clear=False),
        ):
            prefs = _default_prefs_path()
        self.assertEqual(prefs, Path("/fake/AppData/Roaming") / "MiBuds Windows" / "preferences.json")

    def test_windows_scan_sorts_supported_and_connected_first(self):
        peers = [
            windows_discovery.WindowsBluetoothPeer("Generic Speaker", "AA:AA:AA:AA:AA:01", True),
            windows_discovery.WindowsBluetoothPeer("Xiaomi Buds 5", "AA:AA:AA:AA:AA:02", False),
            windows_discovery.WindowsBluetoothPeer("REDMI Buds 8 Pro", "AA:AA:AA:AA:AA:03", True),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "prefs.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            with (
                patch("controllers.bluetooth.redmi_buds_8_pro.sys.platform", "win32"),
                patch.object(windows_discovery, "list_all_devices", return_value=peers),
            ):
                devices = svc.scan_bluetooth_devices()

        self.assertEqual([d["name"] for d in devices], ["REDMI Buds 8 Pro", "Xiaomi Buds 5", "Generic Speaker"])
        self.assertTrue(devices[0]["supported"] and devices[0]["connected"])
        self.assertTrue(devices[1]["supported"] and not devices[1]["connected"])
        self.assertFalse(devices[2]["supported"])

    def test_windows_active_scan_filters_raw_mac_beacons_and_tracks_paired_flag(self):
        peers = [
            windows_discovery.WindowsBluetoothPeer("Speaker Box", "11:22:33:44:55:66", False, True, True),
            windows_discovery.WindowsBluetoothPeer("AA-BB-CC-DD-EE-FF", "AA:BB:CC:DD:EE:FF", False, False, False),
            windows_discovery.WindowsBluetoothPeer("REDMI Buds 8 Pro", "10:20:30:40:50:60", False, False, False),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "prefs.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            with (
                patch("controllers.bluetooth.redmi_buds_8_pro.sys.platform", "win32"),
                patch.object(windows_discovery, "list_all_devices", return_value=peers) as mock_list,
            ):
                devices = svc.scan_bluetooth_devices(active_discovery=True, discovery_seconds=5, stop_on_supported=True)

        self.assertTrue(mock_list.call_args.kwargs["active_discovery"])
        self.assertIsNotNone(mock_list.call_args.kwargs["stop_predicate"])
        self.assertEqual([d["name"] for d in devices], ["REDMI Buds 8 Pro", "Speaker Box"])
        self.assertTrue(devices[0]["supported"] and not devices[0]["paired"] and not devices[0]["connected"])
        self.assertTrue(devices[1]["paired"] and not devices[1]["supported"])

    def test_windows_ensure_pairs_unpaired_and_force_repair_removes_first(self):
        mac = "10:20:30:40:50:60"
        calls: list[str] = []
        state = {"paired": True, "connected": False}

        def fake_info(_addr):
            if not state["paired"]:
                return None
            return windows_discovery.WindowsBluetoothPeer(
                "REDMI Buds 8 Pro", mac, connected=state["connected"], authenticated=True, remembered=True
            )

        def fake_remove(_addr):
            calls.append("remove")
            state["paired"] = False
            state["connected"] = False
            return True

        def fake_discover(**_kw):
            calls.append("discover")
            return ()

        def fake_pair(_addr, enable_services=True):
            calls.append("pair")
            state["paired"] = True

        def fake_connect_audio(_addr, _name=""):
            calls.append("connect_audio")
            state["connected"] = True
            return True

        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "prefs.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
            )
            with (
                patch.object(windows_discovery, "get_device_info", side_effect=fake_info),
                patch.object(windows_discovery, "remove_bluetooth_device", side_effect=fake_remove),
                patch.object(windows_discovery, "discover_nearby_devices", side_effect=fake_discover),
                patch.object(windows_discovery, "pair_bluetooth_device", side_effect=fake_pair),
                patch.object(windows_discovery, "connect_bluetooth_audio", side_effect=fake_connect_audio),
                patch("controllers.bluetooth.redmi_buds_8_pro.time.sleep"),
            ):
                fresh = svc._ensure_windows_paired_and_connected(mac, "REDMI Buds 8 Pro", force_repair=True)

        self.assertTrue(fresh)
        self.assertEqual(calls, ["remove", "discover", "pair", "connect_audio"])

    def test_windows_winsock_error_formatting(self):
        err_refused = OSError("refused")
        err_refused.winerror = 10061  # type: ignore[attr-defined]
        msg_refused = RedmiBuds8ProService._format_connect_error(err_refused)
        self.assertIn("WSAECONNREFUSED", msg_refused)
        self.assertIn("Dual-device", msg_refused)

        err_timeout = OSError("timed out")
        err_timeout.winerror = 10060  # type: ignore[attr-defined]
        msg_timeout = RedmiBuds8ProService._format_connect_error(err_timeout)
        self.assertIn("Windows Bluetooth settings", msg_timeout)

        err_down = OSError("host down")
        err_down.winerror = 10064  # type: ignore[attr-defined]
        msg_down = RedmiBuds8ProService._format_connect_error(err_down)
        self.assertIn("unreachable", msg_down)
        self.assertIn("Dual-device", msg_down)

        err_no_bt = AttributeError("module 'socket' has no attribute 'AF_BLUETOOTH'")
        self.assertIn("python.org", RedmiBuds8ProService._format_connect_error(err_no_bt))

    def test_set_noise_control_mode_and_level_together_sends_updated_level_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "prefs.json",
                enable_bluetooth_auto=False,
                allow_offline=True,
                enable_audio=False,
            )
            svc.set_noise_control(mode="transparency", transparency_level=1)
            svc.clear_tx_log()
            st = svc.set_noise_control(mode="transparency", transparency_level=0)
            self.assertEqual(st["noise"]["mode"], "transparency")
            self.assertEqual(st["noise"]["transparency_level"], 0)
            tx_labels = [e["label"] for e in st["bluetooth"]["tx_log"]]
            self.assertEqual(tx_labels.count("Noise config (0x000B) -> transparency/0"), 1)
            self.assertFalse(any("transparency/1" in lbl for lbl in tx_labels))

    def test_windows_sdp_worker_command_and_ctypes_structs(self):
        from controllers.bluetooth import sdp

        self.assertEqual(ctypes.sizeof(sdp._SOCKADDR_BTH), 30)
        with patch.object(sdp.sys, "frozen", True, create=True), patch.object(
            sdp.sys, "executable", r"C:\Apps\MiBuds Windows.exe"
        ):
            cmd = sdp._windows_sdp_worker_command("AA:BB:CC:DD:EE:FF", sdp.SERVICE_UUIDS[0])
            self.assertEqual(cmd, [r"C:\Apps\MiBuds Windows.exe", "--sdp-resolve", "AA:BB:CC:DD:EE:FF", sdp.SERVICE_UUIDS[0]])

        with tempfile.TemporaryDirectory() as tmp:
            py_dir = Path(tmp)
            py_exe = py_dir / "python.exe"
            pyw_exe = py_dir / "pythonw.exe"
            py_exe.write_bytes(b"")
            pyw_exe.write_bytes(b"")
            with patch.object(sdp.sys, "frozen", False, create=True), patch.object(
                sdp.sys, "executable", str(pyw_exe)
            ):
                cmd = sdp._windows_sdp_worker_command("AA:BB:CC:DD:EE:FF", sdp.SERVICE_UUIDS[0])
                self.assertEqual(cmd[0], str(py_exe))
                self.assertTrue(cmd[1].endswith("sdp.py"))

    def test_mibuds_api_png_validation_works_without_pillow(self):
        from utils import mibuds_api

        valid_png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 64, 64) + b"\x00" * 16
        with patch.object(mibuds_api, "Image", None):
            mibuds_api.CatalogClient._validate_image(valid_png)
            with self.assertRaises(ValueError):
                mibuds_api.CatalogClient._validate_image(b"not-a-png")


class WindowsAudioTests(unittest.TestCase):
    def test_winmm_ctypes_struct_sizes(self):
        self.assertEqual(ctypes.sizeof(_WAVEFORMATEX), 18)
        expected_hdr = 48 if ctypes.sizeof(ctypes.c_void_p) == 8 else 32
        self.assertEqual(ctypes.sizeof(_WAVEHDR), expected_hdr)

    def test_pcm_scaling_and_loop_slicing(self):
        samples = array("h", [1000, -2000, 4000, -8000])
        raw = samples.tobytes()
        half = array("h")
        half.frombytes(_scale_pcm_chunk(raw, 0.5))
        self.assertEqual(list(half), [500, -1000, 2000, -4000])
        self.assertEqual(_scale_pcm_chunk(raw, 0.0), bytes(len(raw)))

        chunk, next_off = _slice_loop(b"ABCDEF", 4, 4)
        self.assertEqual(chunk, b"EFAB")
        self.assertEqual(next_off, 2)

    def test_synthesize_loop_produces_valid_pcm_for_all_modes(self):
        expected_bytes = int(44100 * 4.5) * 2 * 2
        for mode in ("airplane", "public_transit", "train"):
            pcm = _synthesize_loop_pcm(mode)
            self.assertEqual(len(pcm), expected_bytes)
            self.assertNotEqual(pcm, bytes(len(pcm)))

    def test_winmm_stream_lifecycle_and_clean_teardown(self):
        prepared_hdrs: list[_WAVEHDR] = []
        writes = {"count": 0}
        stop_ev = threading.Event()

        winmm = MagicMock()
        kernel32 = MagicMock()
        kernel32.CreateEventW.return_value = 999

        def fake_open(phwo, dev_id, pwfx, cb, inst, flags):
            self.assertEqual(cb, 999)
            self.assertEqual(flags, CALLBACK_EVENT)
            phwo._obj.value = 777
            return MMSYSERR_NOERROR

        def fake_prepare(hwo, phdr, size):
            self.assertEqual(size, ctypes.sizeof(_WAVEHDR))
            phdr._obj.dwFlags |= WHDR_PREPARED
            prepared_hdrs.append(phdr._obj)
            return MMSYSERR_NOERROR

        def fake_write(hwo, phdr, size):
            writes["count"] += 1
            return MMSYSERR_NOERROR

        def fake_unprepare(hwo, phdr, size):
            phdr._obj.dwFlags &= ~WHDR_PREPARED
            return MMSYSERR_NOERROR

        wait_calls = {"n": 0}

        def fake_wait(handle, ms):
            wait_calls["n"] += 1
            if wait_calls["n"] == 1:
                # Mark first slot done to verify refill path
                prepared_hdrs[0].dwFlags |= WHDR_DONE
            else:
                stop_ev.set()
            return 0

        winmm.waveOutOpen.side_effect = fake_open
        winmm.waveOutPrepareHeader.side_effect = fake_prepare
        winmm.waveOutWrite.side_effect = fake_write
        winmm.waveOutUnprepareHeader.side_effect = fake_unprepare
        winmm.waveOutReset.return_value = MMSYSERR_NOERROR
        winmm.waveOutClose.return_value = MMSYSERR_NOERROR
        kernel32.WaitForSingleObject.side_effect = fake_wait
        kernel32.CloseHandle.return_value = 1

        player = CommuteAudioPlayer(volume=0.5)
        fake_pcm = b"\x01\x00\x02\x00" * (CHUNK_BYTES // 4)
        with patch("controllers.audio.commute_sound._load_winmm", return_value=(winmm, kernel32)):
            player._run_winmm(fake_pcm, stop_ev)

        self.assertEqual(writes["count"], NUM_WINMM_BUFFERS + 1)
        winmm.waveOutReset.assert_called_once()
        winmm.waveOutClose.assert_called_once()
        kernel32.CloseHandle.assert_called_once_with(999)
        # All prepared headers must be unprepared before close
        self.assertTrue(all((h.dwFlags & WHDR_PREPARED) == 0 for h in prepared_hdrs))


class WindowsShellAndServerTests(unittest.TestCase):
    def test_dwm_colorref_and_theme_resolution(self):
        # Win32 COLORREF is 0x00BBGGRR
        self.assertEqual(mibuds_app.hex_to_colorref("#2581FF"), 0x00FF8125)
        self.assertEqual(mibuds_app.hex_to_colorref("#000000"), 0x00000000)

        dark = mibuds_app.resolve_win32_titlebar_colors({"mode": "dark"})
        self.assertTrue(dark["is_dark"])
        self.assertEqual(dark["bg_hex"], "#000000")

        light = mibuds_app.resolve_win32_titlebar_colors({"mode": "light"})
        self.assertFalse(light["is_dark"])
        self.assertEqual(light["bg_hex"], "#F5F6F8")

        custom = mibuds_app.resolve_win32_titlebar_colors({
            "mode": "custom",
            "custom_base": "dark",
            "bg": "#112233",
        })
        self.assertTrue(custom["is_dark"])
        self.assertEqual(custom["caption_colorref"], 0x00332211)

    def test_http_server_serves_windows_ui_ico_and_explicit_mimes(self):
        theme_events = []
        with tempfile.TemporaryDirectory() as tmp:
            svc = RedmiBuds8ProService(
                state_path=Path(tmp) / "prefs.json",
                enable_bluetooth_auto=False,
                enable_audio=False,
                theme_callback=theme_events.append,
            )
            httpd, _thread, port = start_background_server(host="127.0.0.1", port=0, service=svc)
            try:
                base = f"http://127.0.0.1:{port}"
                with urlopen(f"{base}/index.html", timeout=3) as resp:
                    html = resp.read().decode("utf-8")
                    self.assertIn("MiBuds Windows", html)
                    self.assertIn("0.2.0-beta.1", html)
                    self.assertIn("Scan Nearby", html)
                    self.assertIn("bt-status-banner", html)
                    self.assertNotIn("MiBuds Linux", html)
                    self.assertNotIn("BlueZ", html)

                with urlopen(f"{base}/app.js", timeout=3) as resp:
                    self.assertIn("javascript", resp.headers.get("Content-Type", ""))
                    js = resp.read().decode("utf-8")
                    self.assertIn("MiBuds Windows", js)
                    self.assertIn("Re-pair", js)
                    self.assertIn("force_repair", js)
                    self.assertNotIn("BlueZ", js)

                with urlopen(f"{base}/favicon.ico", timeout=3) as resp:
                    ico_bytes = resp.read()
                    # Standard Windows ICO header: reserved=0, type=1
                    self.assertEqual(struct.unpack("<HH", ico_bytes[:4]), (0, 1))

                with urlopen(f"{base}/api/state", timeout=3) as resp:
                    state = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(state["device"]["name"], "MiBuds Windows")
                    self.assertFalse(state["device"]["connected"])

                req = Request(
                    f"{base}/api/theme",
                    data=json.dumps({"mode": "light"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req, timeout=3) as resp:
                    updated = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(updated["theme"]["mode"], "light")
                self.assertEqual(theme_events[-1]["mode"], "light")
            finally:
                svc.shutdown()
                httpd.shutdown()
                httpd.server_close()

    def test_shortcut_installer_target_resolution_and_escaping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "dist" / "MiBuds Windows" / "MiBuds Windows.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")
            target, args, cwd = install_windows_shortcut.resolve_launch_target(root)
            self.assertEqual(target, exe)
            self.assertEqual(args, "")
            self.assertEqual(cwd, exe.parent)

            script = install_windows_shortcut.build_shortcut_script(
                root / "O'Brien's Shortcut.lnk",
                exe,
                "",
                exe.parent,
                root / "assets" / "icon.ico",
            )
            self.assertIn("O''Brien''s Shortcut.lnk", script)


if __name__ == "__main__":
    unittest.main()
