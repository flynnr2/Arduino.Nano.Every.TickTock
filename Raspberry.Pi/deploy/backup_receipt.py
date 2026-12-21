#!/usr/bin/env python3
"""Accept an administrator's bounded off-device verification receipt only."""
from datetime import datetime, timezone
import grp
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile

if len(sys.argv)!=1 or os.geteuid()!=0:
    raise SystemExit('Run the fixed receipt command as administrator without arguments')
raw=sys.stdin.buffer.read(65537)
if len(raw)>65536:
    raise SystemExit('Backup receipt too large')
value=json.loads(raw)
if (not isinstance(value,dict) or value.get('state')!='verified'
        or value.get('schema')=='pendulum-component-backup.v1' or 'scopes' in value
        or value.get('hostname')!=socket.gethostname()
        or value.get('recovery_check')!='hashes+sqlite+enriched-records+analysis-offsets'
        or not re.fullmatch('[a-f0-9]{8,64}',str(value.get('snapshot_id','')))
        or not re.fullmatch('[a-f0-9]{64}',str(value.get('manifest_sha256','')))):
    raise SystemExit('Invalid backup verification receipt')
if 'replay_retirement_token' in value:
    token = value['replay_retirement_token']
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token):
        raise SystemExit('Invalid replay retirement token')
now=datetime.now(timezone.utc)
verified=datetime.fromisoformat(value['verified_utc'])
boundary=datetime.fromisoformat(value['snapshot_boundary_utc'])
if verified.tzinfo is None or boundary.tzinfo is None or not boundary<=verified<=now or (now-verified).total_seconds()>3600:
    raise SystemExit('Backup receipt has stale or invalid times')
root=Path('/var/lib/pendulum')
if root.is_symlink() or not root.is_dir():
    raise SystemExit('Invalid managed state directory')
fd,name=tempfile.mkstemp(prefix='.backup-status-',dir=root)
try:
    with os.fdopen(fd,'w') as stream:
        os.fchown(stream.fileno(),0,grp.getgrnam('pendulum').gr_gid)
        os.fchmod(stream.fileno(),0o640)
        stream.write(json.dumps(value,indent=2)+'\n');stream.flush();os.fsync(stream.fileno())
    os.replace(name,root/'backup-status.json')
    directory=os.open(root,os.O_RDONLY)
    try: os.fsync(directory)
    finally: os.close(directory)
finally:
    if os.path.exists(name): os.unlink(name)
print('Verified off-device backup receipt recorded.')
