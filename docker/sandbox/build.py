"""Build a local sandbox image from an explicit source-only context."""
from pathlib import Path
import hashlib
import io
import os
import subprocess
import tarfile

root=Path(__file__).resolve().parents[2]
buf=io.BytesIO()
with tarfile.open(fileobj=buf,mode='w:gz',format=tarfile.USTAR_FORMAT) as archive:
    archive.add(root/'docker/sandbox/Dockerfile',arcname='Dockerfile')
    oracle_modules={'__init__.py','contracts.py','coding_contracts.py','coding_fixtures.py',
        'coding_oracle.py','isolated_oracle.py','isolated_oracle_worker.py',
        'dataset_loader.py','fixtures.py','p1c3_fixtures.py'}
    for path in sorted((root/'minicode').rglob('*.py')):
        relative=path.relative_to(root)
        if relative.parts[1]=='llm':
            continue
        if relative.parts[1]=='eval':
            if path.name not in oracle_modules:
                continue
            if path.name=='__init__.py':
                # Image-only minimal namespace; do not package the host's eager
                # research exports or its candidate pool/scripted provider.
                data=b'"""Isolated tool/Oracle namespace; research artifacts excluded."""\n'
                entry=tarfile.TarInfo(relative.as_posix()); entry.size=len(data)
                archive.addfile(entry,io.BytesIO(data))
                continue
        archive.add(path,arcname=relative.as_posix())
# Prefer BuildKit normally. Local-only rebuilds may explicitly select the
# legacy builder when registry metadata access is unavailable.
raise SystemExit(subprocess.run(['docker','build','--pull=false','-f','Dockerfile',
    '-t','minicode-sandbox:phase26','-'],input=buf.getvalue(),cwd=root).returncode)
