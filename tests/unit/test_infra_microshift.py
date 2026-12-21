"""The existing-MicroShift-host backend (ADR-058)."""

from __future__ import annotations

from pathlib import Path

import pytest

from aap_demo.core.errors import ClusterUnreachableError, ConfigError
from aap_demo.exec import node as node_mod
from aap_demo.exec.runner import CompletedCommand, FakeRunner
from aap_demo.infra import base, registry
from aap_demo.infra import microshift as ms

SHOW = "ssh -p 22"


@pytest.fixture
def host_ctx(app_ctx):
    app_ctx.config.set("core.infra", "microshift")
    app_ctx.config.set("microshift.host", "lab.example.net")
    app_ctx.config.set("microshift.user", "admin")
    return app_ctx


def test_registry_defaults_to_crc(app_ctx) -> None:
    assert registry.name(app_ctx) == "crc"
    assert isinstance(registry.backend(app_ctx), registry.CrcBackend)


def test_registry_selects_the_microshift_host(host_ctx) -> None:
    assert isinstance(registry.backend(host_ctx), ms.MicroShiftHost)
    assert registry.is_crc(host_ctx) is False


def test_a_missing_host_is_a_configuration_error(app_ctx) -> None:
    app_ctx.config.set("core.infra", "microshift")
    with pytest.raises(ConfigError) as excinfo:
        ms.settings(app_ctx)
    assert "microshift.host" in (excinfo.value.hint or "")


def test_settings_default_the_api_to_the_ssh_host(host_ctx) -> None:
    s = ms.settings(host_ctx)
    assert s.api_url == "https://lab.example.net:6443"
    assert s.kubeconfig_path == "/var/lib/microshift/resources/kubeadmin/lab.example.net/kubeconfig"
    assert s.destination == "admin@lab.example.net"


def test_an_explicit_api_name_picks_its_kubeconfig(host_ctx) -> None:
    host_ctx.config.set("microshift.api", "https://api.microshift.example.net:6443")
    s = ms.settings(host_ctx)
    assert s.api_host == "api.microshift.example.net"
    assert s.kubeconfig_path.endswith("/api.microshift.example.net/kubeconfig")
    assert ms.MicroShiftHost().api_hosts(host_ctx) == frozenset({"api.microshift.example.net"})


def test_the_host_node_checks_host_keys_and_uses_ssh_defaults(host_ctx) -> None:
    node = node_mod.for_context(host_ctx)
    assert node is not None
    argv = node.ssh_argv("true", sudo=False)
    assert argv[:3] == ["ssh", "-p", "22"]
    assert "StrictHostKeyChecking=accept-new" in argv
    assert not any(a.startswith("UserKnownHostsFile=") for a in argv)
    assert "-i" not in argv and "IdentitiesOnly=yes" not in argv
    assert argv[-2:] == ["admin@lab.example.net", "true"]


def test_an_explicit_key_is_used_alone(host_ctx, tmp_path: Path) -> None:
    host_ctx.config.set("microshift.ssh_key", str(tmp_path / "id_lab"))
    argv = node_mod.for_context(host_ctx).ssh_argv("true", sudo=False)
    assert argv[argv.index("-i") + 1] == str(tmp_path / "id_lab")
    assert "IdentitiesOnly=yes" in argv


def test_a_host_without_a_user_lets_ssh_choose(host_ctx) -> None:
    host_ctx.config.set("microshift.user", "")
    assert node_mod.for_context(host_ctx).destination == "lab.example.net"


@pytest.mark.parametrize(
    ("stdout", "state"),
    [
        ("LoadState=loaded\nActiveState=active\n", base.STATE_RUNNING),
        ("LoadState=loaded\nActiveState=inactive\n", base.STATE_STOPPED),
        ("LoadState=loaded\nActiveState=failed\n", base.STATE_STOPPED),
        ("LoadState=not-found\nActiveState=inactive\n", base.STATE_NOT_CREATED),
        ("", base.STATE_UNKNOWN),
    ],
)
def test_state_reads_systemd(host_ctx, stdout, state) -> None:
    host_ctx.runner = FakeRunner().ok(SHOW, stdout=stdout)
    assert ms.MicroShiftHost().state(host_ctx) == state


def test_an_unreachable_host_is_unknown(host_ctx) -> None:
    host_ctx.runner = FakeRunner().fail(SHOW, returncode=255)
    assert ms.MicroShiftHost().state(host_ctx) == base.STATE_UNKNOWN


def test_start_waits_for_the_healthcheck(host_ctx) -> None:
    host_ctx.runner = FakeRunner().ok(SHOW)
    ms.MicroShiftHost().start(host_ctx)
    remote = [call.argv[-1] for call in host_ctx.runner.calls]
    assert remote == [
        "sudo systemctl start microshift",
        "sudo microshift healthcheck --timeout 300s",
    ]


def test_start_reports_an_unhealthy_host(host_ctx) -> None:
    host_ctx.runner = _by_remote(
        {
            "sudo systemctl start microshift": (0, ""),
            "sudo microshift healthcheck --timeout 300s": (1, "timed out"),
        }
    )
    with pytest.raises(ClusterUnreachableError, match="did not become healthy"):
        ms.MicroShiftHost().start(host_ctx)


def test_stop_also_stops_the_pods(host_ctx) -> None:
    host_ctx.assume_yes = True
    host_ctx.runner = FakeRunner().ok(SHOW)
    ms.MicroShiftHost().stop(host_ctx)
    remote = [call.argv[-1] for call in host_ctx.runner.calls]
    assert remote == ["sudo systemctl stop microshift", "sudo systemctl stop kubepods.slice"]
    assert "every pod" in host_ctx.console.stdout


def test_check_passes_a_ready_host(host_ctx) -> None:
    host_ctx.runner = _by_remote(
        {
            "true": (0, ""),
            "sudo -n true": (0, ""),
            "systemctl show -p LoadState -p ActiveState microshift": (
                0,
                "LoadState=loaded\nActiveState=active\n",
            ),
            "sudo test -s /var/lib/microshift/resources/kubeadmin/lab.example.net/kubeconfig": (
                0,
                "",
            ),
        }
    )
    assert ms.MicroShiftHost().check(host_ctx) == []


def test_check_stops_at_an_unreachable_host(host_ctx) -> None:
    host_ctx.runner = _by_remote({"true": (255, "")})
    problems = ms.MicroShiftHost().check(host_ctx)
    assert len(problems) == 1 and "Cannot reach admin@lab.example.net" in problems[0]


def test_check_never_offers_to_install_microshift(host_ctx) -> None:
    host_ctx.runner = _by_remote(
        {
            "true": (0, ""),
            "sudo -n true": (0, ""),
            "systemctl show -p LoadState -p ActiveState microshift": (
                0,
                "LoadState=not-found\nActiveState=inactive\n",
            ),
        }
    )
    (problem,) = ms.MicroShiftHost().check(host_ctx)
    assert "not installed" in problem and "does not install it" in problem


def test_check_names_the_api_names_the_host_serves(host_ctx) -> None:
    host_ctx.runner = _by_remote(
        {
            "true": (0, ""),
            "sudo -n true": (0, ""),
            "systemctl show -p LoadState -p ActiveState microshift": (
                0,
                "LoadState=loaded\nActiveState=active\n",
            ),
            "sudo test -s /var/lib/microshift/resources/kubeadmin/lab.example.net/kubeconfig": (
                1,
                "",
            ),
            "sudo ls -1 /var/lib/microshift/resources/kubeadmin": (
                0,
                "kubeconfig\nlab.local\napi.lab.example.net\n",
            ),
        }
    )
    (problem,) = ms.MicroShiftHost().check(host_ctx)
    assert "lab.local, api.lab.example.net" in problem


def _by_remote(answers):
    """A runner that answers ssh by the remote command, the last argv element."""

    def answer(args):
        code, out = answers[args[-1]]
        return CompletedCommand(argv=args, returncode=code, stdout=out)

    return FakeRunner().register("ssh", answer)
