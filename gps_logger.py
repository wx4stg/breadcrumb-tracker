#!/usr/bin/env python3
# Log GPS data to CSV files, compress previously logged data into parquet, and sync it to an SSH target
# Created 25 May 2025 by Sam Gardner <sam@wx4stg.com>

import gpsd
import pandas as pd

import hashlib
import shlex
import subprocess
from os import path, remove
from datetime import datetime as dt, UTC, timedelta
from time import sleep, time
from glob import glob

# Sync parameters. Leave TARGET_HOST empty to turn syncing off.
TARGET_USER = ''
TARGET_HOST = ''
TARGET_DEST_DIR = ''
DEST_NAME_FORMAT = '%Y%m%d_%H%M%S.parquet'
CONNECT_TIMEOUT = 10
SYNC_TIMER = 60
SSH_OPTIONS = ['-o', 'BatchMode=yes',
            '-o', f'ConnectTimeout={CONNECT_TIMEOUT}',
            '-o', 'StrictHostKeyChecking=accept-new']


def write_header():
    filename = dt.now(UTC).strftime('%Y%m%d_%H%M%S.csv')
    with open(filename, 'w') as f:
        f.write('time,latitude,longitude,altitude\n')
    return filename

def compress_old():
    now = dt.now(UTC)
    current_files = glob('*.csv')
    if not current_files:
        return
    if path.exists('old.parquet'):
        all_data = pd.read_parquet('old.parquet')
    else:
        all_data = pd.DataFrame(columns=['time', 'latitude', 'longitude', 'altitude'])
    for file in current_files:
        this_data = pd.read_csv(file, parse_dates=['time'])
        all_data = pd.concat([all_data, this_data])
    all_data = all_data[all_data['time'] > now - timedelta(days=30)]
    all_data.to_parquet('old.parquet', index=False, compression='brotli')
    [remove(cf) for cf in current_files]


def run(cmd, timeout=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"{dt.now(UTC).isoformat()}: Timed out: {' '.join(cmd)}")
        return subprocess.CompletedProcess(cmd, 1, '', 'timeout')


def target_reachable():
    result = run(['ping', '-c', '1', '-W', '1', TARGET_HOST], timeout=5)
    return result.returncode == 0


def copy_to_target():
    dest = f'{TARGET_DEST_DIR}/{dt.now(UTC).strftime(DEST_NAME_FORMAT)}'
    tmp = f'{dest}.partial'
    target = f'{TARGET_USER}@{TARGET_HOST}'

    result = run(['scp', '-q', *SSH_OPTIONS, 'old.parquet', f'{target}:{shlex.quote(tmp)}'], timeout=600)
    if result.returncode != 0:
        print(f"{dt.now(UTC).isoformat()}: scp failed: {result.stderr.strip()}")
        return None

    result = run(['ssh', *SSH_OPTIONS, target, f'mv -f {shlex.quote(tmp)} {shlex.quote(dest)} && {{ sha256sum {shlex.quote(dest)} 2>/dev/null || shasum -a 256 {shlex.quote(dest)}; }}'], timeout=60)
    if result.returncode != 0:
        print(f"{dt.now(UTC).isoformat()}: Rename on target failed: {result.stderr.strip()}")
        return None
    with open('old.parquet', 'rb') as f:
        if result.stdout.split()[0] != hashlib.file_digest(f, 'sha256').hexdigest():
            print(f"{dt.now(UTC).isoformat()}: Copy at {TARGET_HOST}:{dest} does not match old.parquet")
            return None
    return dest


if __name__ == '__main__':
    gps_fix = False
    gpsd.connect()
    while not gps_fix:
        packet = gpsd.get_current()
        if packet.mode >= 2:
            gps_fix = True
        else:
            print(f"{dt.now(UTC).isoformat()}: Waiting for GPS fix...")
            sleep(5)
    compress_old()
    filename = None
    last_sync = 0
    while True:
        sleep_time = 5 - (time() % 5)
        sleep(sleep_time)
        try:
            packet = gpsd.get_current()
            lat, lon = packet.position()
            alt = packet.altitude()
            timestamp = dt.now(UTC).replace(microsecond=0).isoformat()
            if filename is None:
                filename = write_header()
            with open(filename, 'a') as f:
                f.write(f'{timestamp},{lat},{lon},{alt}\n')
        except (gpsd.NoFixError, AttributeError):
            # GPS fix lost or not available, wait for the next loop to try again
            print(f"{dt.now(UTC).isoformat()}: Waiting for GPS fix...")
        # Every SYNC_TIMER seconds, if the target is online, send it everything logged so far
        if time() - last_sync >= SYNC_TIMER:
            last_sync = time()
            try:
                if target_reachable():
                    compress_old()
                    filename = None  # the current CSV was just compressed; start a new one
                    if path.exists('old.parquet'):
                        dest = copy_to_target()
                        if dest:
                            remove('old.parquet')
                            print(f"{dt.now(UTC).isoformat()}: Copied old.parquet to {TARGET_HOST}:{dest} and deleted it from the Pi")
            except Exception as e:
                print(f"{dt.now(UTC).isoformat()}: Sync failed: {e}")
