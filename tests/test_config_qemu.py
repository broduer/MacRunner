"""Tests for settings validation and the QEMU command builder."""

import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from macrunner.config import (
    ACCELERATORS,
    DEFAULT_CPU_MODEL,
    DEFAULT_CONFIG,
    GB_BYTES,
    ConfigError,
    ConfigStore,
    backup_limits,
    normalize_config,
    parse_extra_args,
    redact_config,
)
from macrunner.qemu import (
    DEFAULT_SHUTDOWN_TIMEOUT,
    MAX_SHUTDOWN_TIMEOUT,
    QemuError,
    QemuManager,
    _mask_osk,
    find_qemu,
    normalize_shutdown_timeout,
)

TEST_OSK = "TEST-OSK-" + "A" * 55
assert len(TEST_OSK) == 64


def fresh_config(tmp: Path) -> ConfigStore:
    return ConfigStore(tmp)


class FakeQmpServer:
    """Small QMP server for testing the real command handshake and order."""

    def __init__(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(4)
        self._sock.settimeout(0.1)
        self.port = self._sock.getsockname()[1]
        self.commands: list[str] = []
        self.connections = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _address = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            with conn:
                stream = conn.makefile("rwb", buffering=0)
                stream.write(json.dumps({"QMP": {"version": {}, "capabilities": []}}).encode() + b"\n")
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    request = json.loads(line.decode())
                    command = str(request.get("execute"))
                    self.commands.append(command)
                    stream.write(json.dumps({"return": {}, "id": request.get("id")}).encode() + b"\n")
                    if command == "quit":
                        self._stop.set()
                        break

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(2)


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = normalize_config({})
        qemu = cfg["runtime"]["qemu"]
        self.assertEqual(cfg["runtime"]["mode"], "qemu")
        self.assertEqual(qemu["qemu_dir"], "")
        self.assertEqual(qemu["disk_image"], "")
        self.assertEqual(qemu["opencore_image"], "")
        self.assertEqual(qemu["ovmf_code"], "")
        self.assertEqual(qemu["ovmf_vars"], "")
        self.assertEqual(qemu["installer_image"], "")
        self.assertEqual(qemu["vm_macos_version"], "")
        self.assertEqual(qemu["osk"], "")
        self.assertEqual(qemu["accelerator"], "whpx")
        self.assertEqual(qemu["disk_format"], "qcow2")
        self.assertEqual(qemu["backup_keep"], 5)
        self.assertEqual(qemu["backup_max_gb"], 0)
        self.assertEqual(cfg["network"], {"proxy_url": "", "proxy_username": "", "proxy_password": "", "no_proxy": ""})
        self.assertFalse(cfg["runtime"]["auto_start_vm"])
        self.assertFalse(cfg["runtime"]["auto_connect_display"])
        self.assertFalse(cfg["runtime"]["stop_vm_on_exit"])
        self.assertFalse(cfg["runtime"]["start_at_sign_in"])
        self.assertEqual(qemu["cpu_model"], DEFAULT_CPU_MODEL)
        self.assertEqual(DEFAULT_CONFIG["runtime"]["qemu"]["cpu_model"], DEFAULT_CPU_MODEL)
        self.assertNotIn("Penryn", DEFAULT_CPU_MODEL)
        self.assertNotIn("kvm=on", DEFAULT_CPU_MODEL)
        for part in ("Skylake-Client", "-hle", "-rtm", "vendor=GenuineIntel", "vmware-cpuid-freq=on", "+invtsc", "check"):
            self.assertIn(part, DEFAULT_CPU_MODEL)
        self.assertEqual(ACCELERATORS, ("whpx", "kvm", "hvf", "tcg"))
        self.assertEqual(normalize_config({"runtime": {"qemu": {"vm_macos_version": "tahoe"}}})["runtime"]["qemu"]["vm_macos_version"], "tahoe")
        self.assertEqual(normalize_config({"runtime": {"qemu": {"installer_image": "/data/BaseSystem.img"}}})["runtime"]["qemu"]["installer_image"], "/data/BaseSystem.img")

    def test_backup_retention_and_storage_settings(self):
        cfg = normalize_config({"runtime": {"qemu": {"backup_keep": 0, "backup_max_gb": "12.5"}}})
        qemu = cfg["runtime"]["qemu"]
        self.assertEqual(qemu["backup_keep"], 0)
        self.assertEqual(qemu["backup_max_gb"], 12.5)
        self.assertEqual(backup_limits(cfg), (0, int(12.5 * GB_BYTES)))
        tiny = normalize_config({"runtime": {"qemu": {"backup_max_gb": 1e-12}}})
        self.assertEqual(backup_limits(tiny), (5, 1))
        updated = normalize_config({"runtime": {"qemu": {"memory_mb": 8192}}}, cfg)
        self.assertEqual(updated["runtime"]["qemu"]["backup_keep"], 0)
        self.assertEqual(updated["runtime"]["qemu"]["backup_max_gb"], 12.5)
        self.assertEqual(normalize_config({"runtime": {"qemu": {"backup_keep": 100, "backup_max_gb": 4096}}})["runtime"]["qemu"]["backup_keep"], 100)

        bad_payloads = {
            "keep negative": {"backup_keep": -1},
            "keep high": {"backup_keep": 101},
            "keep text": {"backup_keep": "many"},
            "keep bool": {"backup_keep": True},
            "limit negative": {"backup_max_gb": -1},
            "limit high": {"backup_max_gb": 4097},
            "limit text": {"backup_max_gb": "big"},
            "limit bool": {"backup_max_gb": True},
            "limit infinite": {"backup_max_gb": float("inf")},
        }
        for label, values in bad_payloads.items():
            with self.subTest(label=label):
                with self.assertRaises(ConfigError):
                    normalize_config({"runtime": {"qemu": values}})

    def test_partial_input_merges_previous_values(self):
        previous = normalize_config({"runtime": {"qemu": {"osk": TEST_OSK, "memory_mb": 12288, "vm_macos_version": "sonoma"}}})
        updated = normalize_config({"runtime": {"qemu": {"cpu_cores": 6}}}, previous)
        self.assertEqual(updated["runtime"]["qemu"]["osk"], TEST_OSK)
        self.assertEqual(updated["runtime"]["qemu"]["memory_mb"], 12288)
        self.assertEqual(updated["runtime"]["qemu"]["vm_macos_version"], "sonoma")
        self.assertEqual(updated["runtime"]["qemu"]["cpu_cores"], 6)

    def test_osk_handling(self):
        cfg = normalize_config({"runtime": {"qemu": {"osk": "  " + TEST_OSK[:20] + "\n " + TEST_OSK[20:] + "  "}}})
        self.assertEqual(cfg["runtime"]["qemu"]["osk"], TEST_OSK)
        emptied = normalize_config({"runtime": {"qemu": {"osk": ""}}}, cfg)
        self.assertEqual(emptied["runtime"]["qemu"]["osk"], TEST_OSK)
        none_value = normalize_config({"runtime": {"qemu": {"osk": None}}}, cfg)
        self.assertEqual(none_value["runtime"]["qemu"]["osk"], TEST_OSK)
        cleared = normalize_config({"runtime": {"qemu": {}}}, cfg, clear_osk=True)
        self.assertEqual(cleared["runtime"]["qemu"]["osk"], "")
        with self.assertRaises(ConfigError):
            normalize_config({"runtime": {"qemu": {"osk": 12345}}}, cfg)
        with self.assertRaises(ConfigError):
            normalize_config({"runtime": {"qemu": {"osk": "A" * 257}}})

    def test_daily_use_settings(self):
        cfg = normalize_config(
            {
                "runtime": {
                    "auto_start_vm": True,
                    "auto_connect_display": True,
                    "stop_vm_on_exit": True,
                    "start_at_sign_in": True,
                }
            }
        )
        self.assertTrue(cfg["runtime"]["auto_start_vm"])
        self.assertTrue(cfg["runtime"]["auto_connect_display"])
        self.assertTrue(cfg["runtime"]["stop_vm_on_exit"])
        self.assertTrue(cfg["runtime"]["start_at_sign_in"])
        partial = normalize_config({"runtime": {"auto_connect_display": False}}, cfg)
        self.assertTrue(partial["runtime"]["auto_start_vm"])
        self.assertFalse(partial["runtime"]["auto_connect_display"])
        self.assertTrue(partial["runtime"]["stop_vm_on_exit"])
        self.assertTrue(partial["runtime"]["start_at_sign_in"])
        for field in ("auto_start_vm", "auto_connect_display", "stop_vm_on_exit", "start_at_sign_in"):
            for value in ("true", 1, 0, None, [], {}):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ConfigError):
                        normalize_config({"runtime": {field: value}})
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp))
            store.update({"runtime": {"auto_start_vm": True, "stop_vm_on_exit": True}})
            stored = store.load()["runtime"]
            self.assertTrue(stored["auto_start_vm"])
            self.assertFalse(stored["auto_connect_display"])
            self.assertTrue(stored["stop_vm_on_exit"])
            redacted = store.redacted()["runtime"]
            self.assertTrue(redacted["auto_start_vm"])
            self.assertTrue(redacted["stop_vm_on_exit"])
            self.assertNotIn("auto_start_vm_configured", redacted)

    def test_proxy_settings_and_redaction(self):
        cfg = normalize_config(
            {
                "runtime": {},
                "network": {
                    "proxy_url": " http://Proxy.Example:8080/ ",
                    "proxy_username": " alice ",
                    "proxy_password": " secret value ",
                    "no_proxy": "Localhost, .Corp.Example",
                },
            }
        )
        self.assertEqual(cfg["network"]["proxy_url"], "http://proxy.example:8080")
        self.assertEqual(cfg["network"]["proxy_username"], "alice")
        self.assertEqual(cfg["network"]["proxy_password"], " secret value ")
        self.assertEqual(cfg["network"]["no_proxy"], "localhost, .corp.example")
        redacted = redact_config(cfg)
        self.assertEqual(redacted["network"]["proxy_password"], "")
        self.assertTrue(redacted["network"]["proxy_password_configured"])
        self.assertNotIn("secret value", json.dumps(redacted))
        self.assertEqual(cfg["network"]["proxy_password"], " secret value ")
        self.assertNotIn("proxy_password_configured", cfg["network"])

        kept = normalize_config(
            {"runtime": {}, "network": {"proxy_url": "http://proxy.example:8080", "proxy_username": "alice", "proxy_password": "", "no_proxy": "localhost"}},
            cfg,
        )
        self.assertEqual(kept["network"]["proxy_password"], " secret value ")
        self.assertEqual(kept["network"]["no_proxy"], "localhost")
        changed = normalize_config(
            {"runtime": {}, "network": {"proxy_url": "http://proxy.example:8080", "proxy_username": "bob", "proxy_password": ""}},
            cfg,
        )
        self.assertEqual(changed["network"]["proxy_username"], "bob")
        self.assertEqual(changed["network"]["proxy_password"], " secret value ")
        cleared = normalize_config(
            {"runtime": {}, "network": {"proxy_url": "http://proxy.example:8080", "proxy_username": "alice", "proxy_password": ""}},
            cfg,
            clear_proxy_password=True,
        )
        self.assertEqual(cleared["network"]["proxy_username"], "")
        self.assertEqual(cleared["network"]["proxy_password"], "")
        self.assertFalse(redact_config(cleared)["network"]["proxy_password_configured"])
        no_proxy_cfg = normalize_config({"runtime": {}, "network": {"proxy_url": ""}}, cfg)
        self.assertEqual(no_proxy_cfg["network"]["proxy_url"], "")
        self.assertEqual(no_proxy_cfg["network"]["proxy_username"], "")
        self.assertEqual(no_proxy_cfg["network"]["proxy_password"], "")
        self.assertEqual(no_proxy_cfg["network"]["no_proxy"], "localhost, .corp.example")

        bad_networks = {
            "https scheme": {"proxy_url": "https://proxy.example:8080"},
            "credentials in url": {"proxy_url": "http://alice:secret@proxy.example:8080"},
            "path": {"proxy_url": "http://proxy.example:8080/path"},
            "username only": {"proxy_url": "http://proxy.example:8080", "proxy_username": "alice"},
            "password only": {"proxy_url": "http://proxy.example:8080", "proxy_password": "secret"},
            "bad bypass": {"proxy_url": "http://proxy.example:8080", "no_proxy": "bad/host"},
            "username type": {"proxy_username": 5},
            "password type": {"proxy_password": 5},
            "no_proxy type": {"no_proxy": 5},
            "url type": {"proxy_url": 5},
        }
        for label, network in bad_networks.items():
            with self.subTest(label=label):
                with self.assertRaises(ConfigError):
                    normalize_config({"runtime": {}, "network": network})

        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp))
            store.update(
                {
                    "runtime": {},
                    "network": {
                        "proxy_url": "http://proxy.example:8080",
                        "proxy_username": "alice",
                        "proxy_password": "saved-secret",
                        "no_proxy": "localhost",
                    },
                }
            )
            self.assertNotIn("saved-secret", json.dumps(store.redacted()))
            self.assertEqual(store.load()["network"]["proxy_password"], "saved-secret")
            store.update({"runtime": {}, "network": {"proxy_url": "http://proxy.example:8080", "proxy_username": "alice", "proxy_password": ""}})
            self.assertEqual(store.load()["network"]["proxy_password"], "saved-secret")
            store.update({"runtime": {}, "network": {"proxy_url": "http://proxy.example:8080"}, "clear_proxy_password": True})
            self.assertEqual(store.load()["network"]["proxy_username"], "")
            self.assertEqual(store.load()["network"]["proxy_password"], "")
            self.assertFalse(store.redacted()["network"]["proxy_password_configured"])

    def test_redaction(self):
        cfg = normalize_config({"runtime": {"qemu": {"osk": TEST_OSK}}})
        redacted = redact_config(cfg)
        self.assertEqual(redacted["runtime"]["qemu"]["osk"], "")
        self.assertTrue(redacted["runtime"]["qemu"]["osk_configured"])
        self.assertEqual(cfg["runtime"]["qemu"]["osk"], TEST_OSK)
        self.assertNotIn("osk_configured", cfg["runtime"]["qemu"])
        self.assertNotIn(TEST_OSK, json.dumps(redacted))

    def test_invalid_values_rejected(self):
        bad_payloads = {
            "mode": {"runtime": {"mode": "cloud"}},
            "accelerator": {"runtime": {"qemu": {"accelerator": "hax"}}},
            "disk format": {"runtime": {"qemu": {"disk_format": "vmdk"}}},
            "macos version": {"runtime": {"qemu": {"vm_macos_version": "ventura"}}},
            "installer type": {"runtime": {"qemu": {"installer_image": 5}}},
            "cpu type": {"runtime": {"qemu": {"cpu_model": ["x"]}}},
            "ovmf code only": {"runtime": {"qemu": {"ovmf_code": "/a/code.fd", "ovmf_vars": ""}}},
            "ovmf vars only": {"runtime": {"qemu": {"ovmf_code": "", "ovmf_vars": "/a/vars.fd"}}},
            "extra args quote": {"runtime": {"qemu": {"extra_args": '-device "unclosed'}}},
            "port clash ssh": {"runtime": {"qemu": {"vnc_port": 5905, "ssh_port": 5905}}},
            "port clash qmp": {"runtime": {"qemu": {"vnc_port": 5905, "qmp_port": 5905}}},
            "vnc range": {"runtime": {"qemu": {"vnc_port": 6000}}},
            "memory low": {"runtime": {"qemu": {"memory_mb": 1024}}},
            "memory bool": {"runtime": {"qemu": {"memory_mb": True}}},
            "cores low": {"runtime": {"qemu": {"cpu_cores": 0}}},
            "host": {"runtime": {"ssh": {"host": "bad host!"}}},
            "ssh user": {"runtime": {"ssh": {"user": "bad;user"}}},
            "not object": [],
        }
        for label, payload in bad_payloads.items():
            with self.subTest(label=label):
                with self.assertRaises(ConfigError):
                    normalize_config(payload)

    def test_parse_extra_args(self):
        self.assertEqual(parse_extra_args(""), [])
        self.assertEqual(parse_extra_args("  "), [])
        args = parse_extra_args("-device virtio-balloon -usb")
        self.assertEqual(args, ["-device", "virtio-balloon", "-usb"])


class ConfigStoreTests(unittest.TestCase):
    def test_store_round_trip_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ConfigStore(root)
            self.assertEqual(store.load()["runtime"]["qemu"]["osk"], "")
            payload = {
                "runtime": {
                    "mode": "remote",
                    "ssh": {"host": "mac.example", "user": "dev"},
                    "qemu": {"osk": TEST_OSK, "vm_macos_version": "sequoia", "installer_image": "vm/BaseSystem.img"},
                }
            }
            saved = store.update(payload)
            self.assertEqual(saved["runtime"]["mode"], "remote")
            self.assertEqual(saved["runtime"]["qemu"]["osk"], TEST_OSK)
            on_disk = json.loads((root / "config.json").read_text())
            self.assertEqual(on_disk["runtime"]["qemu"]["osk"], TEST_OSK)
            self.assertEqual(on_disk["runtime"]["qemu"]["vm_macos_version"], "sequoia")

            redacted = store.redacted()
            self.assertEqual(redacted["runtime"]["qemu"]["osk"], "")
            self.assertTrue(redacted["runtime"]["qemu"]["osk_configured"])
            self.assertNotIn(TEST_OSK, json.dumps(redacted))

            # Saving an empty OSK keeps the stored one; clear_osk removes it.
            keep = store.update({"runtime": {"qemu": {"osk": "", "cpu_cores": 8}}})
            self.assertEqual(keep["runtime"]["qemu"]["osk"], TEST_OSK)
            self.assertEqual(keep["runtime"]["qemu"]["cpu_cores"], 8)
            cleared = store.update({"runtime": {"qemu": {"osk": ""}}, "clear_osk": True})
            self.assertEqual(cleared["runtime"]["qemu"]["osk"], "")
            self.assertFalse(store.redacted()["runtime"]["qemu"]["osk_configured"])

            # A new store instance reads the saved settings.
            reloaded = ConfigStore(root).load()
            self.assertEqual(reloaded["runtime"]["mode"], "remote")
            self.assertEqual(reloaded["runtime"]["ssh"]["host"], "mac.example")

    def test_store_validation_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ConfigStore(root)
            with self.assertRaises(ConfigError):
                store.update({"mode": "qemu"})
            with self.assertRaises(ConfigError):
                store.update({"runtime": {"qemu": {"vm_macos_version": "ventura"}}})
            self.assertFalse((root / "config.json").exists())
            (root / "config.json").write_text("{not valid json")
            self.assertEqual(ConfigStore(root).load()["runtime"]["mode"], "qemu")

    def test_update_rolls_back_when_after_save_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ConfigStore(root)
            store.update({"runtime": {"auto_start_vm": True}})
            seen: list[tuple[bool, bool]] = []

            def fail(new_config, previous):
                seen.append((new_config["runtime"]["start_at_sign_in"], previous["runtime"]["start_at_sign_in"]))
                raise ConfigError("registry locked")

            with self.assertRaises(ConfigError):
                store.update({"runtime": {"start_at_sign_in": True}}, after_save=fail)
            self.assertEqual(seen, [(True, False)])
            loaded = store.load()
            self.assertTrue(loaded["runtime"]["auto_start_vm"])
            self.assertFalse(loaded["runtime"]["start_at_sign_in"])
            on_disk = json.loads((root / "config.json").read_text())
            self.assertTrue(on_disk["runtime"]["auto_start_vm"])
            self.assertFalse(on_disk["runtime"]["start_at_sign_in"])
            self.assertFalse(ConfigStore(root).load()["runtime"]["start_at_sign_in"])

    def test_update_does_not_call_after_save_when_the_write_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ConfigStore(root)
            after_save = mock.Mock()
            with mock.patch("macrunner.config.atomic_write_json", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    store.update({"runtime": {"start_at_sign_in": True}}, after_save=after_save)
            after_save.assert_not_called()
            self.assertFalse(store.load()["runtime"]["start_at_sign_in"])
            self.assertFalse((root / "config.json").exists())


class QemuCommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = ConfigStore(self.root)
        qemu_dir = self.root / "tools" / "qemu"
        qemu_dir.mkdir(parents=True)
        (qemu_dir / "qemu-system-x86_64.exe").write_bytes(b"MZ")
        (qemu_dir / "qemu-img.exe").write_bytes(b"MZ")
        self.qemu_exe = str(qemu_dir / "qemu-system-x86_64.exe")
        self.disk = self.root / "vm" / "macOS.qcow2"
        self.opencore = self.root / "vm" / "OpenCore.img"
        self.installer = self.root / "vm" / "BaseSystem.img"
        self.ovmf_code = qemu_dir / "share" / "edk2-x86_64-code.fd"
        self.ovmf_vars = self.root / "vm" / "OVMF_VARS.fd"
        for path in (self.disk, self.opencore, self.installer):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.disk.write_bytes(b"QFI\xfb" + b"\x00" * 60)
        self.opencore.write_bytes(b"\x00" * 512)
        self.installer.write_bytes(b"\x00" * 1024)
        self.ovmf_code.parent.mkdir(parents=True, exist_ok=True)
        self.ovmf_code.write_bytes(b"\x00" * 64)
        self.ovmf_vars.write_bytes(b"\x00" * 64)
        self.cfg = self.store.update(
            {
                "runtime": {
                    "mode": "qemu",
                    "qemu": {
                        "qemu_dir": str(qemu_dir),
                        "disk_image": str(self.disk),
                        "opencore_image": str(self.opencore),
                        "installer_image": str(self.installer),
                        "ovmf_code": str(self.ovmf_code),
                        "ovmf_vars": str(self.ovmf_vars),
                        "osk": TEST_OSK,
                        "memory_mb": 10240,
                        "cpu_cores": 6,
                        "vnc_port": 5907,
                        "ssh_port": 2223,
                        "qmp_port": 4455,
                        "extra_args": "-device virtio-balloon",
                    },
                }
            }
        )
        self.qemu = QemuManager(self.root, self.store)

    def tearDown(self):
        self._tmp.cleanup()

    def test_find_qemu(self):
        self.assertEqual(find_qemu(str(self.root / "tools" / "qemu")), self.qemu_exe)
        self.assertEqual(find_qemu(self.qemu_exe), self.qemu_exe)
        nested = self.root / "nested"
        (nested / "bin").mkdir(parents=True)
        (nested / "bin" / "qemu-system-x86_64.exe").write_bytes(b"MZ")
        self.assertEqual(find_qemu(str(nested)), str(nested / "bin" / "qemu-system-x86_64.exe"))
        self.assertIsNone(find_qemu(str(self.root / "missing-folder")))

    def test_build_command_for_automatic_vm(self):
        args, masked = self.qemu.build_command(self.cfg)
        self.assertEqual(args[0], self.qemu_exe)
        joined = " ".join(args)
        pairs = list(zip(args, args[1:]))

        def has_option(option: str, value: str) -> bool:
            return (option, value) in pairs

        self.assertTrue(has_option("-name", "MacRunner macOS VM"))
        self.assertTrue(has_option("-machine", "q35,accel=whpx"))
        self.assertTrue(has_option("-cpu", DEFAULT_CPU_MODEL))
        self.assertTrue(has_option("-smp", "6,sockets=1,cores=6,threads=1"))
        self.assertTrue(has_option("-m", "10240"))
        self.assertTrue(has_option("-drive", f"if=pflash,format=raw,readonly=on,file={self.ovmf_code}"))
        self.assertTrue(has_option("-drive", f"if=pflash,format=raw,file={self.ovmf_vars}"))
        self.assertIn(f"isa-applesmc,osk={TEST_OSK}", args)
        self.assertTrue(has_option("-smbios", "type=2"))
        self.assertIn("ich9-intel-hda", args)
        self.assertIn("hda-duplex", args)
        self.assertIn("ich9-ahci,id=sata", args)
        self.assertTrue(has_option("-drive", f"id=OpenCore,if=none,snapshot=on,format=raw,file={self.opencore}"))
        self.assertTrue(has_option("-device", "ide-hd,bus=sata.2,drive=OpenCore"))
        self.assertTrue(has_option("-drive", f"id=InstallMedia,if=none,format=raw,file={self.installer}"))
        self.assertTrue(has_option("-device", "ide-hd,bus=sata.3,drive=InstallMedia"))
        self.assertTrue(has_option("-drive", f"id=MacHDD,if=none,format=qcow2,file={self.disk}"))
        self.assertTrue(has_option("-device", "ide-hd,bus=sata.4,drive=MacHDD"))
        self.assertTrue(has_option("-netdev", "user,id=net0,hostfwd=tcp:127.0.0.1:2223-:22"))
        self.assertTrue(has_option("-device", "virtio-net-pci,netdev=net0,id=net0,mac=52:54:00:c9:18:27"))
        self.assertIn("qemu-xhci,id=xhci", args)
        self.assertIn("usb-kbd,bus=xhci.0", args)
        self.assertIn("usb-tablet,bus=xhci.0", args)
        self.assertIn("vmware-svga", args)
        self.assertTrue(has_option("-display", "none"))
        self.assertTrue(has_option("-vnc", "127.0.0.1:7"))
        self.assertTrue(has_option("-qmp", "tcp:127.0.0.1:4455,server=on,wait=off"))
        self.assertEqual(args[-2:], ["-device", "virtio-balloon"])
        # KVM-only, HVF-only, or Windows-hostile options must not be present.
        self.assertNotIn("kvm=on", joined)
        self.assertNotIn("-accel", args)
        self.assertNotIn("-enable-kvm", args)
        self.assertNotIn("-M", args)
        # The OpenCore image is read-only through snapshot=on and comes before
        # the installer and the main disk.
        self.assertLess(args.index("ide-hd,bus=sata.2,drive=OpenCore"), args.index("ide-hd,bus=sata.3,drive=InstallMedia"))
        self.assertLess(args.index("ide-hd,bus=sata.3,drive=InstallMedia"), args.index("ide-hd,bus=sata.4,drive=MacHDD"))
        # The real args contain the OSK; the masked args and the preview do not.
        self.assertNotIn(TEST_OSK, " ".join(masked))
        self.assertIn("isa-applesmc,osk=***", masked)
        preview = self.qemu.command_preview(self.cfg)
        self.assertNotIn(TEST_OSK, preview)
        self.assertIn("osk=***", preview)
        self.assertIn("vmware-svga", preview)
        self.assertIn("ich9-ahci,id=sata", preview)
        self.assertIn("-device", preview)

    def test_build_command_without_installer_or_ovmf(self):
        cfg = self.store.load()
        cfg["runtime"]["qemu"]["installer_image"] = ""
        cfg["runtime"]["qemu"]["ovmf_code"] = ""
        cfg["runtime"]["qemu"]["ovmf_vars"] = ""
        cfg["runtime"]["qemu"]["accelerator"] = "tcg"
        args, masked = self.qemu.build_command(cfg)
        self.assertNotIn("InstallMedia", args)
        self.assertFalse(any("pflash" in arg for arg in args))
        self.assertIn("q35,accel=tcg", args)
        self.assertIn(f"isa-applesmc,osk={TEST_OSK}", args)
        self.assertNotIn(TEST_OSK, " ".join(masked))

    def test_mask_osk(self):
        masked = _mask_osk(["-device", "isa-applesmc,osk=SECRET,foo=bar", "osk=OTHER"])
        self.assertEqual(masked, ["-device", "isa-applesmc,osk=***,foo=bar", "osk=***"])

    def test_info_reports_every_artifact(self):
        info = self.qemu.info(self.cfg)
        self.assertTrue(info["qemu_installed"])
        self.assertEqual(info["qemu_path"], self.qemu_exe)
        self.assertTrue(info["disk_configured"] and info["disk_exists"])
        self.assertTrue(info["opencore_configured"] and info["opencore_exists"])
        self.assertTrue(info["ovmf_configured"] and info["ovmf_exists"])
        self.assertTrue(info["installer_configured"] and info["installer_exists"])
        self.assertTrue(info["osk_configured"])
        self.assertFalse(info["running"])
        self.assertIsNone(info["pid"])
        self.assertEqual(info["vnc_port"], 5907)
        self.assertEqual(info["ssh_port"], 2223)
        self.assertEqual(info["qmp_port"], 4455)
        status = self.qemu.status(self.cfg)
        self.assertFalse(status["running"])
        self.assertTrue(status["configured"])
        self.assertTrue(status["ovmf_exists"])
        self.assertTrue(status["installer_exists"])
        self.assertTrue(status["osk_configured"])
        self.assertEqual(status["qemu_path"], self.qemu_exe)

    def test_validate_for_start_messages(self):
        q = self.qemu._cfg(self.cfg)
        self.qemu._validate_for_start(q)

        q = self.qemu._cfg(self.cfg)
        q["_qemu_path"] = None
        with self.assertRaises(QemuError) as ctx:
            self.qemu._validate_for_start(q)
        self.assertEqual(ctx.exception.code, "qemu_missing")
        self.assertIn("Prepare macOS VM", ctx.exception.message)

        q = self.qemu._cfg(self.cfg)
        q["_disk_path"] = self.root / "vm" / "missing.qcow2"
        with self.assertRaises(QemuError) as ctx:
            self.qemu._validate_for_start(q)
        self.assertEqual(ctx.exception.code, "disk_missing")
        self.assertIn("Prepare macOS VM", ctx.exception.message)

        q = self.qemu._cfg(self.cfg)
        bad_disk = self.root / "vm" / "bad.qcow2"
        bad_disk.write_bytes(b"not a qcow2 file")
        q["_disk_path"] = bad_disk
        with self.assertRaises(QemuError) as ctx:
            self.qemu._validate_for_start(q)
        self.assertEqual(ctx.exception.code, "disk_format")

        q = self.qemu._cfg(self.cfg)
        q["_opencore_path"] = self.root / "vm" / "missing-opencore.img"
        with self.assertRaises(QemuError) as ctx:
            self.qemu._validate_for_start(q)
        self.assertEqual(ctx.exception.code, "opencore_missing")

        q = self.qemu._cfg(self.cfg)
        q["_ovmf_vars_path"] = self.root / "vm" / "missing-vars.fd"
        with self.assertRaises(QemuError) as ctx:
            self.qemu._validate_for_start(q)
        self.assertEqual(ctx.exception.code, "ovmf_missing")
        self.assertIn("Prepare macOS VM", ctx.exception.message)

        q = self.qemu._cfg(self.cfg)
        q["osk"] = ""
        with self.assertRaises(QemuError) as ctx:
            self.qemu._validate_for_start(q)
        self.assertEqual(ctx.exception.code, "osk_missing")
        self.assertIn("Prepare macOS VM", ctx.exception.message)

        q = self.qemu._cfg(self.cfg)
        q["_installer_path"] = self.root / "vm" / "missing-installer.img"
        with self.assertRaises(QemuError) as ctx:
            self.qemu._validate_for_start(q)
        self.assertEqual(ctx.exception.code, "installer_missing")
        self.assertIn("Prepare macOS VM", ctx.exception.message)

    def test_start_already_running_ensures_power_watcher(self):
        self.qemu.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.qemu.state_path.write_text(
            json.dumps({"pid": 4242, "command": "old qemu command", "started_at": "2026-01-01T00:00:00Z"}),
            encoding="utf-8",
        )
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch(
            "macrunner.qemu.is_windows", return_value=False
        ), mock.patch("macrunner.power.ensure_process_watcher") as ensure:
            result = self.qemu.start(self.cfg)
        self.assertTrue(result["already_running"])
        self.assertEqual(result["pid"], 4242)
        ensure.assert_called_once_with(
            4242, "MacRunner macOS VM is running", lock_path=self.root / "vm" / "power_watch.lock"
        )

    def test_power_supervisor_repairs_watcher_until_vm_exits(self):
        stop = mock.Mock()
        stop.wait.side_effect = [False, False, False]
        lock_path = self.root / "vm" / "power_watch.lock"
        with mock.patch("macrunner.qemu._pid_is_qemu", side_effect=[True, True, False]), mock.patch(
            "macrunner.power.ensure_process_watcher"
        ) as ensure:
            self.qemu._power_supervise(4242, lock_path, stop)
        self.assertEqual(ensure.call_count, 2)
        ensure.assert_called_with(4242, "MacRunner macOS VM is running", lock_path=lock_path)
        self.assertEqual(stop.wait.call_count, 3)

    def test_start_refuses_when_not_set_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            qemu = QemuManager(root, ConfigStore(root))
            with mock.patch("macrunner.qemu.find_qemu", return_value=None):
                with self.assertRaises(QemuError) as ctx:
                    qemu.start()
            self.assertEqual(ctx.exception.code, "qemu_missing")
            self.assertIn("Prepare macOS VM", ctx.exception.message)

    def test_stale_pid_does_not_report_or_stop_unrelated_process(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            (self.root / "vm_state.json").write_text(
                json.dumps({"pid": sleeper.pid, "command": "old qemu command", "started_at": "2026-01-01T00:00:00Z"}),
                encoding="utf-8",
            )
            status = self.qemu.status(self.cfg)
            self.assertFalse(status["running"])
            result = self.qemu.stop(self.cfg)
            self.assertTrue(result["stopped"])
            self.assertFalse(result["was_running"])
            time.sleep(0.3)
            self.assertIsNone(sleeper.poll())
            self.assertFalse((self.root / "vm_state.json").exists())
        finally:
            sleeper.terminate()
            try:
                sleeper.wait(5)
            except subprocess.TimeoutExpired:
                sleeper.kill()

    def _seed_running_state(self, pid: int = 4242) -> None:
        self.qemu.state_path.write_text(
            json.dumps({"pid": pid, "command": "old qemu command", "started_at": "2026-01-01T00:00:00Z"}),
            encoding="utf-8",
        )

    def test_stop_when_not_running(self):
        result = self.qemu.stop(self.cfg)
        self.assertTrue(result["stopped"])
        self.assertFalse(result["was_running"])
        self.assertEqual(result["shutdown"], "not_running")
        self.assertFalse(result["forced"])
        self.assertEqual(result["timeout_seconds"], DEFAULT_SHUTDOWN_TIMEOUT)
        self.assertEqual(self.qemu.logs(10), "")

    def test_stop_requests_clean_shutdown_and_exits_without_force(self):
        self._seed_running_state(4242)
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", return_value=True
        ) as qmp, mock.patch.object(self.qemu, "_wait_exit", return_value=True) as wait, mock.patch.object(
            self.qemu, "_force_kill"
        ) as kill:
            result = self.qemu.stop(self.cfg, timeout=7.5)
        self.assertTrue(result["stopped"])
        self.assertTrue(result["was_running"])
        self.assertEqual(result["shutdown"], "clean")
        self.assertFalse(result["forced"])
        self.assertEqual(result["timeout_seconds"], 7.5)
        self.assertFalse(result["running"])
        qmp.assert_called_once_with(4455, ["qmp_capabilities", "system_powerdown"], timeout=2.5)
        wait.assert_called_once_with(4242, 7.5)
        kill.assert_not_called()
        self.assertFalse(self.qemu.state_path.exists())

    def test_stop_forces_qemu_after_timeout(self):
        self._seed_running_state(4242)
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", side_effect=[True, True]
        ) as qmp, mock.patch.object(self.qemu, "_wait_exit", side_effect=[False, True]) as wait, mock.patch.object(
            self.qemu, "_force_kill"
        ) as kill:
            result = self.qemu.stop(self.cfg, timeout=4.0)
        self.assertEqual(result["shutdown"], "forced")
        self.assertTrue(result["forced"])
        self.assertEqual(result["timeout_seconds"], 4.0)
        self.assertFalse(result["running"])
        self.assertEqual(
            qmp.call_args_list,
            [
                mock.call(4455, ["qmp_capabilities", "system_powerdown"], timeout=2.5),
                mock.call(4455, ["qmp_capabilities", "quit"], timeout=2.5),
            ],
        )
        self.assertEqual(wait.call_args_list, [mock.call(4242, 4.0), mock.call(4242, 3.0)])
        kill.assert_not_called()
        self.assertFalse(self.qemu.state_path.exists())

    def test_stop_kills_qemu_when_quit_does_not_exit(self):
        self._seed_running_state(4242)
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", side_effect=[True, True]
        ), mock.patch.object(self.qemu, "_wait_exit", side_effect=[False, False, True]) as wait, mock.patch.object(
            self.qemu, "_force_kill"
        ) as kill:
            result = self.qemu.stop(self.cfg, timeout=1.0)
        self.assertEqual(result["shutdown"], "forced")
        self.assertTrue(result["forced"])
        self.assertEqual(wait.call_args_list, [mock.call(4242, 1.0), mock.call(4242, 3.0), mock.call(4242, 3.0)])
        kill.assert_called_once_with(4242)
        self.assertFalse(self.qemu.state_path.exists())

    def test_stop_kills_qemu_when_quit_qmp_fails(self):
        self._seed_running_state(4242)
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", side_effect=[False, False]
        ) as qmp, mock.patch.object(self.qemu, "_wait_exit", side_effect=[False, True]) as wait, mock.patch.object(
            self.qemu, "_force_kill"
        ) as kill:
            result = self.qemu.stop(self.cfg, timeout=0.0)
        self.assertEqual(result["shutdown"], "forced")
        self.assertTrue(result["forced"])
        self.assertEqual(wait.call_args_list, [mock.call(4242, 0.0), mock.call(4242, 3.0)])
        kill.assert_called_once_with(4242)
        self.assertEqual(qmp.call_args_list[0], mock.call(4455, ["qmp_capabilities", "system_powerdown"], timeout=2.5))
        self.assertFalse(self.qemu.state_path.exists())

    def test_stop_waits_full_timeout_even_when_powerdown_qmp_fails(self):
        self._seed_running_state(4242)
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", side_effect=[False, True]
        ) as qmp, mock.patch.object(self.qemu, "_wait_exit", side_effect=[False, True]) as wait, mock.patch.object(
            self.qemu, "_force_kill"
        ) as kill:
            result = self.qemu.stop(self.cfg, timeout=2.0)
        self.assertTrue(result["forced"])
        self.assertEqual(wait.call_args_list, [mock.call(4242, 2.0), mock.call(4242, 3.0)])
        kill.assert_not_called()
        self.assertIn(mock.call(4455, ["qmp_capabilities", "quit"], timeout=2.5), qmp.call_args_list)

    def test_stop_reports_exited_when_powerdown_is_not_delivered(self):
        self._seed_running_state(4242)
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", return_value=False
        ), mock.patch.object(self.qemu, "_wait_exit", return_value=True), mock.patch.object(
            self.qemu, "_force_kill"
        ) as kill:
            result = self.qemu.stop(self.cfg, timeout=1.0)
        self.assertEqual(result["shutdown"], "exited")
        self.assertFalse(result["forced"])
        self.assertTrue(result["stopped"])
        kill.assert_not_called()
        self.assertFalse(self.qemu.state_path.exists())

    def test_stop_does_not_clear_newer_state_for_another_pid(self):
        self._seed_running_state(4242)

        def replace_state(_pid, _seconds):
            self._seed_running_state(9999)
            return True

        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", return_value=True
        ), mock.patch.object(self.qemu, "_wait_exit", side_effect=replace_state):
            result = self.qemu.stop(self.cfg, timeout=1.0)
        self.assertEqual(result["shutdown"], "clean")
        self.assertTrue(self.qemu.state_path.exists())
        self.assertEqual(json.loads(self.qemu.state_path.read_text())["pid"], 9999)

    def test_stop_uses_real_qmp_wire_for_clean_and_forced_paths(self):
        for forced in (False, True):
            with self.subTest(forced=forced):
                server = FakeQmpServer()
                try:
                    cfg = self.store.update({"runtime": {"qemu": {"qmp_port": server.port}}})
                    self._seed_running_state(4242)
                    wait = mock.Mock(side_effect=[False, True]) if forced else mock.Mock(return_value=True)
                    with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
                        self.qemu, "_wait_exit", wait
                    ), mock.patch.object(self.qemu, "_force_kill") as kill:
                        result = self.qemu.stop(cfg, timeout=1.0)
                    self.assertTrue(result["stopped"])
                    self.assertEqual(result["shutdown"], "forced" if forced else "clean")
                    kill.assert_not_called()
                    expected = ["qmp_capabilities", "system_powerdown"]
                    if forced:
                        expected += ["qmp_capabilities", "quit"]
                    self.assertEqual(server.commands, expected)
                    self.assertEqual(server.connections, 2 if forced else 1)
                finally:
                    server.close()

    def test_stop_raises_when_forced_stop_fails(self):
        self._seed_running_state(4242)
        with mock.patch("macrunner.qemu._pid_is_qemu", return_value=True), mock.patch.object(
            self.qemu, "_qmp", side_effect=[True, True]
        ), mock.patch.object(self.qemu, "_wait_exit", return_value=False), mock.patch.object(
            self.qemu, "_force_kill"
        ) as kill:
            with self.assertRaises(QemuError) as ctx:
                self.qemu.stop(self.cfg, timeout=0.5)
        self.assertEqual(ctx.exception.code, "qemu_stop_failed")
        self.assertIn("did not stop", ctx.exception.message)
        kill.assert_called_once_with(4242)
        self.assertTrue(self.qemu.state_path.exists())

    def test_normalize_shutdown_timeout_validation(self):
        self.assertEqual(normalize_shutdown_timeout(None), DEFAULT_SHUTDOWN_TIMEOUT)
        self.assertEqual(normalize_shutdown_timeout(0), 0.0)
        self.assertEqual(normalize_shutdown_timeout(MAX_SHUTDOWN_TIMEOUT), MAX_SHUTDOWN_TIMEOUT)
        for bad in (-0.1, MAX_SHUTDOWN_TIMEOUT + 1, True, "5", float("nan")):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_shutdown_timeout(bad)
        with self.assertRaises(ValueError):
            self.qemu.stop(self.cfg, timeout=-1)

    def test_logs_mask_the_osk(self):
        self.qemu.logs_dir.mkdir(parents=True, exist_ok=True)
        self.qemu.log_path.write_text(
            "line one\nqemu-system-x86_64 -device isa-applesmc,osk=" + TEST_OSK + " -m 8192\n",
            encoding="utf-8",
        )
        text = self.qemu.logs(10)
        self.assertNotIn(TEST_OSK, text)
        self.assertIn("isa-applesmc,osk=***", text)
        self.assertIn("line one", text)

    def test_export_log_masks_the_osk_and_keeps_the_newest_bytes(self):
        self.qemu.logs_dir.mkdir(parents=True, exist_ok=True)
        self.qemu.log_path.write_text(
            "OLD-MARKER\n"
            + "x" * 100
            + "\nLAST-MARKER osk="
            + TEST_OSK
            + "\n",
            encoding="utf-8",
        )
        full = self.qemu.export_log()
        self.assertIn("OLD-MARKER", full)
        self.assertIn("LAST-MARKER", full)
        self.assertIn("osk=***", full)
        self.assertNotIn(TEST_OSK, full)

        tail = self.qemu.export_log(max_bytes=120)
        self.assertTrue(tail.startswith("[Earlier VM log output was omitted.]\n"))
        self.assertNotIn("OLD-MARKER", tail)
        self.assertIn("LAST-MARKER", tail)
        self.assertIn("osk=***", tail)
        self.assertNotIn(TEST_OSK, tail)
        self.qemu.log_path.unlink()
        self.assertEqual(self.qemu.export_log(), "")


if __name__ == "__main__":
    unittest.main()
