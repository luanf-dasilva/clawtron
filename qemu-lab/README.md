# QEMU deployment lab

This lab exercises the deployment playbook separately from the advisory ECE 553
reviewer. The reviewer does not launch Ansible, contact VMs, or scan anything.

| VM | Lab address | Purpose | RAM |
| --- | --- | --- | --- |
| controller | 192.168.56.10 | Runs Ansible | 2 GiB |
| target | 192.168.56.20 | DVWA | 2 GiB |
| tester | 192.168.56.30 | METATRON, Ollama, and local model | 10 GiB |

QEMU connects the lab NICs using multicast bound to host loopback. This is
shared with processes on the host, not a security boundary against hostile
local users. In `online` mode, each VM also has QEMU user-mode outbound
network access for setup. Only the controller has an inbound host forwarding
rule, on 127.0.0.1:2222. In `isolated` mode the target and tester have no
Internet NIC; the controller keeps its own NAT connection, but is not configured
as a router. No VM is bridged to the physical LAN. Do not enable routing or
add port forwards to the target. Shut down other software capable of forwarding
traffic before running a scan. METATRON can request additional commands; the
network isolation, not its prompt or the old `run_metatron_lab.sh`, is the
scope control. The controller and host remain within the lab's reach, so only
select 192.168.56.20 as a target and inspect generated actions.

## Prerequisites and preparation

Linux x86-64, QEMU (`qemu-system-x86_64` and `qemu-img`), `xorriso`, OpenSSH,
and about 16 GiB available RAM, plus disk space for the VM images, packages,
and model. KVM access is strongly recommended. Without it the script uses
software emulation, which will be much slower. The tester's model download is
several gigabytes; upstream software and model versions can change.

Supply an Ubuntu 24.04 amd64 **qcow2 cloud image** from the
[official image directory](https://cloud-images.ubuntu.com/noble/current/) and
verify its SHA256 checksum against Ubuntu's published checksum. The actual
backing image path must remain in place as long as the VM disks exist.

```sh
cd /home/lderahdo/security-workspace/clawtron/qemu-lab
./lab.sh prepare "$PWD/images/noble-server-cloudimg-amd64.img"
./lab.sh start online
```

`prepare` generates a lab-only SSH key, cloud-init seeds, and qcow2 overlays in
`state/`. It refuses to overwrite existing VM disks. Back up the key and disks
together. Restrict access to this directory: its private key grants passwordless
sudo inside the VMs. First boot installs Ansible on the controller and Python
and SSH on all three machines. Give cloud-init several minutes to finish.

```sh
./lab.sh sync
ssh -i state/lab_ed25519 -o UserKnownHostsFile=state/known_hosts -p 2222 lab@127.0.0.1
```

On the controller, wait for all three cloud-init runs and accept the two client
SSH host keys when prompted:

```sh
cloud-init status --wait
ssh -i ~/lab-keys/id_ed25519 lab@192.168.56.20 'cloud-init status --wait'
ssh -i ~/lab-keys/id_ed25519 lab@192.168.56.30 'cloud-init status --wait'
cd ~/clawtron
ansible -i inventory.ini all -m ping
ansible-playbook -i inventory.ini playbooks/deploy_lab_tools.yml -e install_dvwa=true
ansible-playbook -i inventory.ini playbooks/deploy_lab_tools.yml -e install_metatron=true
```

The playbook targets `target`, `tester`, and `openclaw` in separate plays.
DVWA can run only on `target` members, METATRON only on `tester`, and OpenClaw
only on `openclaw`; `--limit` can narrow that scope further. The supplied
`openclaw` group is empty, so configure an explicit host before installing it.
An initial validation play includes inventory hosts but delegates only
assertions to the controller; it does not install anything on those hosts. The
assertion runs with normal tag selection, though an operator can explicitly
skip `always` or otherwise bypass playbook checks; enforce deployment policy
separately rather than treating this assertion as an authorization boundary.
`install_all=true` selects each installer on its own group; an empty group has
no matching hosts and causes preflight to fail when that installer is selected.
The check also fails if `--limit` excludes every host for a selected installer.
Take care not to place the same machine in multiple groups unintentionally.

These installers download and execute software as root. Inspect the scripts
and upstream dependencies before use. They are not fully idempotent or pinned;
the model pull can take substantial time. The existing playbook reports the
install commands as changed each time. Re-run `./lab.sh sync` after editing the
local scripts before invoking Ansible again.

## Check VM compatibility

From the QEMU host, after the controller has been synced and SSH host keys have
been accepted, run:

```sh
./lab.sh check
./lab.sh check --json > compatibility-report.json
```

The check connects to the controller using the lab key and known-hosts file,
then uses the controller's actual Ansible inventory to reach the two expected
VMs. It checks the inventory roles and private addresses, Ansible syntax,
whether the copied deployment files match this workspace, guest platform and
prerequisites, and selected service and application health signals. The DVWA
check reads the users-table row count; the METATRON check authenticates to its
database with the application's existing settings. It does not print database
credentials, change guest configuration, install software, run a scan, or
contact external package or model servers. Ansible creates temporary files on
managed guests and the controller during normal execution.

`runtime_ready` in JSON means the listed checks for the existing lab passed;
it does not verify the whole application, model inference, an automated scan,
or that a new deployment will succeed. Installation network reachability is
reported separately: a missing default route is a warning, and a route alone
does not prove that downloads will work. A version warning compares the
controller with all Python-dependent `ansible-core` versions in the sibling
reviewer's lockfile, if available. Verify the actual installed reviewer version
and exercise the same scenarios with the controller's version before deploying.

Exit status is 0 when all required runtime checks pass, 1 when a check fails,
and 2 when a required check cannot be verified. Warnings, including the expected
offline warning in isolated mode, do not change a successful status. JSON
contains the same results plus non-secret guest facts and file hashes, making it
suitable as one input to a future review or deployment gate. The script requires
Python 3.11 or newer on the QEMU host and controller.

## Initialize DVWA and enter isolated mode

From a separate host terminal, create a local tunnel through the controller:

```sh
cd /home/lderahdo/security-workspace/clawtron/qemu-lab
ssh -i state/lab_ed25519 -o UserKnownHostsFile=state/known_hosts -p 2222 -N -L 127.0.0.1:8080:192.168.56.20:80 lab@127.0.0.1
```

Browse to `http://127.0.0.1:8080/dvwa/setup.php` and use DVWA's
Create / Reset Database button. This destroys DVWA's existing training data.
The upstream DVWA documentation describes initial credentials and setup.
Close the tunnel when finished. No DVWA port is forwarded directly.
On the lab created for this project the database has already been initialized;
do not reset it unless you want to discard its training data.

After installation, shut down the VMs and restart in isolated mode:

```sh
./lab.sh stop
./lab.sh start isolated
./lab.sh status
```

`stop` requests guest shutdown over SSH and waits for QEMU to exit. If a guest
is unreachable, shut it down using its console and retry. Switching modes removes the target
and tester Internet NICs at the QEMU layer, not merely by changing a guest
firewall. First boot must finish online before switching. To install updates,
stop the VMs and restart in `online` mode; return to `isolated` before scans.

SSH into the controller as above, then into the tester:

```sh
ssh -i ~/lab-keys/id_ed25519 lab@192.168.56.30
cd /opt/lab-tools/metatron
source venv/bin/activate
python3 metatron.py
```

Upstream METATRON uses an interactive menu: select New Scan, enter
`192.168.56.20`, and choose the desired tools. Its AI may propose additional
tool runs. Internet search and CVE lookup will not work while isolated.
The model runs on the tester's virtual CPUs and can be slow. The installed 9B
model and its context use most of the tester's 10 GiB of RAM.
The existing `run_metatron_lab.sh` assumes a command-line target argument that
upstream does not document and its prefix check does not constrain follow-on
actions; do not rely on it for unattended scans or network containment. A
reliable unattended integration needs an adapter tested against a pinned
upstream version.

## Troubleshooting

- `./lab.sh status` checks PID files. Logs are under `state/*-console.log`.
- If SSH is not ready, inspect the console log and check `cloud-init status`.
- First boot needs outbound access to Ubuntu package servers. Installation
  also needs GitHub, Python packages, Ollama and model registry access.
- If a VM fails during startup, stop any others before retrying. Never delete
  the qcow2 overlays unless you intend to discard that VM's data.
- The disks are sparse 30 GiB maximum each. METATRON's model and packages
  require several GiB of free space on the tester.
