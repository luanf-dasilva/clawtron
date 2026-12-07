"""Exercise role selection and install flags without installing any software."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
PLAYBOOK = ROOT / 'playbooks/deploy_lab_tools.yml'
ROLE_INSTALLERS = {'target': ('Run DVWA installer', 'install_dvwa'),
                   'tester': ('Run METATRON installer', 'install_metatron'),
                   'openclaw': ('Run OpenClaw installer', 'install_openclaw')}


def build_debug_playbook():
    """Keep the real play targets and installer conditions, replacing effects with debug."""
    plays = yaml.safe_load(PLAYBOOK.read_text())
    result = []
    for play in plays:
        role = play['hosts']
        if role == 'all:localhost':
            result.append(play)
            continue
        name, flag = ROLE_INSTALLERS[role]
        task = next(t for t in play['tasks'] if t['name'] == name)
        result.append({'name': role, 'hosts': role, 'gather_facts': False, 'become': False,
                       'vars': play['vars'], 'tasks': [{'name': role + ' probe',
                       'ansible.builtin.debug': {'msg': role + ':{{ inventory_hostname }}'},
                       'when': task['when']}]})
    return result


class DeploymentTargetTests(unittest.TestCase):
    def test_each_installer_and_its_file_operations_are_scoped_to_its_group(self):
        plays = yaml.safe_load(PLAYBOOK.read_text())
        self.assertEqual(plays[0]['hosts'], 'all:localhost')
        self.assertEqual([p['hosts'] for p in plays[1:]], list(ROLE_INSTALLERS))
        for play in plays[1:]:
            role = play['hosts']
            _, flag = ROLE_INSTALLERS[role]
            for task in play['tasks']:
                if 'local_review_demo' in task.get('tags', []):
                    self.assertEqual(role, 'target')
                    continue
                self.assertIn(flag, task.get('when', ''), task['name'])
                self.assertIn('install_all', task['when'], task['name'])

    def test_flag_selection_with_ansible(self):
        binary = os.environ.get('ANSIBLE_PLAYBOOK_BIN') or shutil.which('ansible-playbook')
        if not binary:
            self.skipTest('ansible-playbook not installed; set ANSIBLE_PLAYBOOK_BIN')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inventory = root / 'inventory.ini'
            inventory.write_text('[target]\ntarget-a ansible_connection=local\n'
                                 '[tester]\ntester-b ansible_connection=local\n'
                                 '[openclaw]\nopenclaw-c ansible_connection=local\n')
            playbook = root / 'selection.yml'
            playbook.write_text(yaml.safe_dump(build_debug_playbook(), sort_keys=False))
            env = os.environ.copy()
            env['ANSIBLE_LOCAL_TEMP'] = str(root / 'ansible-tmp')
            env['ANSIBLE_HOME'] = str(root / 'ansible-home')
            cases = [({}, set()), ({'install_dvwa': True}, {'target:target-a'}),
                     ({'install_metatron': True}, {'tester:tester-b'}),
                     ({'install_openclaw': True}, {'openclaw:openclaw-c'}),
                     ({'install_all': True}, {'target:target-a', 'tester:tester-b', 'openclaw:openclaw-c'}),
                     ({'install_dvwa': 'false'}, set())]
            import json
            for flags, expected in cases:
                with self.subTest(flags=flags):
                    result = subprocess.run([binary, '-i', str(inventory), str(playbook), '-e', json.dumps(flags)],
                                            text=True, capture_output=True, env=env, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    for role, host in [('target', 'target-a'), ('tester', 'tester-b'), ('openclaw', 'openclaw-c')]:
                        message = f'"msg": "{role}:{host}"'
                        self.assertEqual(message in result.stdout, f'{role}:{host}' in expected, result.stdout)
            result = subprocess.run([binary, '-i', str(inventory), str(playbook), '--limit', 'tester-b',
                                     '-e', '{"install_dvwa":true}'],
                                    text=True, capture_output=True, env=env, timeout=60)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('A selected installer has no host', result.stdout)
            result = subprocess.run([binary, '-i', str(inventory), str(playbook), '--limit', 'tester-b',
                                     '--tags', 'unrelated', '-e', '{"install_dvwa":true}'],
                                    text=True, capture_output=True, env=env, timeout=60)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('A selected installer has no host', result.stdout)
            result = subprocess.run([binary, '-i', str(inventory), str(playbook), '--limit', 'target-a',
                                     '-e', '{"install_dvwa":true}'],
                                    text=True, capture_output=True, env=env, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('"msg": "target:target-a"', result.stdout)
            inventory.write_text('[target]\ntarget-a ansible_connection=local\n'
                                 '[tester]\ntester-b ansible_connection=local\n'
                                 '[openclaw]\nopenclaw-c ansible_connection=local\n'
                                 '[unmanaged]\nother-d ansible_connection=local\n')
            result = subprocess.run([binary, '-i', str(inventory), str(playbook), '--limit', 'other-d',
                                     '-e', '{"install_dvwa":true}'],
                                    text=True, capture_output=True, env=env, timeout=60)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('A selected installer has no host', result.stdout)
            inventory.write_text('[target]\ntarget-a ansible_connection=local install_dvwa=true\n'
                                 '[tester]\ntester-b ansible_connection=local\n'
                                 '[openclaw]\nopenclaw-c ansible_connection=local\n')
            result = subprocess.run([binary, '-i', str(inventory), str(playbook)],
                                    text=True, capture_output=True, env=env, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('"msg": "target:target-a"', result.stdout)
            self.assertNotIn('"msg": "tester:tester-b"', result.stdout)
            inventory.write_text('[target]\ntarget-a ansible_connection=local\n'
                                 '[tester]\ntester-b ansible_connection=local\n[openclaw]\n')
            result = subprocess.run([binary, '-i', str(inventory), str(playbook), '-e', '{"install_all":true}'],
                                    text=True, capture_output=True, env=env, timeout=60)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('A selected installer has no host', result.stdout)
            self.assertNotIn('"msg": "target:target-a"', result.stdout)
            inventory.write_text('[target]\n[tester]\n[openclaw]\n')
            result = subprocess.run([binary, '-i', str(inventory), str(playbook), '-e', '{"install_all":true}'],
                                    text=True, capture_output=True, env=env, timeout=60)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('A selected installer has no host', result.stdout)


if __name__ == '__main__':
    unittest.main()
