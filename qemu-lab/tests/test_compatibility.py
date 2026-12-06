"""Checks for compatibility gate decisions without starting VMs."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'check_compatibility.py'
spec = importlib.util.spec_from_file_location('compatibility_check', SCRIPT)
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)


def facts():
    return {
        'os': {'id': 'ubuntu', 'version': '24.04', 'pretty': 'Ubuntu 24.04'},
        'architecture': 'x86_64', 'memory_mib': 9900, 'free_disk_gib': 15,
        'sudo_noninteractive': True, 'systemd': True, 'apt': True, 'dnf': False,
        'internet_route': False, 'services': {'apache2': 'active', 'mariadb': 'active', 'ollama': 'active'},
        'dvwa_dir': True, 'dvwa_http': {'status': 200, 'login_form': True}, 'dvwa_users': 5,
        'metatron_repo': True, 'metatron_python': True, 'metatron_db_connection': True,
        'model_present': True, 'tools': {'nmap': True, 'nikto': True, 'whatweb': True, 'curl': True},
    }


def base_report():
    initial = ('controller.ssh', 'controller.ansible', 'controller.inventory', 'controller.syntax',
               'inventory.target', 'inventory.tester', 'target.ansible', 'tester.ansible')
    return {'controller': {'ansible_core': '2.16.3'},
            'hosts': {'target': {'name': 'dvwa', 'facts': facts()}, 'tester': {'name': 'metatron', 'facts': facts()}},
            'checks': [compat.check(n, 'pass', 'ok') for n in initial]}


class CompatibilityTests(unittest.TestCase):
    def test_offline_runtime_can_be_ready_but_installation_and_version_are_warned(self):
        report = compat.assess(base_report(), ['2.19.15', '2.21.7', '2.22.1'])
        self.assertTrue(report['runtime_ready'])
        self.assertEqual(report['summary']['fail'], 0)
        self.assertEqual(report['summary']['warn'], 3)
        version = next(c for c in report['checks'] if c['name'] == 'controller.reviewer_version')
        self.assertIn('2.19.15, 2.21.7, 2.22.1', version['detail'])
        self.assertIn('depend on Python', version['detail'])

    def test_unverified_database_cannot_be_reported_as_ready(self):
        report = base_report()
        report['hosts']['target']['facts']['dvwa_users'] = None
        report = compat.assess(report)
        self.assertFalse(report['runtime_ready'])
        self.assertIn('target.dvwa_database', report['runtime_checks_not_passed'])
        self.assertEqual(report['summary']['unknown'], 1)

    def test_missing_tester_or_model_cannot_pass_runtime_gate(self):
        report = base_report()
        del report['hosts']['tester']
        report = compat.assess(report)
        self.assertFalse(report['runtime_ready'])
        self.assertIn('tester.model', report['runtime_checks_not_passed'])
        report = base_report()
        report['hosts']['tester']['facts']['model_present'] = False
        report = compat.assess(report)
        self.assertFalse(report['runtime_ready'])
        self.assertEqual(report['summary']['fail'], 1)

    def test_unexpected_inventory_does_not_probe_any_guests(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            project = home / 'clawtron'
            (project / 'playbooks').mkdir(parents=True)
            (project / 'inventory.ini').write_text('placeholder')
            (project / 'playbooks/deploy_lab_tools.yml').write_text('---\n')
            seen = []
            def fake_run(args, timeout=45):
                seen.append(args)
                if args[0] == 'ansible':
                    return 0, 'ansible [core 2.16.3]', ''
                if args[0] == 'ansible-inventory':
                    inv = {'target': {'hosts': ['dvwa']}, 'tester': {'hosts': ['bad']},
                           '_meta': {'hostvars': {'dvwa': {'ansible_host': '192.168.56.20'},
                                                  'bad': {'ansible_host': '203.0.113.1'}}}}
                    return 0, json.dumps(inv), ''
                return 0, '', ''
            with patch.object(compat.Path, 'home', return_value=home), patch.object(compat, 'run', side_effect=fake_run):
                report = compat.controller_report()
            self.assertTrue(any(c['name'] == 'inventory.tester' and c['status'] == 'fail' for c in report['checks']))
            self.assertFalse(any(args[0] == 'ansible' and '--tree' in args for args in seen))

    def test_inventory_with_children_or_local_connection_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            project = home / 'clawtron'
            (project / 'playbooks').mkdir(parents=True)
            (project / 'inventory.ini').write_text('placeholder')
            (project / 'playbooks/deploy_lab_tools.yml').write_text('---\n')
            for issue in ('children', 'connection'):
                with self.subTest(issue=issue):
                    inv = {'target': {'hosts': ['dvwa']}, 'tester': {'hosts': ['metatron']},
                           '_meta': {'hostvars': {'dvwa': {'ansible_host': '192.168.56.20'},
                                                  'metatron': {'ansible_host': '192.168.56.30'}}}}
                    if issue == 'children':
                        inv['target']['children'] = ['extra']
                    else:
                        inv['_meta']['hostvars']['dvwa']['ansible_connection'] = 'local'
                    seen = []
                    def fake_run(args, timeout=45):
                        seen.append(args)
                        if args[0] == 'ansible':
                            return 0, 'ansible [core 2.16.3]', ''
                        if args[0] == 'ansible-inventory':
                            return 0, json.dumps(inv), ''
                        return 0, '', ''
                    with patch.object(compat.Path, 'home', return_value=home), patch.object(compat, 'run', side_effect=fake_run):
                        report = compat.controller_report()
                    self.assertTrue(any(c['name'] == 'inventory.target' and c['status'] == 'fail' for c in report['checks']))
                    self.assertFalse(any(args[0] == 'ansible' and '--tree' in args for args in seen))


if __name__ == '__main__':
    unittest.main()
