"""下载并校验浏览器依赖，写入本地 static/vendor；页面运行不依赖 CDN。"""
import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / 'app/static/vendor'


def main():
    packages = {
        'marked': {'lib/marked.esm.js': 'marked.js'},
        'dompurify': {'dist/purify.min.js': 'purify.min.js'},
        '@highlightjs/cdn-assets': {'highlight.min.js': 'highlight.min.js',
                                   'styles/github-dark.min.css': 'highlight.css'},
    }
    VENDOR.mkdir(parents=True, exist_ok=True)
    manifest = []
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        for name, files in packages.items():
            response = client.get(f'https://registry.npmjs.org/{name}/latest')
            response.raise_for_status()
            metadata = response.json()
            response = client.get(metadata['dist']['tarball'])
            response.raise_for_status()
            archive = response.content
            integrity = metadata['dist'].get('integrity')
            if integrity:
                algorithm, expected = integrity.split('-', 1)
                actual = base64.b64encode(hashlib.new(algorithm, archive).digest()).decode()
                if actual != expected:
                    raise ValueError(f'{name} 校验失败')
            with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as package:
                for source, target in files.items():
                    (VENDOR / target).write_bytes(package.extractfile('package/' + source).read())
                license_file = next((member for member in package.getmembers()
                                     if member.name.split('/')[-1].lower() in ('license', 'license.md', 'license.txt')), None)
                if license_file:
                    label = name.replace('@', '').replace('/', '-')
                    (VENDOR / f'{label}.LICENSE.txt').write_bytes(package.extractfile(license_file).read())
            manifest.append({'package': name, 'version': metadata['version'],
                             'source': metadata['dist']['tarball'], 'integrity': integrity})
            print(name, metadata['version'], 'downloaded and verified', flush=True)
        metadata = client.get('https://registry.npmjs.org/playwright-core/latest').json()
    (VENDOR / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    package = {'name': 'edu-rag-web', 'private': True, 'type': 'module',
               'scripts': {'test': 'node --test tests/frontend.test.mjs',
                           'test:browser': 'node tests/browser_integration.mjs'},
               'devDependencies': {'playwright-core': metadata['version']}}
    (ROOT / 'package.json').write_text(json.dumps(package, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
