"""An existing MicroShift host as the cluster (``core.infra: microshift``, ADR-058).

aap-demo reaches the host over SSH as a user with passwordless sudo, starts and
stops the ``microshift`` service, and reads the admin kubeconfig MicroShift
writes for the API name it is reached by. It never installs, removes or wipes
MicroShift: the host belongs to its owner.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, FrozenSet, List, Optional
from urllib.parse import urlsplit

from aap_demo.core import prompts
from aap_demo.core.errors import AapDemoError, ClusterUnreachableError, ConfigError
from aap_demo.exec.node import NodeAccess
from aap_demo.infra.base import STATE_NOT_CREATED, STATE_RUNNING, STATE_STOPPED, STATE_UNKNOWN

SERVICE = "microshift"
#: MicroShift writes ``<dir>/<name>/kubeconfig`` for each API name it serves.
KUBEADMIN_DIR = "/var/lib/microshift/resources/kubeadmin"
DEFAULT_API_PORT = 6443
#: Per stage of ``microshift healthcheck``; the command's own default.
HEALTHCHECK_TIMEOUT = "300s"
#: Outer limit for the whole healthcheck run over SSH.
HEALTHCHECK_RUN_SECONDS = 1200
STATE_PROBE_SECONDS = 20
STOP_CONFIRM_SECONDS = 10
CONFIG_HINT = (
    "Name the host first:\n"
    "  aap-demo config set core.infra microshift\n"
    "  aap-demo config set microshift.host <ssh host>"
)


@dataclass(frozen=True)
class HostSettings:
    host: str
    user: str
    port: int
    ssh_key: Optional[Path]
    api: str

    @property
    def api_url(self) -> str:
        return self.api or f"https://{self.host}:{DEFAULT_API_PORT}"

    @property
    def api_host(self) -> str:
        url = self.api_url if "://" in self.api_url else f"https://{self.api_url}"
        return (urlsplit(url).hostname or "").lower()

    @property
    def destination(self) -> str:
        return f"{self.user}@{self.host}" if self.user else self.host

    @property
    def kubeconfig_path(self) -> str:
        return f"{KUBEADMIN_DIR}/{self.api_host}/kubeconfig"


def settings(ctx: Any) -> HostSettings:
    """The ``microshift`` config section. A missing host is a configuration error."""
    host = str(ctx.config.get("microshift.host") or "").strip()
    if not host:
        raise ConfigError("No MicroShift host is configured", hint=CONFIG_HINT)
    key_text = str(ctx.config.get("microshift.ssh_key") or "").strip()
    key = Path(key_text).expanduser() if key_text else None
    return HostSettings(
        host=host,
        user=str(ctx.config.get("microshift.user") or "").strip(),
        port=int(ctx.config.get("microshift.port") or 22),
        ssh_key=key,
        api=str(ctx.config.get("microshift.api") or "").strip(),
    )


class MicroShiftHost:
    name = "microshift"
    label = "MicroShift host"
    owns_cluster = False

    def node(self, ctx: Any) -> NodeAccess:
        s = settings(ctx)
        return NodeAccess(
            destination=s.destination,
            port=s.port,
            key=s.ssh_key,
            verify_host_key=True,
            kubeconfig_path=s.kubeconfig_path,
        )

    def state(self, ctx: Any) -> str:
        """``systemctl show`` on the host. An unreachable host is ``unknown``."""
        try:
            result = self.node(ctx).run(
                ctx.runner,
                "systemctl",
                "show",
                "-p",
                "LoadState",
                "-p",
                "ActiveState",
                SERVICE,
                sudo=False,
                connect_timeout=5,
                timeout=STATE_PROBE_SECONDS,
            )
        except AapDemoError:
            return STATE_UNKNOWN
        if not result.ok:
            return STATE_UNKNOWN
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if fields.get("LoadState") == "not-found":
            return STATE_NOT_CREATED
        if fields.get("ActiveState") == "active":
            return STATE_RUNNING
        if fields.get("ActiveState"):
            return STATE_STOPPED
        return STATE_UNKNOWN

    def start(self, ctx: Any) -> None:
        s = settings(ctx)
        node = self.node(ctx)
        ctx.console.step(f"Starting MicroShift on {s.host}")
        started = node.run(ctx.runner, "systemctl", "start", SERVICE, timeout=300)
        if not started.ok:
            raise ClusterUnreachableError(
                f"Could not start MicroShift on {s.host}",
                hint=_detail(started) + f"Check on the host: journalctl -u {SERVICE}",
            )
        self.wait_healthy(ctx)
        ctx.console.success(f"MicroShift is running on {s.host}")

    def wait_healthy(self, ctx: Any) -> None:
        """``microshift healthcheck``: the service and its core workloads are ready."""
        ctx.console.progress("Waiting for MicroShift and its core workloads")
        checked = self.node(ctx).run(
            ctx.runner,
            "microshift",
            "healthcheck",
            "--timeout",
            HEALTHCHECK_TIMEOUT,
            timeout=HEALTHCHECK_RUN_SECONDS,
        )
        if not checked.ok:
            raise ClusterUnreachableError(
                "MicroShift did not become healthy",
                hint=_detail(checked) + f"Check on the host: journalctl -u {SERVICE}",
            )

    def stop(self, ctx: Any, *, sleep: Callable[[float], None] = time.sleep) -> None:
        """Stop the service and the pods it started.

        Pods keep running when only ``microshift`` stops, so ``kubepods.slice``
        is stopped too, as the MicroShift documentation describes.
        """
        s = settings(ctx)
        ctx.console.out("")
        ctx.console.out(f"This stops MicroShift and every pod on {s.host}, not only AAP.")
        if not ctx.quiet and not ctx.assume_yes:
            prompts.timed_continue(ctx.console, seconds=STOP_CONFIRM_SECONDS, wait=sleep)
        node = self.node(ctx)
        ctx.console.step(f"Stopping MicroShift on {s.host}")
        stopped = node.run(ctx.runner, "systemctl", "stop", SERVICE, timeout=300)
        if not stopped.ok:
            raise AapDemoError(f"Could not stop MicroShift on {s.host}", hint=_detail(stopped))
        node.run(ctx.runner, "systemctl", "stop", "kubepods.slice", timeout=300)
        ctx.console.success(f"MicroShift stopped on {s.host}")
        ctx.console.out("To restart: aap-demo start")

    def api_hosts(self, ctx: Any) -> FrozenSet[str]:
        try:
            host = settings(ctx).api_host
        except ConfigError:
            return frozenset()
        return frozenset({host}) if host else frozenset()

    def check(self, ctx: Any) -> List[str]:
        """What stops this host from serving aap-demo; empty when nothing does.

        Each entry is one problem with what to do about it. Later checks need
        the earlier ones, so the list stops at the first problem that blocks
        the rest.
        """
        s = settings(ctx)
        node = self.node(ctx)
        reached = node.run(ctx.runner, "true", sudo=False, connect_timeout=10, timeout=30)
        if not reached.ok:
            return [
                f"Cannot reach {s.destination} over SSH on port {s.port}.\n"
                + _detail(reached)
                + f"  Test: ssh -p {s.port} {s.destination} true"
            ]
        sudo = node.run(ctx.runner, "sudo", "-n", "true", sudo=False, timeout=30)
        if not sudo.ok:
            return [f"{s.destination} needs passwordless sudo for aap-demo's host steps."]
        state = self.state(ctx)
        if state == STATE_NOT_CREATED:
            return [
                f"MicroShift is not installed on {s.host}. aap-demo does not install it;"
                " see the Red Hat build of MicroShift installation guide."
            ]
        problems: List[str] = []
        listed = node.run(ctx.runner, "test", "-s", s.kubeconfig_path, timeout=30)
        if not listed.ok:
            names = node.run(ctx.runner, "ls", "-1", KUBEADMIN_DIR, timeout=30)
            served = (
                ", ".join(n for n in names.stdout.split() if n != "kubeconfig") or "(none found)"
            )
            problems.append(
                f"MicroShift has no kubeconfig for the API name '{s.api_host}'.\n"
                f"  Names it serves: {served}\n"
                "  Set microshift.api to one of them, or add the name to\n"
                "  apiServer.subjectAltNames in /etc/microshift/config.yaml and restart MicroShift."
            )
        return problems


def _detail(result: Any) -> str:
    text = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
    return f"  {text.splitlines()[-1]}\n" if text else ""


__all__ = ["HostSettings", "MicroShiftHost", "settings"]
