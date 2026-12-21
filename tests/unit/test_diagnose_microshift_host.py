"""diagnose on an existing MicroShift host (ADR-058)."""

from __future__ import annotations

import pytest

from aap_demo.diagnostics import checks
from aap_demo.exec.node import NodeAccess
from aap_demo.exec.runner import CompletedCommand, FakeRunner
from aap_demo.infra import base

NODE = NodeAccess(destination="admin@lab", port=22, key=None, verify_host_key=True)


@pytest.mark.parametrize(
    ("resolv", "slow"),
    [
        ("search local\nnameserver 192.168.122.1\n", ["local"]),
        ("domain lab.local\n", ["lab.local"]),
        ("search example.net corp.local.\n", ["corp.local."]),
        ("search example.net localdomain\n", []),
        ("nameserver 192.168.122.1\n", []),
    ],
)
def test_mdns_search_domains(resolv, slow) -> None:
    assert checks.mdns_search_domains(resolv) == slow


def _runner(resolv: str, df: str = "26") -> FakeRunner:
    def node(args):
        remote = args[-1]
        if remote == "cat /etc/resolv.conf":
            return CompletedCommand(argv=args, returncode=0, stdout=resolv)
        if remote.startswith("bash -c 'df /var"):
            return CompletedCommand(argv=args, returncode=0, stdout=df + "\n")
        raise AssertionError(f"unexpected remote command: {remote}")

    runner = FakeRunner().register("ssh", node)
    runner.ok("kubectl get pods -n openshift-dns", stdout="dns-default-x 2/2 Running 0 1d")
    runner.ok("kubectl")
    return runner


def _section(report, name):
    return next(s for s in report.sections if s.name == name)


def test_a_local_search_domain_is_a_warning_with_the_fix() -> None:
    target = checks.HostTarget(label="MicroShift host", state=base.STATE_RUNNING, node=NODE)
    report = checks.run(_runner("search local\nnameserver 192.168.122.1\n"), "aap", target=target)
    dns = [c.message for c in _section(report, "DNS").checks]
    assert any("searches local" in m for m in dns)
    assert any(m.startswith("Fix:") for m in dns)
    assert report.warnings >= 1


def test_the_host_state_replaces_the_crc_checks() -> None:
    target = checks.HostTarget(label="MicroShift host", state=base.STATE_STOPPED, node=NODE)
    runner = FakeRunner().fail("kubectl cluster-info")
    report = checks.run(runner, "aap", target=target)
    assert report.cluster_reachable is False
    cluster = [c.message for c in _section(report, "Cluster").checks]
    assert cluster[0] == "MicroShift is stopped on admin@lab — run: aap-demo start"
    assert not any(call.argv[0] == "crc" for call in runner.calls)


def test_host_disk_usage_comes_from_the_host() -> None:
    target = checks.HostTarget(label="MicroShift host", state=base.STATE_RUNNING, node=NODE)
    report = checks.run(_runner("search example.net\n", df="93"), "aap", target=target)
    storage = [(c.level, c.message) for c in _section(report, "Storage").checks]
    assert ("fail", "Disk usage: 93% — critically low space") in storage
