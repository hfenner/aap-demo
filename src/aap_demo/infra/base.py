"""What every infrastructure backend provides (ADR-058).

A backend is where the cluster runs and how aap-demo reaches it: the
OpenShift Local VM on this machine (``crc``) or a host that already runs
MicroShift (``microshift``). Deploy logic above this layer (OLM, storage, the
AAP CR, add-ons) is the same for both.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, FrozenSet, Optional, Protocol

if TYPE_CHECKING:
    from aap_demo.exec.node import NodeAccess

#: Cluster states every backend reports. The values match ``infra/crc.py``'s.
STATE_RUNNING = "running"
STATE_STOPPED = "stopped"
STATE_NOT_CREATED = "not_created"
STATE_UNKNOWN = "unknown"


class Backend(Protocol):
    #: ``core.infra`` value.
    name: str
    #: How messages name the cluster, e.g. "OpenShift Local (CRC)".
    label: str
    #: True when aap-demo created the cluster and may delete it.
    owns_cluster: bool

    def node(self, ctx: Any) -> Optional["NodeAccess"]:
        """SSH access to the cluster node, or None when it cannot be reached."""

    def state(self, ctx: Any) -> str:
        """One of the ``STATE_*`` values."""

    def start(self, ctx: Any) -> None:
        """Start the cluster and wait until it is ready."""

    def stop(self, ctx: Any) -> None:
        """Stop the cluster."""

    def api_hosts(self, ctx: Any) -> FrozenSet[str]:
        """API host names that belong to this backend's own cluster.

        The remote-kubeconfig guard accepts these without the override.
        """


__all__ = [
    "STATE_NOT_CREATED",
    "STATE_RUNNING",
    "STATE_STOPPED",
    "STATE_UNKNOWN",
    "Backend",
]
