"""The backend ``core.infra`` selects (ADR-058)."""

from __future__ import annotations

from typing import Any, FrozenSet, Optional

from aap_demo.exec.node import NodeAccess, crc_node
from aap_demo.infra.base import Backend


class CrcBackend:
    """OpenShift Local: the existing ``infra/crc.py`` and ``cluster/runtime.py`` paths."""

    name = "crc"
    label = "OpenShift Local (CRC)"
    owns_cluster = True

    def node(self, ctx: Any) -> Optional[NodeAccess]:
        return crc_node(ctx.env)

    def state(self, ctx: Any) -> str:
        from aap_demo.infra import crc as infra_crc

        return infra_crc.get_state(ctx.runner)

    def start(self, ctx: Any) -> None:
        from aap_demo.cluster import runtime

        runtime.start(ctx)

    def stop(self, ctx: Any) -> None:
        from aap_demo.cluster import runtime

        runtime.stop(ctx)

    def api_hosts(self, ctx: Any) -> FrozenSet[str]:
        # preflight already knows CRC's API names (api.crc.testing, crc ip, its kubeconfig).
        return frozenset()


def backend(ctx: Any) -> Backend:
    """The backend for this run. Unknown names were rejected by the config schema."""
    if name(ctx) == "microshift":
        from aap_demo.infra.microshift import MicroShiftHost

        return MicroShiftHost()
    return CrcBackend()


def name(ctx: Any) -> str:
    return str(ctx.config.get("core.infra") or "crc")


def is_crc(ctx: Any) -> bool:
    return name(ctx) == "crc"


__all__ = ["CrcBackend", "backend", "is_crc", "name"]
