---
type: Guide
title: Use an existing MicroShift host
description: Deploy AAP to a RHEL machine that already runs MicroShift, instead of an OpenShift Local VM.
tags: [microshift, infra, remote, ssh]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Use an existing MicroShift host

aap-demo normally runs AAP in an OpenShift Local (CRC) virtual machine on your computer. It can
instead use a machine that already runs MicroShift: a RHEL server or VM in a lab, on your network,
or on a VPN. The design is in [ADR-058](../adr/058-existing-microshift-host-backend.md).

aap-demo does not install MicroShift and never removes it. The host stays yours.

## What the host needs

- **MicroShift 4.22 or newer**, installed and enabled. Follow the
  [Red Hat build of MicroShift installation guide](https://docs.redhat.com/en/documentation/red_hat_build_of_microshift/).
- **SSH access** from your computer, as a user with passwordless `sudo`. A key file, your SSH
  agent and Tailscale SSH all work.
- **An API name your computer can reach**, listed in `apiServer.subjectAltNames` in
  `/etc/microshift/config.yaml`. MicroShift writes a kubeconfig for each name there, and aap-demo
  uses the one for this name.
- **DNS for the routes.** AAP's routes are `*.apps.<baseDomain>`, from `dns.baseDomain` in the
  same file. Point that wildcard at the host, for example with a wildcard record on your network
  or a split-DNS zone on your VPN.
- **A host name outside `.local`.** If the host's DNS search list includes `local`, every name a
  pod looks up is tried there first and waits for it to time out. `aap-demo diagnose` warns
  about it.

For example, a host reached at `lab.example.net`:

```yaml
# /etc/microshift/config.yaml
dns:
  baseDomain: microshift.example.net
apiServer:
  subjectAltNames:
    - lab.example.net
```

## Point aap-demo at the host

```bash
aap-demo config set core.infra microshift
aap-demo config set microshift.host lab.example.net
aap-demo config set microshift.user admin        # optional: your ssh config's user otherwise
```

`microshift.ssh_key` names a key file, and `microshift.port` changes the SSH port. Without a
key, ssh's own configuration and agent decide. `microshift.api` is the API URL when it is not
`https://<host>:6443`. See [Settings](../reference/settings.md#microshift-host) for all of them.

## Prepare the host and deploy

```bash
aap-demo create     # check the host and add storage, metrics and kubeconfig
aap-demo deploy     # install AAP
```

`create` stops with what to fix when the host is not ready: no SSH, no passwordless `sudo`,
MicroShift not installed, or no kubeconfig for the API name. On a ready host it starts MicroShift
if needed, writes the kubeconfig, and installs metrics-server and the `nfs-local-rwx` storage AAP
uses. When there is a pull secret on your computer, `create` also gives it to CRI-O on the host.

The first SSH connection records the host's key in your `known_hosts`. Later connections refuse a
host whose key has changed.

## Day to day

| Command | On a MicroShift host |
| --- | --- |
| `aap-demo status`, `diagnose` | Read the host's state over SSH and the cluster through its API |
| `aap-demo start` | Start the `microshift` service and wait for its health check |
| `aap-demo stop` | Stop MicroShift **and every pod on the host**, after a warning |
| `aap-demo ssh` | Open a shell on the host |
| `aap-demo kubeconfig` | Fetch the kubeconfig again |
| `aap-demo destroy` | Remove AAP, its NFS storage and the local kubeconfig |

`destroy` leaves MicroShift, its data, OLM and the host's packages in place. Other people's work
on the host is not touched.

## Switch back to OpenShift Local

```bash
aap-demo config set core.infra crc
aap-demo kubeconfig
```

Both backends use the same local kubeconfig file, and `aap-demo kubeconfig` writes the CRC one
back.
