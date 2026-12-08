# Testing the MCP against a throwaway nested Proxmox cluster

Most of this server's tools change things: guests, snapshots, backups, ZFS pools, LVM, disks, shell commands. Testing them against the cluster you run is not an
option, and a single-node lab cannot exercise the multi-node paths (cluster storage, `nodes` lists, clone across nodes). This guide builds a **three-node Proxmox VE
cluster inside virtual machines**, on a network with no route out, and drives every tool set against it. It is what found the bugs fixed in the changelog entries
for task UPIDs, `init_gpt`, and `PROXMOX_MCP_STATE_DIR`.

All addresses below are placeholders (`192.0.2.0/24`, RFC 5737). Substitute your own.

## What you need
- One physical Proxmox host with nested virtualization on (`cat /sys/module/kvm_amd/parameters/nested` or `kvm_intel`: `1` or `Y`), about 12 GiB RAM and 150 GiB
  disk free for three small nodes (2 vCPU, 4 GiB RAM each).
- A network the test nodes share that **has no route to anything else** (an SDN vnet with no uplink, or a bridge with no physical port). This is the safety
  property; see "Isolation".
- A way to give the nodes packages once: an apt cache or mirror reachable over a **temporary** second NIC, removed before cloning. Do not give the nodes a permanent route.

## Isolation (do this first, check it at the end)
1. The test network has no gateway that forwards. If your firewall owns the gateway address, its default for that interface must be deny.
2. The nodes get **no default route** (only the on-link route). Probe from each node after building: `timeout 4 bash -c '</dev/tcp/1.1.1.1/443'` must fail at once.
3. Defence in depth: add a default route on one node by hand, repeat the probes (all must still fail at the firewall), then remove the route.
4. The MCP container sits on the same network. The one thing that crosses the boundary is the MCP port, from the one caller you name, through one narrow rule.

## Build
1. **Base VM.** Debian 13 generic-cloud image, BIOS boot, 2 vCPU, 4 GiB, a 32 GiB system disk, cloud-init for the SSH key. Install `proxmox-default-kernel`, reboot,
   then `proxmox-ve postfix open-iscsi chrony` from the `pve-no-subscription` repository (`trixie`). Add three blank 8 GiB data disks.
2. **Things that bite** (each cost time once):
   - `grub-pc` asks for an install device on a BIOS cloud image; preset it (`debconf-set-selections`) to the system disk.
   - cloud-init rewrites `/etc/hosts` and the network on every boot; Proxmox needs a stable hostname-to-address line. Disable cloud-init's network and hosts
     management and write the identity yourself.
   - Give each clone a **fixed MAC** and a netplan file that matches by MAC; cloud-init does not re-render the network for a cloned MAC.
   - `ifupdown2` needs `/run/network` to exist; Proxmox's network parser ignores a hand-written `vmbr0`, so create bridges through the node network API.
   - Regenerate SSH host keys per clone **before** sshd starts (`Before=ssh.service`); regenerate `/etc/machine-id`.
   - sshd's `PerSourcePenalties` blocks rapid reconnects ("Not allowed at this time"); wait instead of retrying.
   - `pvecm updatecerts` can race the cluster filesystem at boot; retry it from a unit with `Restart=on-failure`.
   - `pvecm add --use_ssh` needs the joiner's root key authorized on the first node; generate keys inside the nodes and let them die with the cluster.
3. **Clone and join.** Full-clone the base three times, set addresses, `pvecm create` on the first node, `pvecm add <first> --use_ssh` on the others. Expect
   `Quorate: Yes`, three nodes.
4. **Storage for the tests.** Per node: a ZFS pool on one data disk, an LVM-thin pool on another, an ext4 directory (content `backup,vztmpl,iso`) on the third.
   Register them cluster-wide (`pvesm add ... --nodes ...`). Copy a container template onto one node from a local file; the test net cannot download.
5. Snapshot the base VM so you can rebuild in minutes.

## The MCP container
A small Debian container (1 core, 512 MiB) on the test network, with the server installed into a venv, `PROXMOX_MCP_TRANSPORT=http`, and these created **inside
the container** so they never exist anywhere else and die with it:
- an API token on the test cluster (`pveum user token add root@pam mcp --privsep 0`), put in a 0600 env file;
- an SSH key for the SSH-backed tools, public half added to root on the nodes;
- the HTTP bearer key (`openssl rand -hex 32`, 0600).

Settings that matter (all in the env file):
- `PROXMOX_VERIFY_SSL=false` is acceptable here (self-signed test certificates).
- `PROXMOX_SSH_KNOWN_HOSTS` must name a file that **exists**: `ssh-keyscan -t ed25519 <nodes> > file`. If it does not, every SSH-backed tool fails with
  `No such file`.
- `PROXMOX_MCP_STATE_DIR` must point at a writable directory (for a systemd unit with `StateDirectory=pve-mcp`, use `/var/lib/pve-mcp`). Without it a pip install
  writes the exec audit logs into `site-packages`; if that is read-only the audit is dropped silently.
- Start with `PROXMOX_MCP_TOOLSETS=read`, and widen one set at a time (`read,inspect,guests`, then `backup`, `storage`, `exec`).

If you run the service under systemd with `ProtectSystem=strict`, add `PrivateTmp=true` (Python needs a temp dir) and the state directory to `ReadWritePaths`.

## Test matrix
Drive it directly first (a short script that does `initialize`, `notifications/initialized`, then `tools/call` over the HTTP endpoint, with the bearer key read
in-process and never printed). Check every result **on the nodes**, not only in the tool's reply.

| Set | Calls | Expect |
|---|---|---|
| read | all 24, with a node, a pool, and a real UPID | data matches `pvesh`; an empty cluster returns clean empties |
| inspect | `host_read_exec` (`zpool status -x`, then `zpool destroy`), `ct_log_tail`, `vm_read_file`, `audit_verify` | the destroy is **refused** by the allow-list |
| guests | create container and VM, power, snapshot (container needs `vm_type=lxc`), clone, resize (CPU/memory only), `move_disk` between storages, `ct_service_action` | each confirmed with `qm`/`pct` |
| backup | `create_backup`, `restore_backup` (dry run; onto an existing VMID without `force`; to a new VMID), `cleanup_vzdump_snapshots` dry run | existing VMID refused; restore appears as a new guest |
| storage | ZFS dataset create/destroy, property set/get, snapshot, bulk destroy (dry run, then a pattern wider than `max_delete`), `zfs_send` to a file, scrub; `disk_prepare` wipe and `init_gpt`; `lvm_manage`; `zfs_pool_manage`; `storage_config` add/remove | the over-wide pattern is **refused**; pool/VG create also register storage |
| exec | `host_exec`, `lxc_exec`, `vm_exec` (needs `vm_ssh_hosts.json` in the state dir), a destructive pattern (`reboot`, `rm -rf`) | refused without `i_understand_data_loss`; `audit_verify` reports the chains intact |

Every write must be **refused without `confirm=true`**; test that for each tool, not once.

Spare disks for the disk, LVM and pool tools can be hot-added to a node VM and removed afterwards.

## Driving it with a small local model
A local agent is a good way to check that the tool descriptions are usable, and a good way to learn what can go wrong:
- Give it **one write per message**, say "call each tool once, never retry a write", and ask for one short line per step. A five-step message made one model loop.
- **A CLI timeout does not cancel the agent's turn.** The gateway kept running the session after the client gave up; in the run that taught us this, the agent
  cloned a VM every 30 seconds until the pool was full. Know how to stop the MCP service and restart the gateway before you hand over a write set.
- Keep write sets off for agents you do not need them for; give the agent only the `read` set by default.

## Cleanup
Remove the test guests, the MCP container, the cluster VMs and their disks, the firewall rule, the gateway entry and any temporary route. Nothing in the test
cluster is worth keeping: rebuild from the base snapshot.
