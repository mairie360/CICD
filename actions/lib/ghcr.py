"""Minimal client of the GHCR registry API (MAIR-1270), standard library only.

Reads tags, digests and the commit label of the service images, and moves a tag off an image:
GHCR has no API to delete a tag alone, nor the registry API's manifest DELETE, so a tag is moved
onto a tiny placeholder manifest of its own (`move_tag_to_placeholder`), which the caller then
deletes as a package version (GitHub Packages API). The image the tag left keeps every other tag,
and stays pullable by digest.
"""

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request

REGISTRY = 'ghcr.io'
REVISION_LABEL = 'org.opencontainers.image.revision'
VERSION_LABEL = 'org.opencontainers.image.version'
INDEX_TYPES = ('application/vnd.oci.image.index.v1+json',
               'application/vnd.docker.distribution.manifest.list.v2+json')
MANIFEST_TYPES = ('application/vnd.oci.image.manifest.v1+json',
                  'application/vnd.docker.distribution.manifest.v2+json')
ACCEPT = ', '.join(INDEX_TYPES + MANIFEST_TYPES)
EMPTY_BLOB = b'{}'
EMPTY_DIGEST = 'sha256:' + hashlib.sha256(EMPTY_BLOB).hexdigest()
EMPTY_TYPE = 'application/vnd.oci.empty.v1+json'
DIGEST = re.compile(r'^sha256:[0-9a-f]{64}$')


class RegistryError(Exception):
    pass


class _StripAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Blobs redirect to a signed URL on another host: never send it the registry token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.remove_header('Authorization')
        return new


def repository(image):
    """`owner/name` of `ghcr.io/owner/name` (lowercase, as GHCR stores it)."""
    prefix = REGISTRY + '/'
    if not image.startswith(prefix):
        raise RegistryError('{} is not a {} image'.format(image, REGISTRY))
    return image[len(prefix):].lower()


class Registry:
    def __init__(self, user, token, opener=None):
        self.user = user or 'github-actions'
        self.token = token
        self.opener = opener or urllib.request.build_opener(_StripAuthRedirect)
        self._bearer = {}

    # -- transport -------------------------------------------------------------------------
    def _request(self, url, method='GET', headers=None, data=None):
        request = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
        return self.opener.open(request, timeout=60)

    def bearer(self, repo, push=False):
        scope = 'repository:{}:{}'.format(repo, 'pull,push' if push else 'pull')
        if scope not in self._bearer:
            basic = base64.b64encode('{}:{}'.format(self.user, self.token).encode()).decode()
            query = urllib.parse.urlencode({'service': REGISTRY, 'scope': scope})
            with self._request('https://{}/token?{}'.format(REGISTRY, query),
                               headers={'Authorization': 'Basic ' + basic}) as response:
                self._bearer[scope] = json.load(response)['token']
        return self._bearer[scope]

    def _call(self, repo, path, method='GET', headers=None, data=None, push=False):
        all_headers = {'Authorization': 'Bearer ' + self.bearer(repo, push)}
        all_headers.update(headers or {})
        url = path if path.startswith('https://') else 'https://{}/v2/{}/{}'.format(REGISTRY, repo, path)
        return self._request(url, method=method, headers=all_headers, data=data)

    # -- reads -----------------------------------------------------------------------------
    def tags(self, image):
        """Every tag of the image (paginated); [] when the image does not exist."""
        repo = repository(image)
        path, tags = 'tags/list?n=1000', []
        while path:
            try:
                with self._call(repo, path) as response:
                    tags.extend(json.load(response).get('tags') or [])
                    link = response.headers.get('Link') or ''
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    return []
                raise RegistryError('listing the tags of {} failed: HTTP {}'.format(image, error.code))
            match = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', link)
            path = urllib.parse.urljoin('https://{}/'.format(REGISTRY), match.group(1)) if match else None
        return tags

    def manifest(self, image, reference):
        """(digest, media type, document) of a tag or digest; None when it does not exist."""
        repo = repository(image)
        try:
            with self._call(repo, 'manifests/' + reference, headers={'Accept': ACCEPT}) as response:
                body = response.read()
                digest = response.headers.get('Docker-Content-Digest') or 'sha256:' + hashlib.sha256(body).hexdigest()
                document = json.loads(body)
                media_type = document.get('mediaType') or response.headers.get('Content-Type', '')
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise RegistryError('reading {}:{} failed: HTTP {}'.format(image, reference, error.code))
        if not DIGEST.fullmatch(digest):
            raise RegistryError('{}:{} has no usable digest ({})'.format(image, reference, digest))
        return digest, media_type, document

    def digest(self, image, reference):
        found = self.manifest(image, reference)
        return found[0] if found else None

    def labels(self, image, reference):
        """Labels of the image config (first platform of an index, attestations left out)."""
        found = self.manifest(image, reference)
        if found is None:
            return None
        _, media_type, document = found
        if media_type in INDEX_TYPES or 'manifests' in document:
            platforms = [entry for entry in document.get('manifests', [])
                         if (entry.get('annotations') or {}).get('vnd.docker.reference.type') != 'attestation-manifest'
                         and (entry.get('platform') or {}).get('os') != 'unknown']
            if not platforms:
                return {}
            found = self.manifest(image, platforms[0]['digest'])
            if found is None:
                return {}
            document = found[2]
        config = (document.get('config') or {}).get('digest')
        if not config:
            return {}
        with self._call(repository(image), 'blobs/' + config) as response:
            blob = json.load(response)
        return (blob.get('config') or {}).get('Labels') or {}

    def revision(self, image, reference):
        """Commit the image was built from (its `org.opencontainers.image.revision` label)."""
        labels = self.labels(image, reference)
        return (labels or {}).get(REVISION_LABEL)

    # -- writes ----------------------------------------------------------------------------
    def move_tag_to_placeholder(self, image, tag, note):
        """Point `tag` at a new, empty placeholder manifest; returns the placeholder's digest."""
        repo = repository(image)
        try:
            self._call(repo, 'blobs/' + EMPTY_DIGEST, method='HEAD', push=True).close()
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise RegistryError('checking the empty blob of {} failed: HTTP {}'.format(image, error.code))
            with self._call(repo, 'blobs/uploads/', method='POST', push=True, data=b'') as response:
                location = response.headers['Location']
            joiner = '&' if '?' in location else '?'
            upload = urllib.parse.urljoin('https://{}/'.format(REGISTRY), location)
            self._call(repo, upload + joiner + 'digest=' + EMPTY_DIGEST, method='PUT', push=True, data=EMPTY_BLOB,
                       headers={'Content-Type': 'application/octet-stream'}).close()
        manifest = {
            'schemaVersion': 2,
            'mediaType': MANIFEST_TYPES[0],
            'artifactType': 'application/vnd.mairie360.removed-tag',
            'config': {'mediaType': EMPTY_TYPE, 'digest': EMPTY_DIGEST, 'size': len(EMPTY_BLOB)},
            'layers': [{'mediaType': EMPTY_TYPE, 'digest': EMPTY_DIGEST, 'size': len(EMPTY_BLOB)}],
            'annotations': {'org.opencontainers.image.description': note, 'com.mairie360.removed-tag': tag},
        }
        body = json.dumps(manifest, sort_keys=True).encode()
        with self._call(repo, 'manifests/' + urllib.parse.quote(tag), method='PUT', push=True, data=body,
                        headers={'Content-Type': MANIFEST_TYPES[0]}) as response:
            return response.headers.get('Docker-Content-Digest') or 'sha256:' + hashlib.sha256(body).hexdigest()
