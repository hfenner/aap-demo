"""NodeAccess: one way to reach the cluster node, whatever runs it."""

from __future__ import annotations

from pathlib import Path

from aap_demo.exec import node as node_mod
from aap_demo.exec import ssh as ssh_mod
from aap_demo.exec.runner import FakeRunner


def test_crc_node_needs_a_crc_key(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path)}
    assert node_mod.crc_node(env) is None

    machines = tmp_path / ".crc" / "machines" / "crc"
    machines.mkdir(parents=True)
    (machines / "id_ecdsa").write_text("k")
    node = node_mod.crc_node(env)
    assert node is not None
    assert (node.destination, node.port) == ("core@127.0.0.1", 2222)
    assert node.key == machines / "id_ecdsa"


def test_a_crc_node_builds_the_same_argv_as_the_ssh_helpers(tmp_path: Path) -> None:
    key = tmp_path / "id_ecdsa"
    node = node_mod.NodeAccess(destination=ssh_mod.CRC_SSH_USER, port=2222, key=key)
    assert node.ssh_argv("cat", "/etc/hosts") == ssh_mod.remote_argv(key, "cat", "/etc/hosts")
    assert node.ssh_argv("true", sudo=False, connect_timeout=2) == ssh_mod.remote_argv(
        key, "true", sudo=False, connect_timeout=2
    )


def test_another_node_uses_its_own_destination_and_port(tmp_path: Path) -> None:
    node = node_mod.NodeAccess(destination="admin@lab-host", port=22, key=tmp_path / "id")
    argv = node.ssh_argv("systemctl", "is-active", "microshift")
    assert argv[:3] == ["ssh", "-p", "22"]
    assert argv[-2] == "admin@lab-host"
    assert argv[-1] == "sudo systemctl is-active microshift"


def test_run_goes_through_the_runner(tmp_path: Path) -> None:
    node = node_mod.NodeAccess(destination="admin@lab-host", port=22, key=tmp_path / "id")
    runner = FakeRunner().ok("ssh -p 22", stdout="active\n")
    assert node.run(runner, "systemctl", "is-active", "microshift").stdout == "active\n"


def test_interactive_shell_targets_the_node(tmp_path: Path) -> None:
    node = node_mod.NodeAccess(destination="admin@lab-host", port=22, key=tmp_path / "id")
    calls = []
    node.interactive_shell(exec_func=lambda prog, argv: calls.append(argv), is_windows=False)
    assert calls[0][:3] == ["ssh", "-p", "22"] and calls[0][-1] == "admin@lab-host"


def test_for_context_is_the_crc_node_today(app_ctx, tmp_path: Path) -> None:
    app_ctx.env = {"HOME": str(tmp_path)}
    assert node_mod.for_context(app_ctx) is None
