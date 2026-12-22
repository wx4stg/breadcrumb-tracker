#!/usr/bin/env python3
# Log raspberry pi location
# Created 20 December 2026 by Sam Gardner <sam@wx4stg.com>

import logging
import os
import shlex
import subprocess
from datetime import datetime as dt, UTC

# Parameters
SOURCE_FILE = ''
TARGET_USER = ''
TARGET_HOST = ''
TARGET_DEST_DIR = ''
DEST_NAME_FORMAT = '%Y%m%d_%H%M%S.parquet'
CONNECT_TIMEOUT = 10  # seconds
DELAY_SECONDS = 15
LAST_SYNC = '/home/stgardner4/breadcrumb-tracker/.last_sync'
SSH_OPTIONS = ['-o', 'BatchMode=yes',
            '-o', f'ConnectTimeout={CONNECT_TIMEOUT}',
            '-o', 'StrictHostKeyChecking=accept-new']

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s: %(message)s')
log = logging.getLogger('breadcrumb-sync')


def run(cmd, timeout=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.warning('Timed out: %s', ' '.join(cmd))
        return subprocess.CompletedProcess(cmd, 1, '', 'timeout')


def target_reachable():
    result = run(['ping', '-c', '1', '-W', str(CONNECT_TIMEOUT), TARGET_HOST], timeout=CONNECT_TIMEOUT + 5)
    return result.returncode == 0


def copy_to_target():
    dest = f'{TARGET_DEST_DIR}/{dt.now(UTC).strftime(DEST_NAME_FORMAT)}'
    tmp = f'{dest}.partial'
    target = f'{TARGET_USER}@{TARGET_HOST}'

    result = run(['scp', '-q', *SSH_OPTIONS, SOURCE_FILE, f'{target}:{shlex.quote(tmp)}'], timeout=600)
    if result.returncode != 0:
        log.warning('scp failed: %s', result.stderr.strip())
        return None

    result = run(['ssh', *SSH_OPTIONS, target, f'mv -f {shlex.quote(tmp)} {shlex.quote(dest)}'], timeout=60)
    if result.returncode != 0:
        log.warning('Rename on target failed: %s', result.stderr.strip())
        return None
    return dest


if __name__ == '__main__':
    # Get last modified time of the parquet to sync
    st = os.stat(SOURCE_FILE)
    file_modified = f"{st.st_mtime_ns}:{st.st_size}"
    # Get last time the file was synced
    if os.path.exists(LAST_SYNC):
        with open(LAST_SYNC) as f:
            last_sync_info = f.read().strip()
    else:
        last_sync_info = None
    # Don't sync if there's no change since the last sync
    if file_modified == last_sync_info:
        exit()
    # Don't sync if the file was modified recently enough that it might still be being written
    if dt.now(UTC).timestamp() - os.path.getmtime(SOURCE_FILE) < DELAY_SECONDS:
        exit()
    # Don't sync if the target is not reachable
    if not target_reachable():
        exit()

    log.info('Target reachable and file changed; copying to %s', TARGET_HOST)
    dest = copy_to_target()
    if dest:
        with open(LAST_SYNC, 'w') as f:
                f.write(str(file_modified))
        log.info('Copied %s to %s:%s', SOURCE_FILE, TARGET_HOST, dest)
