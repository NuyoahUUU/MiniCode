"""Pinned, answer-free VALIDATION view; full CI keeps the full dataset loader."""
import hashlib
import json
import os
from pathlib import Path

from minicode.eval.coding_benchmark_v2 import TASK_RECORDS, Split
from minicode.eval.contracts import validate_eval_case
from minicode.eval.dataset_loader import (
    LoadedEvalDataset, LoadedFixtureFile, MAX_MANIFEST_BYTES, MAX_FIXTURE_FILE_BYTES,
    _open_root_directory, _read_relative_file, _decode_manifest,
    compute_dataset_content_sha256,
)

VIEW = Path(__file__).resolve().parents[2] / 'evals/pilots/validation-inputs-v1.json'
VIEW_SHA256 = 'ac721ac4cea02f886df60b1c07e43d470b023e113d1d056fa61cdd6c1047420b'
SOURCE_DATASET_SHA256 = 'bb67b047631b6d63decd39b31439db2e6cb0edbfc807a4db532bd01f15bacc83'


def load_pilot_dataset(manifest_path):
    """Read only pinned metadata and authorized fixtures, never cases.jsonl.

    The view has its own content digest. The source manifest digest is a binding
    to the frozen full benchmark, not a claim of rechecking held-out contents.
    """
    raw = VIEW.read_bytes()
    if hashlib.sha256(raw).hexdigest() != VIEW_SHA256:
        raise ValueError('pilot_view_digest_mismatch')
    view = json.loads(raw)
    path = Path(manifest_path).absolute()
    fd = _open_root_directory(path.parent)
    try:
        manifest_raw = _read_relative_file(fd, path.name, limit=MAX_MANIFEST_BYTES, label='manifest')
        if hashlib.sha256(manifest_raw).hexdigest() != view['source_manifest_sha256']:
            raise ValueError('pilot_source_manifest_mismatch')
        source = _decode_manifest(manifest_raw)
        if source.dataset_content_sha256 != SOURCE_DATASET_SHA256:
            raise ValueError('pilot_source_dataset_mismatch')
        cases = tuple(validate_eval_case(c) for c in view['cases'])
        allowed = {r.case_id for r in TASK_RECORDS if r.split is Split.VALIDATION}
        if {c.case_id for c in cases} != allowed or len(cases) != len(allowed):
            raise ValueError('pilot_validation_set_mismatch')
        if any(c.offline_plan for c in cases):
            raise ValueError('pilot_reference_plan_forbidden')
        files = []
        for entry in view['files']:
            relative = entry['path']
            if not any(relative.startswith(c.fixture_ref + '/') for c in cases):
                raise ValueError('pilot_fixture_not_authorized')
            content = _read_relative_file(fd, source.fixture_root + '/' + relative,
                limit=MAX_FIXTURE_FILE_BYTES, label='fixture')
            digest = hashlib.sha256(content).hexdigest()
            if digest != entry['sha256'] or len(content) != entry['size']:
                raise ValueError('pilot_fixture_digest_mismatch')
            files.append(LoadedFixtureFile(relative, content, len(content), digest))
    finally:
        os.close(fd)
    cases_bytes = b''.join((json.dumps(c, ensure_ascii=False, sort_keys=True) + '\n').encode()
        for c in view['cases'])
    manifest = source.model_copy(update={'case_count': len(cases)})
    digest = compute_dataset_content_sha256(manifest, cases_bytes=cases_bytes, fixture_files=files)
    manifest = manifest.model_copy(update={'dataset_content_sha256': digest})
    return LoadedEvalDataset(path.parent, manifest, cases, tuple(files), digest, cases_bytes)
