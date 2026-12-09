#!/usr/bin/env bash
# Run once as unitree on PC2. No robot process or camera service is started.
set -euo pipefail
project_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [[ ${1:-} == --help ]]; then
    echo 'Usage: bash deploy/setup_pc2_collector.sh [--check] [USERNAME]'
    echo 'Default username: collector. Run as unitree on PC2, with teleoperation stopped.'
    echo '--check validates the layout and prerequisites without creating an account or changing permissions.'
    echo 'Creates a normal account; makes code/environment read-only and hands runtime files to that account.'
    echo 'The account can modify its recordings, logs, HTTPS files and its own home; it is not a filesystem sandbox.'
    exit 0
fi
check_only=false
if [[ ${1:-} == --check ]]; then check_only=true; shift; fi
collector=${1:-collector}
if [[ $# -gt 1 || ! $collector =~ ^[a-z][a-z0-9_-]{0,30}$ || $collector == unitree || $collector == root ]]; then
    echo 'Choose a new normal username, for example collector; use --help.' >&2
    exit 2
fi
if [[ $(uname -m) != aarch64 || $(id -un) != unitree || $project_root != /home/unitree/Proj/Proj_PICO_G1-D ]]; then
    echo 'Run as unitree on ARM64 PC2 from /home/unitree/Proj/Proj_PICO_G1-D; do not run the whole script with sudo.' >&2
    exit 2
fi
for command in sudo adduser usermod passwd setfacl getfacl find ss; do
    if ! command -v "$command" >/dev/null; then
        echo "Missing command: $command. For setfacl/getfacl, install Ubuntu package acl first." >&2
        exit 2
    fi
done
runtime_prefix=/home/unitree/miniconda3/envs/pico_g1d
runtime_python="$runtime_prefix/bin/python"
parents=(/home/unitree /home/unitree/Proj /home/unitree/miniconda3 /home/unitree/miniconda3/envs)
runtime_dirs=("$project_root/.local/https" "$project_root/.local/recording_spool" "$project_root/logs/runtime")
cache_file="$project_root/deps/teleimager/cam_config_client.yaml"
cd "$project_root"

# Keep paths predictable: avoid granting rights through a relocated/symlinked tree.
"$runtime_python" - "$project_root" "$runtime_prefix" "${parents[@]}" <<'PY'
from pathlib import Path
import sys
from g1d_pico.config_paths import RECORDING_CONFIG
from g1d_pico.recording.runner import load_settings
from g1d_pico.runtime_logging.config import Settings

project = Path(sys.argv[1])
for value in sys.argv[1:]:
    path = Path(value)
    if not path.is_dir() or path.is_symlink():
        raise SystemExit(f'COLLECTOR ERROR Expected a real directory: {path}')
if Path(load_settings(RECORDING_CONFIG)['spool']) != project / '.local/recording_spool':
    raise SystemExit('COLLECTOR ERROR Custom recording spool: adapt permissions to that path before setup.')
if Settings.load().directory != project / 'logs/runtime':
    raise SystemExit('COLLECTOR ERROR Custom runtime log directory: adapt permissions to that path before setup.')
for relative in ('.local', '.local/install', '.local/https', '.local/recording_spool',
                 'logs', 'logs/runtime', 'deps/teleimager/cam_config_client.yaml',
                 '.local/control_session.lock'):
    path = project / relative
    if path.resolve() != path:
        raise SystemExit(f'COLLECTOR ERROR Runtime path must not be a symlink: {path}')
print('COLLECTOR PREFLIGHT Project, Python and data paths OK.')
PY

if [[ -n $(ss -H -ltn 'sport = :8012') ]]; then
    echo 'COLLECTOR ERROR Finish the current teleoperation/recording normally before setup.' >&2
    exit 2
fi
marker="$project_root/.local/install/collector-$collector.uid"
if id "$collector" >/dev/null 2>&1; then
    if [[ ! -f "$marker" || $(cat "$marker") != "$(id -u "$collector")" ]]; then
        echo "COLLECTOR ERROR Existing account $collector was not created by this setup; it will not be changed." >&2
        exit 2
    fi
fi
if $check_only; then
    echo "COLLECTOR CHECK OK; selected account=$collector. No account or permission changes made."
    exit 0
fi

sudo -v
umask 077
mkdir -p "$project_root/.local/install"
backup=$(mktemp -d "$project_root/.local/install/collector-permissions.XXXXXX")
# Capture ownership, modes, access/default ACLs before changes. Never follow links.
sudo getfacl -p "${parents[@]}" > "$backup/permissions.acl"
for parent in "${parents[@]}"; do
    sudo find "$parent" -mindepth 1 -maxdepth 1 ! -type l -exec getfacl -p -- {} + >> "$backup/permissions.acl"
done
sudo getfacl -R -P -p "$project_root" "$runtime_prefix" >> "$backup/permissions.acl"
echo "COLLECTOR PERMISSION BACKUP $backup/permissions.acl"

if ! id "$collector" >/dev/null 2>&1; then
    sudo adduser --disabled-password --gecos 'PICO data collection' "$collector"
    id -u "$collector" > "$marker"
fi
# A fresh dedicated account needs no supplemental administrative/device groups.
# Cameras remain in the existing root-managed service; control uses normal UDP.
sudo usermod -G '' "$collector"
if [[ $(id -gn "$collector") != "$collector" || $(id -u "$collector") == 0 ]]; then
    echo 'COLLECTOR ERROR Unexpected primary group or UID; refusing to grant project access.' >&2
    exit 2
fi
if LC_ALL=C sudo -l -U "$collector" > "$backup/sudo-check.txt" 2>&1; then
    cat "$backup/sudo-check.txt"
    echo 'COLLECTOR ERROR Existing sudo policy grants this account commands. Review that policy before proceeding.' >&2
    exit 2
elif ! grep -q 'not allowed to run sudo' "$backup/sudo-check.txt"; then
    cat "$backup/sudo-check.txt"
    echo 'COLLECTOR ERROR Could not verify sudo policy; no project access granted.' >&2
    exit 2
fi

# Search-only access to ancestors; deny the user's other existing direct entries.
# Default denial also covers newly created entries. Public system files elsewhere
# still follow normal Linux permissions: this is not a chroot or sandbox.
for parent in "${parents[@]}"; do
    sudo find "$parent" -mindepth 1 -maxdepth 1 ! -type l \
        -exec setfacl -m "u:$collector:---" -- {} +
    sudo setfacl -m "u:$collector:--x,d:u:$collector:---" "$parent"
done
sudo setfacl -R -P -m "u:$collector:rX" "$project_root" "$runtime_prefix"
sudo find "$project_root" "$runtime_prefix" -type d \
    -exec setfacl -m "d:u:$collector:r-x" -- {} +

# Ownership is necessary: the HTTPS helper deliberately chmods its directory 700,
# and the runtime logger creates mode-600 files. ACL write access alone is not enough.
sudo mkdir -p "${runtime_dirs[@]}"
for directory in "${runtime_dirs[@]}"; do
    sudo chown -hR -P "$collector:$collector" "$directory"
    sudo chmod u+rwx "$directory"
done
sudo touch "$project_root/.local/control_session.lock"
sudo setfacl -m "u:$collector:rw-" "$project_root/.local/control_session.lock"
# The TLS helper creates backups alongside https/. Sticky bit protects existing
# SDK/install directories owned by unitree against rename/removal by collector.
sudo setfacl -m "u:$collector:rwx" "$project_root/.local"
sudo chmod +t "$project_root/.local"
# TeleImager caches configuration in this single data file; its Python stays read-only.
sudo touch "$cache_file"
sudo setfacl -m "u:$collector:rw-" "$cache_file"
# Permission snapshots can include names from private directories.
sudo setfacl -m "u:$collector:---" "$project_root/.local/install"

# Check permissions and imports under the real new UID, without starting control
# or opening a camera. A first-install failure leaves the new password locked;
# rerunning setup does not lock an existing account created by this script.
sudo -H -u "$collector" env PYTHONDONTWRITEBYTECODE=1 \
    "$runtime_python" "$project_root/deploy/check_pc2_collector.py" "$collector"

echo "Set a separate login password for $collector (do not reuse/share the unitree password):"
sudo passwd "$collector"
echo "COLLECTOR READY Account=$collector; ordinary login, read-only code/environment, writable runtime data."
echo 'Use this account for daily collection; keep unitree for maintenance. Do not alternate runtime file owners.'
echo "After login: export PICO_G1D_PYTHON=$runtime_python"
echo "Then: cd $project_root"
echo 'Preview: bash deploy/run_pc2_base.sh --camera-only'
echo 'Recording: bash deploy/record_pc2.sh --instruction "task description" -- --with-hands'
