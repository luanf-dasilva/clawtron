"""Publish a commit-bound review bundle staged by the local reviewer.

This verifies bundle integrity, not independent reviewer provenance or whether
its deployment plan is safe. The deployment worker applies its own policy.
"""
import base64
import binascii
import hashlib
import json
import os
import re
import sys

LIMIT = 8 * 1024 * 1024
FILES = ('reviewed-playbook.yml', 'inventory.ini', 'deployment-playbook.yml', 'report.json', 'report.md')
REPO_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$')


def object_key(stage, repo, commit):
    if stage not in ('staged', 'pending') or not REPO_RE.fullmatch(repo or '') or '..' in repo:
        raise ValueError('Invalid stage or repository')
    if not re.fullmatch(r'[0-9a-f]{40}', commit or ''):
        raise ValueError('Expected a full lowercase commit SHA')
    return f'{stage}/{repo.lower()}/{commit}.json'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify(data, repo, commit):
    object_key('staged', repo, commit)
    if len(data) > LIMIT:
        raise ValueError('Review bundle too large')
    obj = json.loads(data)
    if not isinstance(obj, dict) or obj.get('schema_version') != 1 or obj.get('repository') != repo.lower() or obj.get('commit') != commit:
        raise ValueError('Bundle repository or commit mismatch')
    files = obj.get('files')
    if not isinstance(files, dict) or set(files) != {'manifest.json', *FILES}:
        raise ValueError('Unexpected bundle files')
    try:
        decoded = {name: base64.b64decode(files[name], validate=True) for name in files}
    except (ValueError, TypeError, binascii.Error) as exc:
        raise ValueError('Invalid encoded bundle file') from exc
    if any(len(value) > LIMIT for value in decoded.values()):
        raise ValueError('Bundle file too large')
    if sha(decoded['manifest.json']) != obj.get('manifest_sha256'):
        raise ValueError('Manifest digest mismatch')
    manifest = json.loads(decoded['manifest.json'])
    report = json.loads(decoded['report.json'])
    if not isinstance(manifest, dict) or not isinstance(report, dict):
        raise ValueError('Manifest and report must be objects')
    hashes = manifest.get('files_sha256')
    if not isinstance(hashes, dict) or set(hashes) != set(FILES):
        raise ValueError('Manifest does not list exactly the expected files')
    if any(sha(decoded[name]) != hashes[name] for name in FILES):
        raise ValueError('Bundle file digest mismatch')
    if any(value.get('source_revision') != commit or value.get('source_dirty') is not False for value in (manifest, report)):
        raise ValueError('Review does not describe the exact clean commit')
    if manifest.get('review_mode') != 'static' or manifest.get('review_outcome') != 'reviewed' or report.get('review_mode') != 'static' or report.get('outcome') != 'reviewed':
        raise ValueError('Completed static review is required')
    return obj


def publish(service, prefix, repo, commit):
    from azure.core.exceptions import ResourceExistsError
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,43}[a-z0-9])?', prefix or '') or '--' in prefix:
        raise ValueError('Invalid Azure container prefix')
    source = service.get_blob_client(container=prefix + '-staged', blob=object_key('staged', repo, commit))
    if source.get_blob_properties().size > LIMIT:
        raise ValueError('Review bundle too large')
    data = source.download_blob(max_concurrency=1).readall()
    verify(data, repo, commit)
    target_name = object_key('pending', repo, commit)
    target = service.get_blob_client(container=prefix + '-pending', blob=target_name)
    try:
        target.upload_blob(data, overwrite=False)
    except ResourceExistsError:
        if target.get_blob_properties().size > LIMIT or target.download_blob(max_concurrency=1).readall() != data:
            raise ValueError('A different request was already published for this commit')
    return target_name


def main():
    try:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient
        url = os.environ.get('REVIEW_AZURE_ACCOUNT_URL', '')
        if not re.fullmatch(r'https://[a-z0-9]{3,24}\.blob\.core\.windows\.net', url):
            raise ValueError('Invalid Azure Blob account URL')
        result = publish(BlobServiceClient(url, credential=DefaultAzureCredential()),
                         os.environ.get('REVIEW_AZURE_CONTAINER_PREFIX', ''),
                         os.environ.get('GITHUB_REPOSITORY', ''), os.environ.get('GITHUB_SHA', ''))
        print('Published:', result)
        print('Developer-submitted review: hashes do not prove the reviewer ran.')
        return 0
    except Exception as exc:
        print(f'Publication failed: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
