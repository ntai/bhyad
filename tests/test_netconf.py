from __future__ import annotations

import ipaddress
import subprocess

import pytest

from app.vmbhyve import netconf

_BRIDGE_OUTPUT = """vm-public: flags=1008843<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST,LOWER_UP> metric 0 mtu 1500
	options=0
	ether ce:ef:c5:6e:f6:c9
	inet 192.168.10.99 netmask 0xffffffff broadcast 192.168.10.99
	id 00:00:00:00:00:00 priority 32768 hellotime 2 fwddelay 15
	member: tap5 flags=143<LEARNING,DISCOVER,AUTOEDGE,AUTOPTP>
	        ifmaxaddr 0 port 9 priority 128 path cost 2000000
	member: tap0 flags=143<LEARNING,DISCOVER,AUTOEDGE,AUTOPTP>
	        ifmaxaddr 0 port 4 priority 128 path cost 2000000
	member: em0 flags=143<LEARNING,DISCOVER,AUTOEDGE,AUTOPTP>
	        ifmaxaddr 0 port 1 priority 128 path cost 20000
	groups: bridge vm-switch viid-4c918@
"""

_ISOLATED_BRIDGE_OUTPUT = """vm-isolated: flags=1008843<UP,BROADCAST,RUNNING> metric 0 mtu 1500
	member: tap2 flags=143<LEARNING,DISCOVER,AUTOEDGE,AUTOPTP>
	        ifmaxaddr 0 port 2 priority 128 path cost 2000000
	groups: bridge vm-switch viid-abcde@
"""

_EM0_OUTPUT = """em0: flags=1008943<UP,BROADCAST,RUNNING,PROMISC,SIMPLEX,MULTICAST,LOWER_UP> metric 0 mtu 1500
	options=4a500b9<RXCSUM,VLAN_MTU>
	ether 3c:ec:ef:c5:3c:f5
	inet 192.168.10.9 netmask 0xffffff00 broadcast 192.168.10.255
	media: Ethernet autoselect (1000baseT <full-duplex>)
	status: active
"""

_ARP_OUTPUT = """? (192.168.10.162) at 58:9c:fc:08:4f:c5 on em0 expires in 1199 seconds [ethernet]
? (192.168.10.1) at 58:9c:fc:10:e3:32 on em0 expires in 1188 seconds [ethernet]
"""


def _fake_run(output: str):
    def run(args, **kwargs):
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=output, stderr="")

    return run


def test_bridge_members(monkeypatch):
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(_BRIDGE_OUTPUT))
    assert netconf.bridge_members("vm-public") == ["tap5", "tap0", "em0"]


def test_uplink_interface_skips_taps(monkeypatch):
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(_BRIDGE_OUTPUT))
    assert netconf._uplink_interface("vm-public") == "em0"


def test_uplink_interface_none_when_only_taps(monkeypatch):
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(_ISOLATED_BRIDGE_OUTPUT))
    assert netconf._uplink_interface("vm-isolated") is None


def test_interface_ipv4_network_parses_netmask(monkeypatch):
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(_EM0_OUTPUT))
    subnet = netconf._interface_ipv4_network("em0")
    assert subnet == ipaddress.ip_network("192.168.10.0/24")


def test_interface_ipv4_network_none_without_inet_line(monkeypatch):
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run("em0: flags=0\n"))
    assert netconf._interface_ipv4_network("em0") is None


def test_read_arp_table_parses_and_lowercases_mac(monkeypatch):
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(_ARP_OUTPUT))
    table = netconf._read_arp_table()
    assert table["58:9c:fc:08:4f:c5"] == "192.168.10.162"
    assert table["58:9c:fc:10:e3:32"] == "192.168.10.1"


def test_locate_ip_by_mac_skips_sweep_when_already_in_arp_table(monkeypatch):
    monkeypatch.setattr(netconf, "_read_arp_table", lambda: {"58:9c:fc:08:4f:c5": "192.168.10.162"})
    sweep_calls = []
    monkeypatch.setattr(netconf, "_ping_sweep", lambda subnet, timeout_s=1: sweep_calls.append(subnet))
    # switch_interface/_uplink_interface should never be reached at all —
    # the whole point is avoiding them when the ARP table already answers.
    def fail(*a, **k):
        raise AssertionError("should not be called when already in the ARP table")

    monkeypatch.setattr(netconf, "switch_interface", fail)
    monkeypatch.setattr(netconf, "_uplink_interface", fail)

    ip = netconf.locate_ip_by_mac("public", "58:9C:FC:08:4F:C5")

    assert ip == "192.168.10.162"
    assert sweep_calls == []


def test_locate_ip_by_mac_returns_none_without_uplink(monkeypatch):
    monkeypatch.setattr(netconf, "_read_arp_table", lambda: {})
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-isolated")
    monkeypatch.setattr(netconf, "_uplink_interface", lambda bridge: None)

    assert netconf.locate_ip_by_mac("isolated", "58:9c:fc:08:4f:c5") is None


def test_locate_ip_by_mac_returns_none_when_subnet_too_large(monkeypatch):
    monkeypatch.setattr(netconf, "_read_arp_table", lambda: {})
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
    monkeypatch.setattr(netconf, "_uplink_interface", lambda bridge: "em0")
    monkeypatch.setattr(netconf, "_interface_ipv4_network", lambda iface: ipaddress.ip_network("10.0.0.0/8"))

    assert netconf.locate_ip_by_mac("public", "58:9c:fc:08:4f:c5") is None


def test_locate_ip_by_mac_sweeps_when_not_already_in_arp_table(monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
    monkeypatch.setattr(netconf, "_uplink_interface", lambda bridge: "em0")
    monkeypatch.setattr(
        netconf, "_interface_ipv4_network", lambda iface: ipaddress.ip_network("192.168.10.0/30")
    )
    sweep_calls = []
    monkeypatch.setattr(netconf, "_ping_sweep", lambda subnet, timeout_s=1: sweep_calls.append(subnet))
    # Empty on the pre-sweep check, populated on the post-sweep recheck.
    arp_tables = iter([{}, {"58:9c:fc:08:4f:c5": "192.168.10.162"}])
    monkeypatch.setattr(netconf, "_read_arp_table", lambda: next(arp_tables))

    ip = netconf.locate_ip_by_mac("public", "58:9C:FC:08:4F:C5")

    assert ip == "192.168.10.162"
    assert len(sweep_calls) == 1


def test_locate_ip_by_mac_not_found(monkeypatch):
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "vm-public")
    monkeypatch.setattr(netconf, "_uplink_interface", lambda bridge: "em0")
    monkeypatch.setattr(
        netconf, "_interface_ipv4_network", lambda iface: ipaddress.ip_network("192.168.10.0/30")
    )
    monkeypatch.setattr(netconf, "_ping_sweep", lambda subnet, timeout_s=1: None)
    monkeypatch.setattr(netconf, "_read_arp_table", lambda: {})

    assert netconf.locate_ip_by_mac("public", "58:9c:fc:08:4f:c5") is None


def test_ensure_bpf_devfs_ruleset_creates_file_when_missing(tmp_path, monkeypatch):
    rules_path = tmp_path / "devfs.rules"
    monkeypatch.setattr(netconf, "_DEVFS_RULES_PATH", rules_path)
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(""))

    number = netconf.ensure_bpf_devfs_ruleset()

    assert number == 100
    text = rules_path.read_text()
    assert f"[bhyad_jail_vnet_dhcp={number}]" in text
    assert "add path 'bpf*' unhide" in text


def test_ensure_bpf_devfs_ruleset_is_idempotent(tmp_path, monkeypatch):
    rules_path = tmp_path / "devfs.rules"
    monkeypatch.setattr(netconf, "_DEVFS_RULES_PATH", rules_path)
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(""))

    first = netconf.ensure_bpf_devfs_ruleset()
    text_after_first = rules_path.read_text()
    second = netconf.ensure_bpf_devfs_ruleset()

    assert first == second == 100
    assert rules_path.read_text() == text_after_first  # unchanged -- nothing appended twice


def test_ensure_bpf_devfs_ruleset_never_overwrites_existing_content(tmp_path, monkeypatch):
    rules_path = tmp_path / "devfs.rules"
    rules_path.write_text("[someone_elses_ruleset=50]\nadd path 'nvme*' unhide\n")
    monkeypatch.setattr(netconf, "_DEVFS_RULES_PATH", rules_path)
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(""))

    number = netconf.ensure_bpf_devfs_ruleset()

    assert number == 100  # picks a free number above the floor, not 50 or 51
    text = rules_path.read_text()
    assert "[someone_elses_ruleset=50]" in text
    assert "add path 'nvme*' unhide" in text


def test_ensure_bpf_devfs_ruleset_picks_next_free_number_above_floor(tmp_path, monkeypatch):
    rules_path = tmp_path / "devfs.rules"
    rules_path.write_text("[something_else=100]\nadd hide\n")
    monkeypatch.setattr(netconf, "_DEVFS_RULES_PATH", rules_path)
    monkeypatch.setattr(netconf.subprocess, "run", _fake_run(""))

    number = netconf.ensure_bpf_devfs_ruleset()

    assert number == 101
