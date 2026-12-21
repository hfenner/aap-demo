# ADR-058: Existing MicroShift Host Backend

**Status**: Proposed

**Date**: 2026-12-21

**Authors**: Holden Fenner

## Context

aap-demo deploys AAP onto MicroShift, but only onto the MicroShift that OpenShift Local (CRC)
runs in a VM on the same machine. [ADR-003](003-infrastructure-backend-selection.md) chose CRC
as the default and designed the infrastructure layer so other backends could be added; none has
been. `core.infra`'s schema enum is `[crc]`, and `src/aap_demo/infra/__init__.py` notes that the
ABC + registry dispatch was deferred "for when a second backend exists".

A MicroShift host that already exists is a common place to want AAP:

- a RHEL VM or server with MicroShift installed from the `rhocp` repositories;
- a machine with more memory than a laptop CRC VM, or an x86 host reached from an arm64 laptop;
- a host shared over a VPN or tailnet, so several people use one AAP.

ADR-003 says a lab cluster works by pointing `KUBECONFIG` at it. For MicroShift that is not
true today. A deploy from a macOS laptop to a RHEL 9.8 / MicroShift 4.22 host over a tailnet
stopped at each CRC assumption in turn:

| Step | What happened | Why |
|------|---------------|-----|
| Cluster state | Tried to start the local CRC VM | `ensure_cluster_running` asks `crc status` |
| Version check | Rejected the cluster as 4.13 | Version came from the local CRC, not the cluster |
| Catalog | `no operators found in channel stable-2.7` | CatalogSource built from the same wrong version |
| CRI-O pull secret, signature policy | SSH to `core@127.0.0.1:2222` | Node access hard-coded to the CRC VM |
| CoreDNS | Read the CRC VM's `/etc/resolv.conf` | Same |
| Every command | `Kubeconfig points at a remote cluster` | The guard trusts only CRC's API hosts, so the user must set `AAP_DEMO_ALLOW_REMOTE_KUBECONFIG=true` |

With those steps bypassed by hand, AAP 2.7 installed and ran on the host, so the deploy logic
itself (OLM from packaged manifests per [ADR-049](049-olm-from-packaged-manifests.md), NFS
storage, SCCs, the AAP CR) does not depend on CRC.

Two of the blockers are already fixed:

- Version decisions read the connected cluster first: MicroShift's
  `kube-public/microshift-version` ConfigMap, then OpenShift's `clusterversion`, then
  `crc status` (`infra/cluster_version.py`).
- Every step that runs a command on the node goes through `exec/node.py`'s `NodeAccess`
  (destination, port, key), chosen in one place, `node.for_context(ctx)`.

Constraints:

- aap-demo does not own the host. People keep other workloads, accounts and data on it. Nothing
  aap-demo does may destroy MicroShift's data or change the host's operating system configuration
  beyond what a deploy needs, and that much already happens on CRC.
- The host is reached over SSH as an ordinary user with passwordless `sudo`. That may be a key
  file, an SSH agent or Tailscale SSH, which needs no key at all.
- The CRC path must not change.

## Decision

Add a second infrastructure backend, `microshift`, for a host that already runs MicroShift.
aap-demo connects to it, prepares it for AAP and deploys. It does not install, remove or
upgrade MicroShift.

### Configuration

`core.infra` gains `microshift`. A new `microshift` section names the host:

```yaml
core:
  infra: microshift
microshift:
  host: microshift-rhel98.example.ts.net   # required: SSH host name or address
  user: admin                              # default: the current user name
  port: 22                                 # default: 22
  ssh_key: ~/.ssh/id_ed25519               # optional; default: ssh's own config and agent
  api: https://microshift-rhel98.example.ts.net:6443   # optional; default: https://<host>:6443
```

Each key has the usual schema metadata: an environment variable (`AAP_DEMO_MICROSHIFT_HOST` and
so on), `aap-demo config set`, and a GUI field. `INFRA=microshift` selects the backend for one
command.

### Backend interface

Add the dispatch that `infra/__init__.py` deferred: `infra/base.py` defines a `Backend`
protocol and `infra/registry.py` returns the backend for `ctx`. CRC's implementation wraps the
existing `infra/crc.py`, `cluster/runtime.py` and `cluster/bootstrap.py` functions unchanged.

| Operation | `crc` | `microshift` |
|-----------|-------|--------------|
| `state()` | `crc status` | `systemctl is-active microshift` over SSH |
| `node()` | `core@127.0.0.1:2222`, CRC key | `user@host:port`, configured key or ssh defaults |
| `fetch_kubeconfig()` | `/var/lib/microshift/resources/kubeadmin/kubeconfig` on the VM | `/var/lib/microshift/resources/kubeadmin/<name>/kubeconfig`, where `<name>` is the host name of `microshift.api`; MicroShift writes one for each `apiServer.subjectAltNames` entry |
| `create` | Create the CRC VM, then post-setup | Check the host, then post-setup |
| `start` / `stop` | `crc start` / `crc stop` | `systemctl start` / `stop microshift`, after a confirmation for `stop` |
| `destroy` | `crc delete` | Remove what aap-demo installed; never MicroShift or its data |

`node.for_context(ctx)` and the cluster-state branch of `deploy` ask the registry instead of
calling CRC directly.

### Lifecycle on an existing host

- **`create`** checks the host and fails with a specific message when something is missing:
  SSH reachable, passwordless `sudo`, `microshift` installed and active, MicroShift version at
  least the profile minimum, and a kubeconfig whose API name matches `microshift.api`. It then
  runs the same post-setup CRC gets that applies to a host: the CRI-O pull secret, NFS and the
  `nfs-local-rwx` StorageClass, metrics, and the catalog signature policy
  ([ADR-020](020-full-openshift-support.md) §7). It skips the steps that only exist because of
  the CRC VM: VM sizing, growing the root volume, setting a nip.io `baseDomain`, the
  `/etc/resolv.conf` rewrite, and the podman remote connection.
- **`deploy`** on a stopped host starts MicroShift. On a host without MicroShift it stops with
  the `create` checks' message; it never tries to install it.
- **`destroy`** removes AAP (the instance, its OLM subscription and the AAP namespace, as
  `aap-demo clean` does), the `nfs-local-rwx` StorageClass and its `nfs-storage` namespace, and
  the local kubeconfig. Cluster-wide OLM stays, because other operators on the host may use it.
  `destroy` never runs `microshift-cleanup-data`, removes packages, or deletes LVMS volumes it
  did not create. Wiping the host is the owner's job.
- **`ssh`** opens a shell on the host as the configured user.

### Routes and DNS

The route domain comes from the host's `dns.baseDomain` in `/etc/microshift/config.yaml` (and
`config.d/`), which `coredns._detect_route_domain` already reads. aap-demo does not set it. The
owner provides DNS for `*.apps.<baseDomain>`, for example a wildcard record on the LAN or a
split-DNS zone on a tailnet. The nip.io CoreDNS rewrite ([ADR-007](007-coredns-route-resolution.md))
runs only when the base domain is a nip.io name.

`diagnose` adds one check for this backend: it warns when the node's `/etc/resolv.conf` has a
`search` domain that resolves over mDNS, such as `local`. With `ndots:5`, every in-cluster lookup
first tries that domain and waits for it to time out. On the test host this made service lookups
take 6 to 40 seconds and failed the gateway's "Merge service data" step.

### Ingress CA trust

Unchanged from [ADR-015](015-ingress-ca-user-store-trust.md): the CA comes from the
`router-certs-default` secret in `openshift-ingress`, or else `/var/lib/microshift/certs/ingress-ca/ca.crt` through `NodeAccess`.

### SSH to a host aap-demo does not own

The CRC VM is on 127.0.0.1 and is recreated with new host keys, so CRC SSH uses
`StrictHostKeyChecking=no` and `UserKnownHostsFile=/dev/null`. A remote host must not: for
`microshift`, SSH uses the user's `known_hosts` with `StrictHostKeyChecking=accept-new`. When
`ssh_key` is unset, aap-demo passes no `-i` and no `IdentitiesOnly`, so `~/.ssh/config`, the
SSH agent and Tailscale SSH work as they do for `ssh` itself. `BatchMode=yes` stays: a password
or passphrase prompt fails the step with a clear message instead of hanging.

### Remote-kubeconfig guard

`preflight` refuses to act on an API server that is not local unless
`AAP_DEMO_ALLOW_REMOTE_KUBECONFIG` is set. With `core.infra: microshift`, the API server of
the configured host (`microshift.api`) counts as the backend's own and passes without the
override. Any other server is still refused.

## Consequences

### Positive

- AAP runs on a MicroShift host that is bigger, always on, or shared, with the same commands as
  CRC.
- An x86 host serves arm64 laptops without the image-profile workarounds CRC on arm64 needs.
- `aap-demo` no longer needs environment overrides or monkeypatching to reach such a host.
- The backend interface makes the next backend (MINC, below) a smaller change.

### Negative

- A second backend to test. Its integration tests need a real MicroShift host, which CI does not
  have; unit tests cover the command lines with `FakeRunner`.
- The host's prerequisites (MicroShift installed and subscribed, DNS for the base domain,
  passwordless `sudo`) are the user's to set up and only checked, not fixed.
- `destroy` leaves MicroShift and its data in place, which may surprise someone who expects a
  clean host afterwards.
- The catalog signature-policy relaxation (ADR-020 §7) now changes a host the user keeps.
  It is scoped to `registry.redhat.io` as before, and `create` says so when it applies it.

### Neutral

- `core.infra` still defaults to `crc`. CRC users see no change.
- The deploy itself (OLM, CatalogSource, Subscription, AAP CR, add-ons) is the same code on
  both backends.
- A full OpenShift cluster is still out of scope ([ADR-020](020-full-openshift-support.md) was
  declined).

## Alternatives Considered

### Keep using `KUBECONFIG` with the remote override

Point `KUBECONFIG` at the host, set `AAP_DEMO_ALLOW_REMOTE_KUBECONFIG=true`, and teach each
CRC-only step to skip itself when the API is remote.

**Why not chosen**: the steps that SSH to the node (CRI-O pull secret, signature policy, NFS
prerequisites, ingress CA fallback, `ssh`) are needed on a MicroShift host too, and a kubeconfig
does not say how to reach the node. The override also disables the guard that protects users from
deploying to a cluster they did not mean to.

### Install MicroShift on the host from `create`

Have `create` register the host, enable the `rhocp` and `fast-datapath` repositories, install
MicroShift and LVMS, and configure the base domain.

**Why not chosen**: it needs Red Hat subscription credentials, changes the host's package
configuration, and depends on RHEL version and storage layout (an LVM volume group for LVMS).
That is provisioning, not demo setup, and it would leave aap-demo responsible for hosts it cannot
safely undo. It can be revisited as its own decision.

### MINC (MicroShift in a Podman container)

[ADR-003](003-infrastructure-backend-selection.md) lists MINC as a planned Linux backend.

**Why not chosen here**: MINC creates and removes the cluster, so its lifecycle is closer to CRC
than to an existing host, and its node is reached with `podman exec` rather than SSH. It remains
a separate decision. The `Backend` protocol here is meant to hold it; `NodeAccess` will need a
transport other than SSH when it lands.

### A generic "remote Kubernetes" backend

Support any Kubernetes or OpenShift cluster through the kubeconfig alone.

**Why not chosen**: AAP on aap-demo needs Routes, SCCs and MicroShift's LVMS layout, and node
access for CRI-O. A generic backend would either fail on most clusters or have to probe for every
capability. MicroShift on RHEL is the concrete case, and the one tested.

## References

- [ADR-003: Infrastructure Backend Selection](003-infrastructure-backend-selection.md): the
  backend abstraction this fills in; MINC status
- [ADR-007: CoreDNS Route Resolution](007-coredns-route-resolution.md): nip.io rewrite, now
  conditional on the base domain
- [ADR-009: AAP Operator OLM Deployment](009-aap-operator-olm-deployment.md) and
  [ADR-049: OLM from Packaged Manifests](049-olm-from-packaged-manifests.md): deploy path shared
  by both backends
- [ADR-015: Ingress CA User-Store Trust](015-ingress-ca-user-store-trust.md)
- [ADR-020: Full OpenShift Support](020-full-openshift-support.md): catalog signature policy (§7)
- `src/aap_demo/infra/cluster_version.py`, `src/aap_demo/exec/node.py`: the version and
  node-access changes this builds on
- [Red Hat build of MicroShift: Configuring](https://docs.redhat.com/en/documentation/red_hat_build_of_microshift/4.22/html/configuring/index):
  `config.yaml`, `dns.baseDomain`, `apiServer.subjectAltNames` and per-name kubeconfigs
