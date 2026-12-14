import base64
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('publish_review', Path(__file__).parents[1] / 'scripts' / 'publish_review.py')
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)

COMMIT = 'a' * 40
REPO = 'owner/project'


def sample():
    report = {'source_revision': COMMIT, 'source_dirty': False, 'review_mode': 'static', 'outcome': 'reviewed'}
    contents = {name: name.encode() for name in publisher.FILES}
    contents['report.json'] = json.dumps(report).encode()
    manifest = {'source_revision': COMMIT, 'source_dirty': False, 'review_mode': 'static',
                'review_outcome': 'reviewed', 'files_sha256': {k: publisher.sha(v) for k, v in contents.items()}}
    raw = json.dumps(manifest).encode()
    contents['manifest.json'] = raw
    return {'schema_version': 1, 'repository': REPO, 'commit': COMMIT,
            'manifest_sha256': publisher.sha(raw),
            'files': {name: base64.b64encode(value).decode() for name, value in contents.items()}}


class Exists(Exception):
    pass


class FakeBlob:
    def __init__(self, store, name):
        self.store, self.name = store, name
    def get_blob_properties(self):
        return types.SimpleNamespace(size=len(self.store[self.name]))
    def download_blob(self, **kwargs):
        return types.SimpleNamespace(readall=lambda: self.store[self.name])
    def upload_blob(self, value, overwrite):
        assert overwrite is False
        if self.name in self.store:
            raise Exists()
        self.store[self.name] = value


class FakeService:
    def __init__(self):
        self.data = {}
    def get_blob_client(self, container, blob):
        return FakeBlob(self.data, (container, blob))


class PublisherTests(unittest.TestCase):
    def test_publish_is_idempotent_and_conflicting_request_fails(self):
        source = json.dumps(sample()).encode()
        service = FakeService()
        service.data[('ece553-staged', publisher.object_key('staged', REPO, COMMIT))] = source
        fake_exceptions = types.ModuleType('azure.core.exceptions')
        fake_exceptions.ResourceExistsError = Exists
        with patch.dict(sys.modules, {'azure': types.ModuleType('azure'), 'azure.core': types.ModuleType('azure.core'), 'azure.core.exceptions': fake_exceptions}):
            key = publisher.publish(service, 'ece553', REPO, COMMIT)
            self.assertEqual(service.data[('ece553-pending', key)], source)
            self.assertEqual(publisher.publish(service, 'ece553', REPO, COMMIT), key)
            service.data[('ece553-pending', key)] = b'different'
            with self.assertRaisesRegex(ValueError, 'different request'):
                publisher.publish(service, 'ece553', REPO, COMMIT)

    def test_rejects_tampering_commit_and_unexpected_files(self):
        obj = sample()
        publisher.verify(json.dumps(obj).encode(), REPO, COMMIT)
        with self.assertRaises(ValueError):
            publisher.verify(json.dumps(obj).encode(), REPO, 'b' * 40)
        obj['files']['report.md'] = base64.b64encode(b'tampered').decode()
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            publisher.verify(json.dumps(obj).encode(), REPO, COMMIT)
        obj = sample()
        obj['files']['extra'] = ''
        with self.assertRaisesRegex(ValueError, 'Unexpected bundle'):
            publisher.verify(json.dumps(obj).encode(), REPO, COMMIT)

    def test_invalid_repository_and_dirty_source_are_rejected(self):
        with self.assertRaises(ValueError):
            publisher.object_key('staged', '../project', COMMIT)
        obj = sample()
        report = json.loads(base64.b64decode(obj['files']['report.json']))
        report['source_dirty'] = True
        report_raw = json.dumps(report).encode()
        obj['files']['report.json'] = base64.b64encode(report_raw).decode()
        manifest = json.loads(base64.b64decode(obj['files']['manifest.json']))
        manifest['files_sha256']['report.json'] = publisher.sha(report_raw)
        manifest_raw = json.dumps(manifest).encode()
        obj['files']['manifest.json'] = base64.b64encode(manifest_raw).decode()
        obj['manifest_sha256'] = publisher.sha(manifest_raw)
        with self.assertRaisesRegex(ValueError, 'exact clean commit'):
            publisher.verify(json.dumps(obj).encode(), REPO, COMMIT)


if __name__ == '__main__':
    unittest.main()
