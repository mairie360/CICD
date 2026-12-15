"""GHCR client of the prerelease tags (MAIR-1270), against a fake registry."""
import base64
import importlib.util
import io
import json
import unittest
import urllib.error
from email.message import Message
from pathlib import Path

spec = importlib.util.spec_from_file_location('ghcr', Path(__file__).resolve().parents[1] / 'ghcr.py')
ghcr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ghcr)

IMAGE = 'ghcr.io/mairie360/core-api'
INDEX = 'sha256:' + '1' * 64
AMD64 = 'sha256:' + '2' * 64
ATTEST = 'sha256:' + '3' * 64
CONFIG = 'sha256:' + '4' * 64


class Response(io.BytesIO):
    def __init__(self, body=b'', headers=None):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.headers = Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeRegistry:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def open(self, request, timeout=None):
        key = (request.get_method(), request.full_url)
        self.calls.append((key, dict(request.header_items()), request.data))
        if key[1].startswith('https://ghcr.io/token?'):
            return Response({'token': 'bearer'})
        for (method, prefix), answer in self.routes.items():
            if method == key[0] and key[1].startswith(prefix):
                if isinstance(answer, int):
                    raise urllib.error.HTTPError(key[1], answer, 'error', Message(), None)
                return Response(*answer)
        raise AssertionError('unexpected call {}'.format(key))


def registry(routes):
    fake = FakeRegistry(routes)
    return ghcr.Registry('actor', 'secret-token', opener=fake), fake


V2 = 'https://ghcr.io/v2/mairie360/core-api/'


class ReadTest(unittest.TestCase):
    def test_tags_follow_the_pagination(self):
        reg, fake = registry({
            ('GET', V2 + 'tags/list?n=1000&last=b'): ({'tags': ['c']},),
            ('GET', V2 + 'tags/list?n=1000'): ({'tags': ['a', 'b']},
                                               {'Link': '</v2/mairie360/core-api/tags/list?n=1000&last=b>; rel="next"'}),
        })
        self.assertEqual(reg.tags(IMAGE), ['a', 'b', 'c'])
        token_call = fake.calls[0]
        self.assertIn('scope=repository%3Amairie360%2Fcore-api%3Apull', token_call[0][1])
        self.assertEqual(token_call[1]['Authorization'], 'Basic ' + base64.b64encode(b'actor:secret-token').decode())
        self.assertEqual(fake.calls[1][1]['Authorization'], 'Bearer bearer')

    def test_tags_of_a_missing_image_are_empty(self):
        reg, _ = registry({('GET', V2 + 'tags/list'): 404})
        self.assertEqual(reg.tags(IMAGE), [])

    def test_digest_and_missing_tag(self):
        reg, _ = registry({
            ('GET', V2 + 'manifests/1.0.0-dev.1'): ({'mediaType': ghcr.INDEX_TYPES[0], 'manifests': []},
                                                   {'Docker-Content-Digest': INDEX}),
            ('GET', V2 + 'manifests/nope'): 404,
        })
        self.assertEqual(reg.digest(IMAGE, '1.0.0-dev.1'), INDEX)
        self.assertIsNone(reg.digest(IMAGE, 'nope'))

    def test_revision_reads_the_label_of_the_platform_image(self):
        index = {'mediaType': ghcr.INDEX_TYPES[0], 'manifests': [
            {'digest': ATTEST, 'platform': {'os': 'unknown', 'architecture': 'unknown'},
             'annotations': {'vnd.docker.reference.type': 'attestation-manifest'}},
            {'digest': AMD64, 'platform': {'os': 'linux', 'architecture': 'amd64'}}]}
        reg, _ = registry({
            ('GET', V2 + 'manifests/1.0.0-dev.1'): (index, {'Docker-Content-Digest': INDEX}),
            ('GET', V2 + 'manifests/' + AMD64): ({'mediaType': ghcr.MANIFEST_TYPES[0], 'config': {'digest': CONFIG}},
                                                {'Docker-Content-Digest': AMD64}),
            ('GET', V2 + 'blobs/' + CONFIG): ({'config': {'Labels': {ghcr.REVISION_LABEL: 'abc'}}},),
        })
        self.assertEqual(reg.revision(IMAGE, '1.0.0-dev.1'), 'abc')

    def test_image_without_label(self):
        reg, _ = registry({
            ('GET', V2 + 'manifests/old'): ({'mediaType': ghcr.MANIFEST_TYPES[0], 'config': {'digest': CONFIG}},
                                           {'Docker-Content-Digest': AMD64}),
            ('GET', V2 + 'blobs/' + CONFIG): ({'config': {}},),
        })
        self.assertIsNone(reg.revision(IMAGE, 'old'))

    def test_an_image_outside_ghcr_is_refused(self):
        with self.assertRaises(ghcr.RegistryError):
            ghcr.repository('docker.io/library/postgres')

    def test_redirects_to_another_host_drop_the_token(self):
        import urllib.request
        handler = ghcr._StripAuthRedirect()
        request = urllib.request.Request(V2 + 'blobs/' + CONFIG, headers={'Authorization': 'Bearer x'})
        new = handler.redirect_request(request, None, 307, 'redirect', {}, 'https://pkg-containers.githubusercontent.com/x')
        self.assertFalse(new.has_header('Authorization'))
        same = handler.redirect_request(request, None, 307, 'redirect', {}, V2 + 'blobs/other')
        self.assertTrue(same.has_header('Authorization'))


class PlaceholderTest(unittest.TestCase):
    def test_the_tag_is_moved_onto_a_placeholder(self):
        reg, fake = registry({
            ('HEAD', V2 + 'blobs/' + ghcr.EMPTY_DIGEST): 404,
            ('POST', V2 + 'blobs/uploads/'): (b'', {'Location': '/v2/mairie360/core-api/blobs/uploads/u1'}),
            ('PUT', V2 + 'blobs/uploads/u1?digest=' + ghcr.EMPTY_DIGEST): (b'',),
            ('PUT', V2 + 'manifests/1.4.1-dev.3'): (b'', {'Docker-Content-Digest': INDEX}),
        })
        self.assertEqual(reg.move_tag_to_placeholder(IMAGE, '1.4.1-dev.3', 'released as 1.4.1'), INDEX)
        manifest = json.loads(fake.calls[-1][2])
        self.assertEqual(manifest['config']['digest'], ghcr.EMPTY_DIGEST)
        self.assertEqual(manifest['annotations']['com.mairie360.removed-tag'], '1.4.1-dev.3')
        self.assertIn('pull%2Cpush', [c for c in fake.calls if 'token?' in c[0][1]][0][0][1])

    def test_the_empty_blob_is_not_uploaded_twice(self):
        reg, fake = registry({
            ('HEAD', V2 + 'blobs/' + ghcr.EMPTY_DIGEST): (b'',),
            ('PUT', V2 + 'manifests/1.4.1-rc.3'): (b'', {'Docker-Content-Digest': INDEX}),
        })
        reg.move_tag_to_placeholder(IMAGE, '1.4.1-rc.3', 'released')
        self.assertFalse([c for c in fake.calls if c[0][0] == 'POST'])


if __name__ == '__main__':
    unittest.main()
