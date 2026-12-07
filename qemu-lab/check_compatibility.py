#!/usr/bin/env python3
"""Read-only compatibility check for the Clawtron QEMU lab.

Run from the QEMU host: python3 qemu-lab/check_compatibility.py [--json].
The controller uses its existing Ansible inventory and SSH keys to query guests.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

SOURCE_FILES = ('playbooks/deploy_lab_tools.yml', 'python_scripts/install_dvwa.py',
                'python_scripts/install_metatron.py', 'python_scripts/install_openclaw.py',
                'python_scripts/requirements.txt', 'qemu-lab/inventory.ini')

# This program is sent to the managed guests through Ansible. It runs only
# status, metadata, localhost HTTP, and database SELECT operations.
GUEST_PROBE = r'''
import json, os, platform, shutil, subprocess, urllib.request
from pathlib import Path


def cmd(argv, timeout=15, cwd=None):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return {"ok": p.returncode == 0, "out": p.stdout.strip()[:4000]}
    except (OSError, subprocess.TimeoutExpired):
        return {"ok": False, "out": ""}


def service(name):
    value = cmd(["systemctl", "is-active", name])
    return value["out"] or "unknown"


osinfo = platform.freedesktop_os_release() if hasattr(platform, "freedesktop_os_release") else {}
mem = 0
for line in Path('/proc/meminfo').read_text().splitlines():
    if line.startswith('MemTotal:'):
        mem = int(line.split()[1]) // 1024
        break
usage = shutil.disk_usage('/opt' if Path('/opt').exists() else '/')
route = cmd(['ip', '-4', 'route', 'show', 'default'])
result = {
    "os": {"id": osinfo.get("ID", "unknown"), "version": osinfo.get("VERSION_ID", "unknown"),
           "pretty": osinfo.get("PRETTY_NAME", "unknown")},
    "architecture": platform.machine(), "python": platform.python_version(),
    "memory_mib": mem, "free_disk_gib": round(usage.free / (1024 ** 3), 1),
    "sudo_noninteractive": cmd(['sudo', '-n', 'true'])["ok"],
    "systemd": Path('/run/systemd/system').is_dir(),
    "apt": bool(shutil.which('apt-get')), "dnf": bool(shutil.which('dnf')),
    "internet_route": bool(route['out']) if route['ok'] else None,
    "services": {n: service(n) for n in ('apache2', 'mariadb', 'ollama')},
}
# Only local loopback is contacted. HTTP 200 is not by itself a complete
# functional test, so an initialized database is checked separately.
try:
    response = urllib.request.urlopen('http://127.0.0.1/dvwa/login.php', timeout=5)
    page = response.read(200000).decode('utf-8', 'replace')
    result['dvwa_http'] = {"status": response.status, "login_form": 'username' in page.lower() and '<form' in page.lower()}
except Exception:
    result['dvwa_http'] = None
result['dvwa_dir'] = Path('/var/www/html/dvwa/config/config.inc.php').is_file()
if shutil.which('mariadb') and result['sudo_noninteractive']:
    sql = cmd(['sudo', '-n', 'mariadb', '--batch', '--skip-column-names', '-e', 'SELECT COUNT(*) FROM dvwa.users;'])
    result['dvwa_users'] = int(sql['out']) if sql['ok'] and sql['out'].isdigit() else None
else:
    result['dvwa_users'] = None
root = Path('/opt/lab-tools/metatron')
result['metatron_repo'] = (root / 'metatron.py').is_file()
result['metatron_python'] = (root / 'venv/bin/python').is_file()
if result['metatron_python']:
    db = cmd([str(root / 'venv/bin/python'), '-c',
              'from db import get_connection; c=get_connection(); cursor=c.cursor(); cursor.execute("SELECT 1"); cursor.fetchone(); c.close()'],
             cwd=str(root))
    result['metatron_db_connection'] = db['ok']
else:
    result['metatron_db_connection'] = None
if shutil.which('ollama'):
    models = cmd(['ollama', 'list'])
    result['model_present'] = any(row.split() and row.split()[0] in ('metatron-qwen', 'metatron-qwen:latest')
                                  for row in models['out'].splitlines()[1:]) if models['ok'] else None
else:
    result['model_present'] = False
result['tools'] = {n: bool(shutil.which(n)) for n in ('nmap', 'nikto', 'whatweb', 'curl')}
print(json.dumps(result))
'''


def run(argv, timeout=45):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, '', str(exc)


def check(name, status, detail):
    return {"name": name, "status": status, "detail": detail}


def reviewer_versions():
    lock = Path(__file__).resolve().parents[2] / 'ece553-final-project' / 'uv.lock'
    try:
        with lock.open('rb') as stream:
            data = tomllib.load(stream)
        return sorted({p['version'] for p in data.get('package', []) if p.get('name') == 'ansible-core'})
    except (OSError, ValueError, KeyError):
        return []


def controller_report():
    report = {"schema_version": 1, "generated_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "controller": {}, "hosts": {}, "checks": []}
    checks = report['checks']
    project = Path.home() / 'clawtron'
    inventory = project / 'inventory.ini'
    rc, stdout, _ = run(['ansible', '--version'])
    version = re.search(r'ansible \[core ([^]]+)\]', stdout)
    report['controller']['ansible_core'] = version.group(1) if version else None
    checks.append(check('controller.ansible', 'pass' if rc == 0 and version else 'fail',
                        'Ansible is available' if rc == 0 and version else 'Ansible is missing or could not start'))
    checks.append(check('controller.inventory', 'pass' if inventory.is_file() else 'fail',
                        'Lab inventory found' if inventory.is_file() else 'Lab inventory missing; run lab.sh sync'))
    if not inventory.is_file() or rc != 0:
        return report
    report['controller']['source_sha256'] = {}
    for rel in SOURCE_FILES:
        source = project / ('inventory.ini' if rel == 'qemu-lab/inventory.ini' else rel)
        report['controller']['source_sha256'][rel] = hashlib.sha256(source.read_bytes()).hexdigest() if source.is_file() else None
    playbook = project / 'playbooks/deploy_lab_tools.yml'
    if playbook.is_file():
        syntax_rc, _, _ = run(['ansible-playbook', '-i', str(inventory), '--syntax-check', str(playbook)], timeout=45)
        checks.append(check('controller.syntax', 'pass' if syntax_rc == 0 else 'fail',
                            'Controller playbook syntax check passed' if syntax_rc == 0 else 'Controller playbook syntax check failed'))
    else:
        checks.append(check('controller.syntax', 'fail', 'Controller playbook is missing; run lab.sh sync'))
    rc, out, _ = run(['ansible-inventory', '-i', str(inventory), '--list'])
    try:
        inv = json.loads(out) if rc == 0 else {}
    except ValueError:
        inv = {}
    hostvars = inv.get('_meta', {}).get('hostvars', {})
    expected = {'target': '192.168.56.20', 'tester': '192.168.56.30'}
    selected = {}
    for group, ip in expected.items():
        group_data = inv.get(group, {})
        hosts = group_data.get('hosts', [])
        if (len(hosts) != 1 or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', hosts[0])
                or group_data.get('children')
                or hostvars.get(hosts[0], {}).get('ansible_host') != ip
                or hostvars.get(hosts[0], {}).get('ansible_connection', 'ssh') not in ('ssh', 'ansible.builtin.ssh')):
            checks.append(check(f'inventory.{group}', 'fail', f'Expected one direct SSH {group} host at {ip}, with no child groups'))
        else:
            selected[group] = hosts[0]
            checks.append(check(f'inventory.{group}', 'pass', f'{hosts[0]} is configured at {ip}'))
    if len(selected) != 2 or selected['target'] == selected['tester']:
        if len(selected) == 2:
            checks.append(check('inventory.roles', 'fail', 'Target and tester must be distinct hosts'))
        return report
    command = 'import base64;exec(base64.b64decode(' + repr(base64.b64encode(GUEST_PROBE.encode()).decode()) + '))'
    # --tree preserves one JSON result per inventory host, including failures.
    with tempfile.TemporaryDirectory(prefix='clawtron-preflight-') as tmp:
        argv = ['ansible', '-i', str(inventory), 'target:tester', '--tree', tmp, '-m', 'ansible.builtin.command',
                '-a', 'python3 -c ' + __import__('shlex').quote(command), '-e', 'ansible_command_timeout=30']
        run(argv, timeout=90)
        for role, host in selected.items():
            path = Path(tmp) / host
            try:
                result = json.loads(path.read_text())
                if result.get('unreachable') or result.get('failed') or result.get('rc', 0) != 0:
                    raise ValueError('host unreachable or probe failed')
                report['hosts'][role] = {"name": host, "facts": json.loads(result['stdout'])}
                checks.append(check(f'{role}.ansible', 'pass', 'Ansible connected and collected compatibility facts'))
            except (OSError, ValueError, KeyError, TypeError):
                checks.append(check(f'{role}.ansible', 'fail', 'Ansible could not connect or run the read-only probe'))
    return report


def assess(report, expected_reviewer_versions=None, local_sources=None):
    checks = report.setdefault('checks', [])
    current = report.get('controller', {}).get('ansible_core')
    if local_sources is not None and 'source_sha256' in report.get('controller', {}):
        remote = report['controller']['source_sha256']
        changed = [p for p, digest in local_sources.items() if digest is None or remote.get(p) != digest]
        checks.append(check('controller.deploy_sources', 'warn' if changed else 'pass',
                            'Controller copies differ or are missing: ' + ', '.join(changed) + '; run lab.sh sync before deployment'
                            if changed else 'Controller deployment files match the local workspace'))
    if current and expected_reviewer_versions:
        same = any(current.split('.')[:2] == v.split('.')[:2] for v in expected_reviewer_versions)
        checks.append(check('controller.reviewer_version', 'unknown' if same else 'warn',
                            f"Controller ansible-core {current}; reviewer lock versions "
                            f"{', '.join(expected_reviewer_versions)} depend on Python; "
                            'validate with the reviewer’s actual installed version before deployment'))
    for role, host in report.get('hosts', {}).items():
        f = host['facts']
        supported = f['os']['id'] == 'ubuntu' and f['os']['version'] == '24.04' and f['architecture'] == 'x86_64'
        checks.append(check(f'{role}.platform', 'pass' if supported else 'warn',
                            f"{f['os']['pretty']}, {f['architecture']}" +
                            ('' if supported else '; this lab was tested with Ubuntu 24.04 x86_64')))
        ok = f['systemd'] and f['apt'] and f['sudo_noninteractive']
        checks.append(check(f'{role}.prerequisites', 'pass' if ok else 'fail',
                            'systemd, apt, and passwordless sudo available' if ok else
                            'One or more of systemd, apt, or passwordless sudo is unavailable'))
        if f['internet_route'] is False:
            checks.append(check(f'{role}.installation_network', 'warn',
                                'No default IPv4 route: online installs and updates need network access'))
        else:
            checks.append(check(f'{role}.installation_network', 'unknown',
                                'Internet access and package/model endpoints were not tested'))
        if f['free_disk_gib'] < 5:
            checks.append(check(f'{role}.disk', 'warn', f"{f['free_disk_gib']} GiB free on /opt; installs may need more"))
        if role == 'target':
            services = f['services']['apache2'] == 'active' and f['services']['mariadb'] == 'active'
            checks.append(check('target.services', 'pass' if services else 'fail', 'Apache and MariaDB active' if services else 'Apache or MariaDB is not active'))
            page = f.get('dvwa_http') or {}
            web = f['dvwa_dir'] and page.get('status') == 200 and page.get('login_form')
            checks.append(check('target.dvwa_http', 'pass' if web else 'fail', 'DVWA login form responds on localhost' if web else 'DVWA login form or configuration not found'))
            users = f.get('dvwa_users')
            checks.append(check('target.dvwa_database', 'unknown' if users is None else 'pass' if users > 0 else 'fail',
                                'Database check unavailable' if users is None else f'DVWA users table contains {users} row(s)'))
        if role == 'tester':
            if f['memory_mib'] < 9216:
                checks.append(check('tester.memory', 'warn', f"{f['memory_mib']} MiB RAM; installer selects its 4B fallback below 9 GiB"))
            svc = f['services']['ollama'] == 'active' and f['services']['mariadb'] == 'active'
            checks.append(check('tester.services', 'pass' if svc else 'fail', 'Ollama and MariaDB active' if svc else 'Ollama or MariaDB is not active'))
            installed = f['metatron_repo'] and f['metatron_python']
            checks.append(check('tester.metatron', 'pass' if installed else 'fail', 'METATRON code and Python environment present' if installed else 'METATRON code or virtual environment missing'))
            db = f.get('metatron_db_connection')
            checks.append(check('tester.database', 'unknown' if db is None else 'pass' if db else 'fail',
                                'Application database connection succeeded' if db else 'Application database connection was not verified'))
            model = f.get('model_present')
            checks.append(check('tester.model', 'unknown' if model is None else 'pass' if model else 'fail',
                                'metatron-qwen model is listed' if model else 'metatron-qwen model could not be verified'))
            missing = [n for n, present in f['tools'].items() if not present]
            checks.append(check('tester.tools', 'pass' if not missing else 'fail', 'Recon tools present' if not missing else 'Missing: ' + ', '.join(missing)))
    report['summary'] = {s: sum(c['status'] == s for c in checks) for s in ('pass', 'warn', 'fail', 'unknown')}
    required = ('controller.ssh', 'controller.ansible', 'controller.inventory', 'controller.syntax', 'inventory.target', 'inventory.tester',
                'target.ansible', 'target.platform', 'target.prerequisites', 'target.services', 'target.dvwa_http',
                'target.dvwa_database', 'tester.ansible', 'tester.platform', 'tester.prerequisites', 'tester.services',
                'tester.metatron', 'tester.database', 'tester.model', 'tester.tools')
    statuses = {c['name']: c['status'] for c in checks}
    report['runtime_ready'] = all(statuses.get(name) == 'pass' for name in required)
    report['runtime_checks_not_passed'] = [name for name in required if statuses.get(name) != 'pass']
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='Write machine-readable JSON to stdout')
    parser.add_argument('--controller', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.controller:
        print(json.dumps(controller_report()))
        return 0
    root = Path(__file__).resolve().parent
    key = root / 'state/lab_ed25519'
    known_hosts = root / 'state/known_hosts'
    if not key.is_file() or not known_hosts.is_file():
        report = {"controller": {}, "hosts": {}, "checks": [check('controller.ssh', 'fail', 'Lab key or known-hosts file missing; prepare and start the lab first')]}
    else:
        ssh = ['ssh', '-i', str(key), '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
               '-o', 'StrictHostKeyChecking=yes', '-o', f'UserKnownHostsFile={known_hosts}',
               '-o', 'ConnectTimeout=10', '-p', '2222', 'lab@127.0.0.1', 'python3 - --controller']
        try:
            proc = subprocess.run(ssh, input=Path(__file__).read_text(), capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                raise ValueError('SSH or controller probe failed')
            report = json.loads(proc.stdout)
            report['checks'].insert(0, check('controller.ssh', 'pass', 'Connected to the controller over SSH'))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            report = {"controller": {}, "hosts": {}, "checks": [check('controller.ssh', 'fail', 'Could not connect to the controller or run its probe')]}
    report.setdefault('schema_version', 1)
    report.setdefault('generated_utc', datetime.datetime.now(datetime.timezone.utc).isoformat())
    project = root.parent
    local_sources = {rel: hashlib.sha256((project / rel).read_bytes()).hexdigest() if (project / rel).is_file() else None
                     for rel in SOURCE_FILES}
    report = assess(report, reviewer_versions(), local_sources)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for item in report['checks']:
            print(f"[{item['status'].upper():7}] {item['name']}: {item['detail']}")
        s = report['summary']
        print(f"\n{s['pass']} passed, {s['warn']} warnings, {s['fail']} failed, {s['unknown']} unknown")
        print('Existing lab runtime checks: ' + ('ready' if report['runtime_ready'] else 'not fully verified'))
        print('This checks prerequisites and selected service status; it does not install, scan, or validate an end-to-end deployment.')
    return 1 if report['summary']['fail'] else 0 if report['runtime_ready'] else 2


if __name__ == '__main__':
    sys.exit(main())
