"""Lifecycle, guard, DNS and status on an existing MicroShift host (ADR-058)."""

from __future__ import annotations

from pathlib import Path

import pytest

from aap_demo.cluster import coredns, deploy, microshift_host, preflight
from aap_demo.cluster import status as status_mod
from aap_demo.core.errors import AapDemoError, ClusterUnreachableError
from aap_demo.exec.runner import CompletedCommand, FakeRunner
from aap_demo.infra import base

HOST = "lab.example.net"
API = f"https://{HOST}:6443"
SHOW = "systemctl show -p LoadState -p ActiveState microshift"


@pytest.fixture
def host_ctx(app_ctx, tmp_path):
    app_ctx.config.set("core.infra", "microshift")
    app_ctx.config.set("microshift.host", HOST)
    app_ctx.env = {"HOME": str(tmp_path)}
    return app_ctx


def _ssh(answers, kubectl=None, *, other=None):
    """ssh answered by remote command; kubectl by argv prefix.

    ``other`` answers remote commands not listed; without it they fail the test.
    """

    def answer(args):
        code, out = answers[args[-1]] if other is None else answers.get(args[-1], other)
        return CompletedCommand(argv=args, returncode=code, stdout=out)

    runner = FakeRunner().register("ssh", answer)
    for prefix, stdout in (kubectl or {}).items():
        runner.ok(prefix, stdout=stdout)
    return runner


def _active(state="active", load="loaded"):
    return (0, f"LoadState={load}\nActiveState={state}\n")


# -- deploy's cluster check ------------------------------------------------


def test_deploy_never_creates_on_a_host(host_ctx) -> None:
    host_ctx.runner = _ssh({SHOW: _active()})
    assert deploy.ensure_cluster_running(host_ctx) == base.STATE_RUNNING
    assert not any(call.argv[0] == "crc" for call in host_ctx.runner.calls)


def test_deploy_starts_a_stopped_host(host_ctx) -> None:
    host_ctx.runner = _ssh(
        {
            SHOW: _active("inactive"),
            "sudo systemctl start microshift": (0, ""),
            "sudo microshift healthcheck --timeout 300s": (0, ""),
        }
    )
    assert deploy.ensure_cluster_running(host_ctx) == base.STATE_STOPPED
    assert "sudo systemctl start microshift" in [c.argv[-1] for c in host_ctx.runner.calls]


def test_deploy_on_a_host_without_microshift_explains_and_installs_nothing(host_ctx) -> None:
    host_ctx.runner = _ssh(
        {
            SHOW: _active("inactive", load="not-found"),
            "true": (0, ""),
            "sudo -n true": (0, ""),
        }
    )
    with pytest.raises(ClusterUnreachableError) as excinfo:
        deploy.ensure_cluster_running(host_ctx)
    assert "not installed" in (excinfo.value.hint or "")
    remote = [c.argv[-1] for c in host_ctx.runner.calls]
    assert not any("dnf" in r or "install" in r.split() for r in remote)


# -- destroy -----------------------------------------------------------------


def test_destroy_removes_only_what_aap_demo_added(host_ctx, monkeypatch) -> None:
    host_ctx.assume_yes = True
    host_ctx.paths.kubeconfig.parent.mkdir(parents=True, exist_ok=True)
    host_ctx.paths.kubeconfig.write_text("apiVersion: v1\n")
    torn_down = []
    from aap_demo.cluster import aap as aap_mod
    from aap_demo.cluster import bootstrap

    monkeypatch.setattr(aap_mod, "teardown", lambda ctx, namespace: torn_down.append(namespace))
    monkeypatch.setattr(bootstrap, "_forget_old_cluster", lambda ctx: None)
    runner = FakeRunner()
    runner.ok("kubectl get namespace aap-operator")
    runner.ok("kubectl delete storageclass nfs-local-rwx")
    runner.ok("kubectl delete namespace nfs-storage")
    host_ctx.runner = runner

    bootstrap.destroy(host_ctx)

    assert torn_down == ["aap-operator"]
    assert not host_ctx.paths.kubeconfig.exists()
    argv = [" ".join(c.argv) for c in runner.calls]
    assert not any(a.startswith(("crc", "ssh")) for a in argv)
    assert "MicroShift, its data, OLM and the host's packages are left in place." in (
        host_ctx.console.stdout
    )


# -- remote-kubeconfig guard -------------------------------------------------


@pytest.fixture
def host_kubeconfig(host_ctx, tmp_path: Path) -> Path:
    path = tmp_path / "mine.yaml"
    path.write_text("apiVersion: v1\n")
    host_ctx.kubeconfig_override = path
    return path


def _no_crc(name):
    return None if name == "crc" else f"/usr/bin/{name}"


def test_the_guard_accepts_the_configured_host_api(host_ctx, host_kubeconfig) -> None:
    host_ctx.runner = FakeRunner().ok("kubectl --kubeconfig", stdout=API)
    assert preflight.setup_kubeconfig(host_ctx, which=_no_crc) == host_kubeconfig


def test_the_guard_still_refuses_any_other_api(host_ctx, host_kubeconfig) -> None:
    host_ctx.runner = FakeRunner().ok(
        "kubectl --kubeconfig", stdout="https://api.prod.example.com:6443"
    )
    with pytest.raises(AapDemoError, match="remote cluster"):
        preflight.setup_kubeconfig(host_ctx, which=_no_crc)


def test_the_crc_guard_does_not_trust_a_configured_host(app_ctx, tmp_path) -> None:
    """Selecting crc again must not keep trusting the MicroShift host's API."""
    app_ctx.config.set("microshift.host", HOST)
    path = tmp_path / "mine.yaml"
    path.write_text("apiVersion: v1\n")
    app_ctx.kubeconfig_override = path
    app_ctx.env = {"HOME": str(tmp_path)}
    app_ctx.runner = FakeRunner().ok("kubectl --kubeconfig", stdout=API)
    with pytest.raises(AapDemoError, match="remote cluster"):
        preflight.setup_kubeconfig(app_ctx, which=_no_crc)


def test_a_managed_kubeconfig_for_another_cluster_counts_as_stale(host_ctx) -> None:
    host_ctx.runner = FakeRunner().ok("kubectl", stdout="https://127.0.0.1:6443")
    assert preflight._aimed_elsewhere(host_ctx) is True
    host_ctx.runner = FakeRunner().ok("kubectl", stdout=API)
    assert preflight._aimed_elsewhere(host_ctx) is False


def test_crc_never_checks_where_its_kubeconfig_points(app_ctx) -> None:
    app_ctx.runner = FakeRunner()  # any kubectl call would fail the test
    assert preflight._aimed_elsewhere(app_ctx) is False


# -- DNS ---------------------------------------------------------------------

BASEDOMAIN_GREP = (
    "grep -h baseDomain /etc/microshift/config.d/99-aap-demo-dns.yaml /etc/microshift/config.yaml"
)


def test_route_domain_is_read_even_when_the_drop_in_is_missing(host_ctx) -> None:
    """grep exits 2 for the missing file but still prints the match in config.yaml."""
    host_ctx.runner = _ssh({BASEDOMAIN_GREP: (2, "  baseDomain: microshift.example.net\n")})
    assert coredns._detect_route_domain(host_ctx) == "apps.microshift.example.net"


def test_a_host_with_real_dns_gets_no_coredns_rewrite(host_ctx) -> None:
    host_ctx.runner = _ssh({BASEDOMAIN_GREP: (0, "  baseDomain: microshift.example.net\n")})
    assert coredns.configure(host_ctx) is True
    assert coredns.verify(host_ctx) is True
    assert all(c.argv[0] == "ssh" for c in host_ctx.runner.calls)  # no ConfigMap patch
    assert "the host's DNS serves it" in host_ctx.console.stdout


def test_a_host_never_has_its_resolv_conf_rewritten(host_ctx) -> None:
    host_ctx.runner = FakeRunner()
    assert coredns.ensure_search_domain(host_ctx) is True
    assert host_ctx.runner.calls == []


# -- status and warnings ------------------------------------------------------


def test_status_reads_a_host_from_systemd_and_the_cluster(host_ctx) -> None:
    host_ctx.runner = _ssh(
        {SHOW: _active()},
        kubectl={
            "kubectl get configmap microshift-version": "4.22.24",
            "kubectl": "",
            "git": "",
        },
        other=(0, ""),  # the node stats script
    )
    report = status_mod.gather(host_ctx)
    assert report.infra == "MicroShift host"
    assert report.cluster_state == base.STATE_RUNNING
    assert report.cluster_version == "4.22.24"
    assert report.cluster_name == f"MicroShift on {HOST}"
    assert not any(c.argv[0] == "crc" for c in host_ctx.runner.calls)


@pytest.mark.parametrize(
    ("answer", "warning"),
    [
        (_active("inactive"), "MicroShift is stopped on the host"),
        (_active("inactive", load="not-found"), "MicroShift is not installed"),
        ((255, ""), "not answering over SSH"),
    ],
)
def test_cluster_state_warnings_describe_the_host(host_ctx, answer, warning) -> None:
    host_ctx.runner = _ssh({SHOW: answer})
    preflight.warn_cluster_state(host_ctx)
    assert warning in host_ctx.console.stdout


def test_a_running_host_prints_no_warning(host_ctx) -> None:
    host_ctx.runner = _ssh({SHOW: _active()})
    preflight.warn_cluster_state(host_ctx)
    assert host_ctx.console.stdout == ""


def test_microshift_host_module_exports() -> None:
    assert set(microshift_host.__all__) >= {"create", "destroy", "ensure_running"}
