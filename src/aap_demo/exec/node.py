"""Shell access to the cluster node, independent of the backend behind it.

Steps that have to touch the node itself (CRI-O's pull secret and signature
policy, ``/etc/resolv.conf``, disk usage, ``crictl``) ask for a
:class:`NodeAccess` instead of building ``ssh -p 2222 core@127.0.0.1`` by hand.
Today the only backend is the OpenShift Local VM (:func:`crc_node`); a host
that runs MicroShift directly is reached the same way with a different
address, user and key.

The SSH command lines themselves are built by :mod:`aap_demo.exec.ssh`, so a
CRC node produces exactly the argv it always has.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional

from aap_demo.exec import ssh as ssh_mod


@dataclass(frozen=True)
class NodeAccess:
    """Where the node's shell is and which key opens it."""

    #: ``user@host`` as ssh takes it.
    destination: str
    port: int
    key: Path

    def ssh_argv(self, *remote_cmd: str, sudo: bool = True, connect_timeout: int = 10) -> List[str]:
        """The non-interactive ``ssh …`` argv, for callers that pipe data through it."""
        return ssh_mod.remote_argv(
            self.key,
            *remote_cmd,
            sudo=sudo,
            connect_timeout=connect_timeout,
            destination=self.destination,
            port=self.port,
        )

    def run(
        self,
        runner: Any,
        *remote_cmd: str,
        sudo: bool = True,
        timeout: Optional[float] = None,
        connect_timeout: int = 10,
    ) -> Any:
        """Run one command on the node through ``runner`` and return its result."""
        return ssh_mod.exec_remote(
            runner,
            self.key,
            *remote_cmd,
            sudo=sudo,
            timeout=timeout,
            connect_timeout=connect_timeout,
            destination=self.destination,
            port=self.port,
        )

    def interactive_shell(self, **injected: Callable[..., Any]) -> None:
        """Replace this process with an interactive ssh session (``aap-demo ssh``)."""
        ssh_mod.interactive_shell(
            self.key, destination=self.destination, port=self.port, **injected
        )


def crc_node(env: Mapping[str, str]) -> Optional[NodeAccess]:
    """The OpenShift Local VM, or None when CRC has not created a key for it."""
    key = ssh_mod.detect_ssh_key(ssh_mod.crc_machines_dir(env))
    if key is None:
        return None
    return NodeAccess(destination=ssh_mod.CRC_SSH_USER, port=ssh_mod.CRC_SSH_PORT, key=key)


def for_context(ctx: Any) -> Optional[NodeAccess]:
    """The node for this run's backend, or None when it cannot be reached by SSH."""
    return crc_node(ctx.env)


__all__ = ["NodeAccess", "crc_node", "for_context"]
