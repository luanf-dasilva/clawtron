#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
state="$PWD/state"
key="$state/lab_ed25519"
ssh_opts=(-i "$key" -o IdentitiesOnly=yes -o UserKnownHostsFile="$state/known_hosts" -o StrictHostKeyChecking=accept-new)
usage() { echo "Usage: $0 prepare /absolute/path/to/ubuntu-cloudimg.img | start online|isolated | sync | check [--json] | stop | status"; }
node_ip() { case "$1" in controller) echo 10;; target) echo 20;; tester) echo 30;; esac; }
prepare() {
  local image="${1:-}"
  [[ -f "$image" && "$image" = /* ]] || { echo 'Provide an absolute path to an Ubuntu 24.04 amd64 cloud image.' >&2; exit 1; }
  for cmd in qemu-img xorriso ssh-keygen python3; do command -v "$cmd" >/dev/null || { echo "Missing $cmd" >&2; exit 1; }; done
  mkdir -p "$state"; chmod 700 "$state"
  [[ ! -e "$state/controller.qcow2" && ! -e "$state/target.qcow2" && ! -e "$state/tester.qcow2" ]] || { echo 'VM disks already exist; refusing to overwrite them.' >&2; exit 1; }
  [[ -f "$key" ]] || ssh-keygen -q -t ed25519 -N '' -f "$key"
  local pub node ip dir
  pub=$(cat "$key.pub")
  for node in controller target tester; do
    ip=$(node_ip "$node"); dir="$state/seed-$node"; mkdir -p "$dir"
    qemu-img create -q -f qcow2 -F qcow2 -b "$image" "$state/$node.qcow2" 30G
    cat > "$dir/user-data" <<CLOUD
#cloud-config
hostname: $node
users:
  - name: lab
    groups: [sudo]
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: true
    ssh_authorized_keys:
      - $pub
ssh_pwauth: false
package_update: true
packages:
  - python3
  - openssh-server
CLOUD
    if [[ "$node" == controller ]]; then printf '  - ansible\n' >> "$dir/user-data"; fi
    printf 'instance-id: clawtron-%s\nlocal-hostname: %s\n' "$node" "$node" > "$dir/meta-data"
    cat > "$dir/network-config" <<NET
version: 2
ethernets:
  internet:
    match:
      macaddress: '52:54:00:aa:00:$ip'
    dhcp4: true
    optional: true
  lab:
    match:
      macaddress: '52:54:00:bb:00:$ip'
    addresses: [192.168.56.$ip/24]
    optional: true
NET
    xorriso -as mkisofs -quiet -output "$state/$node-seed.iso" -volid cidata -joliet -rock "$dir/user-data" "$dir/meta-data" "$dir/network-config"
  done
  echo 'Prepared three VM disks and cloud-init seeds.'
}
start() {
  local mode="${1:-}" node ip mem cpu pid nat
  [[ "$mode" == online || "$mode" == isolated ]] || { usage; exit 1; }
  [[ -f "$state/tester.qcow2" ]] || { echo 'Run prepare first.' >&2; exit 1; }
  for node in controller target tester; do
    if [[ -f "$state/$node.pid" ]] && kill -0 "$(cat "$state/$node.pid")" 2>/dev/null; then echo "$node already running; stop all VMs before switching modes" >&2; exit 1; fi
  done
  local accel=tcg
  [[ -r /dev/kvm && -w /dev/kvm ]] && accel=kvm
  echo "Starting with $accel; mode=$mode"
  for node in controller target tester; do
    ip=$(node_ip "$node"); mem=2048; cpu=2
    [[ "$node" == tester ]] && mem=10240 && cpu=4
    nat=()
    if [[ "$mode" == online || "$node" == controller ]]; then
      if [[ "$node" == controller ]]; then
        nat=(-netdev user,id=internet,hostfwd=tcp:127.0.0.1:2222-:22)
      else
        nat=(-netdev user,id=internet)
      fi
      nat+=(-device "virtio-net-pci,netdev=internet,mac=52:54:00:aa:00:$ip")
    fi
    qemu-system-x86_64 -machine "accel=$accel" -cpu max -smp "$cpu" -m "$mem" \
      -display none -daemonize -pidfile "$state/$node.pid" \
      -drive "file=$state/$node.qcow2,if=virtio,format=qcow2" \
      -drive "file=$state/$node-seed.iso,media=cdrom,readonly=on" \
      -nic none "${nat[@]}" \
      -netdev socket,id=lab,mcast=239.192.56.1:15553,localaddr=127.0.0.1 \
      -device "virtio-net-pci,netdev=lab,mac=52:54:00:bb:00:$ip" \
      -serial "file:$state/$node-console.log"
  done
  echo 'Controller SSH: 127.0.0.1:2222. First boot and package installation may take several minutes.'
}
stop() {
  # Ask each guest to shut down cleanly. Never kill a PID read from a stale
  # file: it may have been reused by an unrelated process.
  if [[ -f "$state/controller.pid" ]] && kill -0 "$(cat "$state/controller.pid")" 2>/dev/null; then
    ssh "${ssh_opts[@]}" -o ConnectTimeout=5 -p 2222 lab@127.0.0.1 \
      'for ip in 192.168.56.20 192.168.56.30; do ssh -i ~/lab-keys/id_ed25519 -o BatchMode=yes -o ConnectTimeout=5 lab@$ip sudo poweroff || true; done; sudo poweroff' || true
  fi
  for node in controller target tester; do
    pidfile="$state/$node.pid"
    if [[ -f "$pidfile" ]]; then
      pid=$(cat "$pidfile")
      if kill -0 "$pid" 2>/dev/null; then
        echo "Waiting for $node (PID $pid) to shut down..."
        for _ in {1..30}; do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
        if kill -0 "$pid" 2>/dev/null; then echo "$node has not stopped; shut it down in the guest and retry." >&2; exit 1; fi
      fi
      rm -f "$pidfile"
    fi
  done
}
sync_lab() {
  [[ -f "$key" ]] || { echo 'Run prepare first.' >&2; exit 1; }
  ssh "${ssh_opts[@]}" -p 2222 lab@127.0.0.1 'mkdir -p ~/clawtron ~/lab-keys && chmod 700 ~/lab-keys'
  tar -C .. -cf - playbooks python_scripts run_metatron_lab.sh clawtron.env | ssh "${ssh_opts[@]}" -p 2222 lab@127.0.0.1 'tar -C ~/clawtron -xf -'
  scp "${ssh_opts[@]}" -P 2222 "$key" lab@127.0.0.1:lab-keys/id_ed25519
  ssh "${ssh_opts[@]}" -p 2222 lab@127.0.0.1 'chmod 600 ~/lab-keys/id_ed25519'
  scp "${ssh_opts[@]}" -P 2222 inventory.ini lab@127.0.0.1:clawtron/inventory.ini
  echo 'Copied playbooks and SSH key to controller.'
}
case "${1:-}" in
 prepare) shift; prepare "$@";; start) shift; start "$@";; stop) stop;; sync) sync_lab;;
 check) shift; exec python3 "$PWD/check_compatibility.py" "$@";;
 status) for node in controller target tester; do if [[ -f "$state/$node.pid" ]] && kill -0 "$(cat "$state/$node.pid")" 2>/dev/null; then echo "$node running"; else echo "$node stopped"; fi; done;;
 *) usage; exit 1;;
esac
