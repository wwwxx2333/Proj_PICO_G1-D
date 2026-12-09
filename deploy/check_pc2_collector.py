"""Validate collector permissions/imports; no network or robot commands."""

import os
from pathlib import Path
import pwd
import stat
import sys
import tempfile


def check():
    name = sys.argv[1]
    if pwd.getpwuid(os.getuid()).pw_name != name or os.getuid() == 0:
        raise RuntimeError('Run this check as the selected ordinary collector account')
    project = Path(__file__).resolve().parents[1]
    # Direct execution uses deploy/ as sys.path[0]. Read only this known project.
    sys.path.insert(0, str(project))
    runtime_prefix = Path('/home/unitree/miniconda3/envs/pico_g1d')
    protected = [Path('/home/unitree'), Path('/home/unitree/Proj'),
                 Path('/home/unitree/miniconda3'), Path('/home/unitree/miniconda3/envs'),
                 Path('/home/unitree/unitree_eai_environment'), project, runtime_prefix,
                 project / 'deploy', project / 'deploy/run_pc2_base.sh',
                 project / 'g1d_pico/input.py', project / 'config/recording.jsonc',
                 project / 'bridge/build-arm64', project / 'deps/teleimager/src',
                 project / '.local/sdk2-arm64', project / '.local/sdk2-build-arm64',
                 project / '.local/install']
    for path in protected:
        if os.access(path, os.W_OK):
            raise RuntimeError(f'Unexpected write access to protected path: {path}')
    cache_file = project / 'deps/teleimager/cam_config_client.yaml'
    code_roots = [project / name for name in ('deploy', 'g1d_pico', 'config', 'bridge',
                                             'assets', 'third_party', 'deps', '.local/sdk2-arm64',
                                             '.local/sdk2-build-arm64')]
    code_roots.append(runtime_prefix)
    for root in code_roots:
        for parent, directories, files in os.walk(root, followlinks=False):
            for path in [Path(parent), *(Path(parent) / name for name in directories + files)]:
                if path != cache_file and os.access(path, os.W_OK):
                    raise RuntimeError(f'Unexpected writable code/environment entry: {path}')
    for relative in ('deploy/run_pc2_base.sh', 'g1d_pico/input.py',
                     'config/recording.jsonc', 'assets/g1d/g1_d.urdf'):
        path = project / relative
        if not os.access(path, os.R_OK):
            raise RuntimeError(f'Cannot read project file: {path}')
    runtime_parent = (project / '.local').stat()
    if runtime_parent.st_uid == os.getuid() or not runtime_parent.st_mode & stat.S_ISVTX:
        raise RuntimeError('Runtime parent must have its sticky bit set')
    for child in (project / '.local').iterdir():
        if child.name.startswith('https-backup-') or child.name in ('https', 'recording_spool'):
            continue
        if child.stat(follow_symlinks=False).st_uid == os.getuid():
            raise RuntimeError(f'Collector owns unexpected runtime parent entry: {child}')
    for relative in ('.local/https', '.local/recording_spool', 'logs/runtime'):
        path = project / relative
        if path.stat().st_uid != os.getuid():
            raise RuntimeError(f'Runtime directory must belong to collector: {path}')
        with tempfile.TemporaryDirectory(prefix='.permission-check-', dir=path) as temporary:
            test_file = Path(temporary) / 'write-test'
            test_file.write_text('permission check\n')
            test_file.chmod(0o600)
    if not os.access(cache_file, os.W_OK):
        raise RuntimeError('Camera configuration cache file is not writable')

    import numpy
    import cv2
    import zmq
    import casadi
    from pinocchio import casadi as cpin
    from televuer.televuer import TeleVuer
    from teleimager.image_client import ImageClient
    from g1d_pico.recording.storage import FileLock
    with FileLock(project / '.local/control_session.lock'):
        with FileLock(project / '.local/recording_spool/.lock'):
            pass
    print('COLLECTOR CHECK OK: protected code, writable runtime files, imports and locks.')


if __name__ == '__main__':
    try:
        check()
    except Exception as exc:
        raise SystemExit(f'COLLECTOR CHECK ERROR: {exc}') from exc
