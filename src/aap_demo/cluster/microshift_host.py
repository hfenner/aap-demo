"""create, deploy's cluster check, and destroy on an existing MicroShift host (ADR-058).

The host is the owner's. ``create`` checks it and adds what AAP needs on top of
MicroShift; ``destroy`` removes that again and leaves MicroShift, its data and
the host's packages alone.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from aap_demo.core import prompts
from aap_demo.core.context import AppContext
from aap_demo.core.errors import AapDemoError, ClusterUnreachableError
from aap_demo.core.paths import display_path
from aap_demo.infra import base
from aap_demo.infra.microshift import MicroShiftHost, settings

DESTROY_CONFIRM_SECONDS = 10
NFS_NAMESPACE = "nfs-storage"
NFS_STORAGE_CLASS = "nfs-local-rwx"
#: Kernel limits create sets on the CRC VM too. ``sysctl -w`` does not persist.
INOTIFY_LIMITS = (
    "fs.inotify.max_user_watches=2099999999",
    "fs.inotify.max_user_instances=2099999999",
    "fs.inotify.max_queued_events=2099999999",
)


def require_ready(ctx: AppContext, host: MicroShiftHost) -> None:
    """Raise with every problem ``check`` finds, so one run shows them all."""
    problems = host.check(ctx)
    if problems:
        raise ClusterUnreachableError(
            f"The MicroShift host {settings(ctx).host} is not ready for aap-demo",
            hint="\n".join(problems),
        )


def ensure_running(ctx: AppContext) -> str:
    """deploy's opening cluster check. Returns the state found before any work."""
    host = MicroShiftHost()
    state = host.state(ctx)
    if state == base.STATE_RUNNING:
        return state
    if state == base.STATE_STOPPED:
        ctx.console.out("MicroShift is stopped on the host. Starting...")
        host.start(ctx)
        return state
    require_ready(ctx, host)
    # check() found nothing wrong, yet the state probe failed: report that.
    raise ClusterUnreachableError(
        f"Could not read MicroShift's state on {settings(ctx).host}",
        hint="Run: aap-demo diagnose",
    )


def sync_kubeconfig(ctx: AppContext, host: MicroShiftHost) -> Path:
    from aap_demo.cluster import kubeconfig as kubeconfig_mod

    ctx.console.step("Configuring kubeconfig")
    path = kubeconfig_mod.sync_local_context(ctx, host.node(ctx))
    home = Path(ctx.env.get("HOME") or Path.home())
    ctx.console.checkpoint(f"Kubeconfig saved to {display_path(ctx.kubeconfig, home)}")
    return path


def create(ctx: AppContext, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Prepare an existing MicroShift host for AAP. Nothing is installed on the OS."""
    from aap_demo.cluster import bootstrap, coredns, ingress_ca
    from aap_demo.cluster import pull_secret as pull_secret_mod

    host = MicroShiftHost()
    s = settings(ctx)
    ctx.console.step(f"Checking the MicroShift host {s.host}")
    require_ready(ctx, host)
    if host.state(ctx) != base.STATE_RUNNING:
        host.start(ctx)
    ctx.console.checkpoint(f"MicroShift is running on {s.host}")

    node = host.node(ctx)
    secret = pull_secret_mod.discover(ctx)
    if secret is not None:
        bootstrap.ensure_crio_pull_secret(ctx, node, secret)
    else:
        ctx.console.note(
            "No local pull secret found; using the one MicroShift's CRI-O already has."
        )

    sync_kubeconfig(ctx, host)
    bootstrap._wait_for_node(ctx, sleep=sleep)
    bootstrap._install_metrics(ctx, sleep=sleep)
    bootstrap.install_nfs(ctx)
    coredns.configure(ctx, sleep=sleep)

    ctx.console.step("Setting inotify limits")
    node.run(ctx.runner, "sysctl", "-w", *INOTIFY_LIMITS, sudo=True)
    ctx.console.checkpoint("inotify limits configured")

    ingress_ca.trust_step(ctx)
    ctx.console.finish_checklist()
    ctx.console.next_steps(
        (
            ("aap-demo deploy", "Deploy AAP 2.7"),
            ("aap-demo status", "Show cluster and AAP status"),
            ("aap-demo ssh", f"Open a shell on {s.host}"),
        )
    )


def destroy(
    ctx: AppContext, *, reset: bool = False, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Remove what aap-demo added to the host. MicroShift and its data stay."""
    from aap_demo.cluster import aap as aap_mod
    from aap_demo.exec import kubectl

    s = settings(ctx)
    ns = ctx.namespace
    ctx.console.out("")
    ctx.console.out(f"This removes what aap-demo installed on {s.host}:")
    ctx.console.out(f"  • AAP and everything in the namespace '{ns}'")
    ctx.console.out(
        f"  • The {NFS_STORAGE_CLASS} StorageClass and its NFS server ({NFS_NAMESPACE})"
    )
    ctx.console.out(f"  • The local kubeconfig {display_path(ctx.paths.kubeconfig, _home(ctx))}")
    ctx.console.out("")
    ctx.console.out("MicroShift, its data, OLM and the host's packages are left in place.")
    ctx.console.out("")
    if not ctx.quiet and not ctx.assume_yes:
        prompts.timed_continue(ctx.console, seconds=DESTROY_CONFIRM_SECONDS, wait=sleep)

    ctx.console.tasks(["Removing AAP", "Removing NFS storage", "Removing the kubeconfig"])
    ctx.console.step("Removing AAP")
    if kubectl.exists(ctx.runner, "namespace", ns):
        aap_mod.teardown(ctx, namespace=ns)
    else:
        ctx.console.progress(f"Namespace {ns} not found")

    ctx.console.step("Removing NFS storage")
    ctx.runner.run(["kubectl", "delete", "storageclass", NFS_STORAGE_CLASS, "--ignore-not-found"])
    deleted = ctx.runner.run(
        ["kubectl", "delete", "namespace", NFS_NAMESPACE, "--ignore-not-found", "--timeout=300s"]
    )
    if not deleted.ok:
        raise AapDemoError(
            f"Could not delete the namespace {NFS_NAMESPACE}",
            hint=(deleted.stderr or "").strip() or None,
        )

    ctx.console.step("Removing the kubeconfig")
    if ctx.paths.kubeconfig.exists():
        ctx.paths.kubeconfig.unlink()

    from aap_demo.cluster import bootstrap

    bootstrap._forget_old_cluster(ctx)
    if reset and ctx.paths.config_file.exists():
        ctx.paths.config_file.unlink()
        ctx.console.progress("Removed the aap-demo configuration")
    ctx.console.success(f"Removed aap-demo from {s.host}")


def _home(ctx: Any) -> Path:
    return Path(ctx.env.get("HOME") or Path.home())


__all__ = ["create", "destroy", "ensure_running", "require_ready", "sync_kubeconfig"]
