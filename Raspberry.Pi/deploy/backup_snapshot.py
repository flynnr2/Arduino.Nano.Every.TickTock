#!/usr/bin/env python3
"""Root-owned read-only backup stream; no application imports or source changes.

Storage retention is locked, acquisition continues, SQLite uses pinned snapshots,
active recording families use their persisted durable-prefix manifest. The caller
must verify the stream and publish a result only after off-device restoration.
"""
import datetime, fcntl, hashlib, io, json, os, pathlib, pwd, re, select, shutil, socket, sqlite3, stat, subprocess, sys, tarfile, tempfile, time
from contextlib import closing, contextmanager

@contextmanager
def pinned_sqlite_source(path):
    """Create/pin WAL sidecars as the source owner, then resume root backup work.

    This fixed helper is single-threaded. Even a read-only SQLite connection
    can create WAL/SHM files during its first read; root must not own those new
    files when the normal application next opens the database.
    """
    info=path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode): raise RuntimeError('Unexpected SQLite source type')
    original_uid,original_gid=os.geteuid(),os.getegid()
    src=None
    try:
        try:
            if original_uid==0:
                os.setegid(info.st_gid)
                os.seteuid(info.st_uid)
            src=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)
            src.execute('BEGIN')
            src.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
        finally:
            if original_uid==0:
                try: os.seteuid(original_uid)
                finally: os.setegid(original_gid)
        yield src
    finally:
        if src is not None: src.close()

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def inventory(roots):
    """Inventory again after the early transfer: capture may create/rotate files."""
    paths=set()
    for root in roots:
        if not root.exists(): continue
        if root.is_symlink(): raise RuntimeError('Unexpected root symlink: '+str(root))
        for folder,dirs,files in os.walk(root,followlinks=False):
            dirs.sort();files.sort()
            for name in dirs+files:
                path=pathlib.Path(folder)/name
                if path.is_symlink() or path.is_file(): paths.add(path)
    return sorted(paths)


def fingerprint(info):
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,
            info.st_mode,info.st_uid,info.st_gid)


def recording_manifests(root):
    if root.is_symlink(): raise RuntimeError('Unexpected recording root symlink')
    result={}
    for path in sorted(root.glob('*/segment-*/manifest.json')):
        if any(member.is_symlink() for member in (path,path.parent,path.parent.parent)):
            raise RuntimeError('Unexpected recording manifest symlink')
        result[path]=path.read_bytes()
    return result


NANO_FILES = {'RAW.jsonl', 'PCPS.CSV', 'PCSW.CSV', 'PI.CSV', 'SUMMARY.CSV', 'STS.CSV'}
ANALYSIS_JOURNAL = 'ANALYSIS.jsonl'


def archive_package_files(directory, identity, kind):
    acknowledgement = directory / 'archive.json'
    if any(p.is_symlink() for p in (directory.parent, directory, acknowledgement)):
        raise RuntimeError('Unexpected ' + kind + ' archive symlink')
    if not acknowledgement.is_file():
        raise RuntimeError('Missing ' + kind + ' archive acknowledgement: ' + str(acknowledgement))
    metadata = json.loads(acknowledgement.read_bytes())
    members = metadata.get('files') if isinstance(metadata, dict) else None
    if (not isinstance(members, dict) or metadata.get('format_version') != 2
            or metadata.get('kind') != kind or metadata.get('id') != identity.as_posix()):
        raise RuntimeError('Invalid ' + kind + ' archive acknowledgement: ' + str(acknowledgement))
    return members


def early_recording_files(data,archive,open_directories):
    """Only explicit closed-publication evidence can precede the live boundary.

    The caller holds the shared retention lock. Null-closed legacy/interrupted
    segments and all lifecycle/configuration/state files wait for the late pass.
    FD inactivity alone is never an immutability declaration.
    """
    selected={}
    if archive.is_symlink(): raise RuntimeError('Unexpected recording root symlink')
    replay_root=archive/'.replay'
    if replay_root.is_symlink(): raise RuntimeError('Unexpected replay archive root symlink')
    def select(member):
        if member.is_symlink(): raise RuntimeError('Unexpected closed evidence symlink')
        if member.exists():
            info=member.lstat()
            if not stat.S_ISREG(info.st_mode): raise RuntimeError('Unexpected closed evidence type')
            selected[member]=fingerprint(info)
    for path, raw in recording_manifests(data).items():
        manifest = json.loads(raw)
        if not manifest.get('closed_utc') or path.parent in open_directories:
            continue
        files = manifest.get('files')
        # Historical local recordings without an inventory are copied late.
        if not isinstance(files, dict):
            continue
        select(path)
        for name in files:
            if not isinstance(name, str) or '/' in name or name in ('.', '..'):
                raise RuntimeError('Invalid closed evidence name')
            if name in NANO_FILES | {ANALYSIS_JOURNAL}:
                select(path.parent / name)
                select(path.parent / (name + '.gz'))
    allowed_nano = NANO_FILES | {name + '.gz' for name in NANO_FILES} | {'manifest.json'}
    for directory in sorted(archive.glob('*/segment-*')):
        identity = directory.relative_to(archive)
        members = archive_package_files(directory, identity, 'nano')
        logical = {name.removesuffix('.gz') for name in members}
        if ('manifest.json' not in members or not members.keys() <= allowed_nano or len(logical) != len(members)
                or {path.name for path in directory.iterdir()} != set(members) | {'archive.json'}):
            raise RuntimeError('Invalid Nano archive package members: ' + str(directory))
        for name in members:
            select(directory / name)
    for directory in sorted(replay_root.glob('*/segment-*')):
        identity = directory.relative_to(replay_root)
        members = archive_package_files(directory, identity, 'replay')
        if (len(members) != 1 or not members.keys() <= {ANALYSIS_JOURNAL, ANALYSIS_JOURNAL + '.gz'}
                or not {path.name for path in directory.iterdir()} <= set(members) | {'archive.json'}):
            raise RuntimeError('Invalid replay archive package members: ' + str(directory))
        select(directory / next(iter(members)))
    return selected



APPLICATION_ROOT = pathlib.Path('/opt/pendulum')
SNAPSHOT_LOCK = pathlib.Path('/usr/local/lib/pendulum-backup/snapshot.lock')
SNAPSHOT_BUSY_EXIT = 75
REUSE_REQUEST_LIMIT = 16 * 1024 * 1024
REUSE_ENTRY_LIMIT = 100000


def validate_reuse(reuse):
    """Client hints never authorize arbitrary reads or replace source hashing."""
    if not isinstance(reuse, dict) or len(reuse) > REUSE_ENTRY_LIMIT:
        raise ValueError('Invalid closed-recording reuse inventory')
    for name, value in reuse.items():
        path = pathlib.PurePosixPath(name) if isinstance(name, str) else None
        if (path is None or not name or len(name) > 4096 or path.is_absolute()
                or '..' in path.parts or path.as_posix() != name or name == '.'
                or not isinstance(value, dict) or set(value) != {'bytes', 'sha256'}
                or type(value['bytes']) is not int or value['bytes'] < 0
                or not isinstance(value['sha256'], str)
                or re.fullmatch('[a-f0-9]{64}', value['sha256']) is None):
            raise ValueError('Invalid closed-recording reuse entry')
    return reuse


def read_reuse_request(stream, *, transport_timeout=None):
    """Read optional bounded JSON; legacy SSH clients need not close stdin.

    New clients send JSON or EOF immediately. The short initial readiness wait
    preserves old clients that inherited an interactive stdin; a partial request
    must finish within a separate bounded transport deadline.
    """
    if transport_timeout is None:
        raw = stream.read(REUSE_REQUEST_LIMIT + 1)
    else:
        if stream.isatty():
            return {}
        fd = stream.fileno()
        if not select.select([fd], [], [], 1.0)[0]:
            return {}
        deadline = time.monotonic() + transport_timeout
        chunks = []; size = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise ValueError('Closed-recording reuse request timed out')
            block = os.read(fd, min(65536, REUSE_REQUEST_LIMIT + 1 - size))
            if not block:
                break
            chunks.append(block); size += len(block)
            if size > REUSE_REQUEST_LIMIT:
                raise ValueError('Closed-recording reuse request is too large')
        raw = b''.join(chunks)
    if len(raw) > REUSE_REQUEST_LIMIT:
        raise ValueError('Closed-recording reuse request is too large')
    if not raw.strip():
        return {}
    try:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Duplicate closed-recording reuse key')
                result[key] = value
            return result
        request = json.loads(raw, object_pairs_hook=unique_pairs)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError('Invalid closed-recording reuse JSON') from error
    if (not isinstance(request, dict) or set(request) != {'version', 'reuse'}
            or type(request['version']) is not int or request['version'] != 1):
        raise ValueError('Unsupported closed-recording reuse request')
    return validate_reuse(request['reuse'])



@contextmanager
def snapshot_admission():
    """Admit one full or component stream before it can create scratch."""
    directory = os.open(SNAPSHOT_LOCK.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise RuntimeError('Backup helper directory must be owned by the helper user and not writable by others')
        # Never truncate, replace, or unlink this inode. It is shared by both helpers.
        fd = os.open(SNAPSHOT_LOCK.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError('Backup snapshot lock must be an owner-only regular file')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another backup snapshot is in progress on this host.', file=sys.stderr, flush=True)
            raise SystemExit(SNAPSHOT_BUSY_EXIT) from None
        yield


@contextmanager
def application_snapshot_lock():
    """Share the existing installer lock without creating or replacing its inode.

    Preparation and all managed activation routes hold this inode exclusively.
    Acquire it before the storage lock, keep app files in the late snapshot pass,
    and fail rather than wait behind a release being prepared or activated.
    """
    if APPLICATION_ROOT.is_symlink():
        raise RuntimeError('Application root must not be a symbolic link')
    path = APPLICATION_ROOT / 'install.lock'
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError('Application installation lock must be a root-owned regular file without group/world writes')
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Application installation in progress; retry backup') from error
        def same_inode():
            current = path.lstat()
            if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise RuntimeError('Application installation lock changed during backup')
        same_inode()
        yield
        same_inode()


def validate_storage_roots(config_path,data,archive):
    config=json.loads(config_path.read_text())
    if pathlib.Path(config['data_dir'])!=data or pathlib.Path(config['archive_dir'])!=archive:
        raise RuntimeError('Storage roots changed during backup; retry backup')


def stream_snapshot(data,archive,roots,output,tmp,baseline,open_recording_directories,log,select_live_metadata=None,configuration_path=None,reuse=None):
    """Stream a full rolling snapshot while the caller holds the retention lock.

    Closed immutable evidence is transferred first. Only afterward do we select
    live database/state and recording frontiers. The recovery boundary is the
    start of that *actual* late selection, never completion of the bulk transfer.
    """
    P=pathlib.Path
    reuse=validate_reuse({} if reuse is None else reuse)
    reused=[];reused_application=[];application_fingerprints={}
    baseline['managed_application_root']=str(APPLICATION_ROOT)
    started=time.monotonic()
    phases={}
    entries=[];manifests={};db_copies={};db_checks={};special=[];frozen_state={}
    class HashReader:
        def __init__(self,stream): self.stream=stream;self.digest=hashlib.sha256();self.count=0
        def read(self,n):
            b=self.stream.read(n);self.digest.update(b);self.count+=len(b);return b
    def info_for(name,size,mode=0o600):
        t=tarfile.TarInfo(name);t.size=size;t.mode=mode;t.mtime=int(time.time());return t
    early=early_recording_files(data,archive,open_recording_directories()[1])
    baseline['early_immutable_started_utc']=utc_now()
    log('Streaming immutable closed recording evidence: '+str(len(early))+' files, '+str(sum(item[2] for item in early.values()))+' bytes.')
    with tarfile.open(fileobj=output,mode='w|') as tar:
        def add_bytes(name,b,kind,source_info=None):
            t=info_for(name,len(b));entry={'path':name,'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest(),'kind':kind}
            if source_info is not None:
                t.mode=source_info.st_mode&0o777;t.uid=source_info.st_uid;t.gid=source_info.st_gid;t.mtime=source_info.st_mtime
                entry.update(mode=t.mode,uid=t.uid,gid=t.gid,mtime=t.mtime,source_bytes=len(b))
            tar.addfile(t,io.BytesIO(b));entries.append(entry)
        def add_path(path,*,early_copy=False):
            name=path.as_posix().lstrip('/')
            if path==APPLICATION_ROOT/'install.lock':
                # The installer opens/truncates this inode before attempting its
                # exclusive flock. An unsuccessful attempt may change only these
                # bookkeeping bytes while our shared lock still protects app files.
                special.append({'path':str(path),'reason':'Transient application installation lock; shared inode lock protects the snapshot'})
                return
            if path.name.endswith(('.sqlite3-wal','.sqlite3-shm','.sqlite3-journal')) or path.name=='.storage.lock':
                special.append({'path':str(path),'reason':'SQLite online snapshot or transient lock replaces this file'});return
            s=frozen_state[path][1] if path in frozen_state else path.lstat()
            if path in manifests and not stat.S_ISREG(s.st_mode):
                raise RuntimeError('Recording manifest changed type after selection: '+str(path))
            if stat.S_ISLNK(s.st_mode):
                t=info_for(name,0,s.st_mode&0o777);t.type=tarfile.SYMTYPE;t.linkname=os.readlink(path)
                t.uid=s.st_uid;t.gid=s.st_gid;t.mtime=s.st_mtime;tar.addfile(t)
                entries.append({'path':name,'target':t.linkname,'kind':'symlink',
                                'mode':t.mode,'uid':t.uid,'gid':t.gid,'mtime':t.mtime});return
            if not stat.S_ISREG(s.st_mode):
                special.append({'path':str(path),'reason':'not a regular file'});return
            if path in manifests:
                add_bytes(name,manifests[path],'recording-manifest',s);return
            application_file=(path.is_relative_to(APPLICATION_ROOT)
                              and not any(path.is_relative_to(root) for root in (data,archive))
                              and path not in db_copies and path not in limits)
            source=frozen_state[path][0] if path in frozen_state else db_copies.get(path,path)
            with source.open('rb') as stream:
                before=os.fstat(stream.fileno())
                if early_copy and fingerprint(before)!=early[path]:
                    raise RuntimeError('Early immutable evidence changed before copy: '+str(path))
                if application_file and path not in frozen_state and fingerprint(before)!=fingerprint(s):
                    raise RuntimeError('Application file changed before copy: '+str(path))
                size=limits.get(path,before.st_size)
                if before.st_size<size: raise RuntimeError('Durable prefix exceeds source length: '+str(path))
                reader=HashReader(stream);t=info_for(name,size,s.st_mode&0o777)
                t.uid=s.st_uid;t.gid=s.st_gid;t.mtime=s.st_mtime
                requested=reuse.get(name) if early_copy or application_file else None
                reuse_match=False
                if requested is not None and requested['bytes']==size:
                    # A reuse hint cannot turn unexpected append activity into
                    # an unbounded read. Hash only the selected closed length;
                    # the fingerprint check below rejects growth or replacement.
                    while reader.count<size:
                        if not reader.read(min(1024*1024,size-reader.count)): break
                    if reader.count!=size or fingerprint(before)!=fingerprint(os.fstat(stream.fileno())):
                        raise RuntimeError(('Application file' if application_file else 'Closed evidence')+' changed during reuse hashing: '+str(path))
                    reuse_match=reader.digest.hexdigest()==requested['sha256']
                    if not reuse_match:
                        stream.seek(0);reader=HashReader(stream)
                if reuse_match:
                    item={'path':name,'bytes':size,'sha256':reader.digest.hexdigest()}
                    reused.append(item)
                    if application_file: reused_application.append(item)
                else:
                    tar.addfile(t,reader)
                after=os.fstat(stream.fileno())
                if reader.count!=size or after.st_size<size: raise RuntimeError('Source shortened during backup: '+str(path))
                closed=path.parent/'manifest.json' in manifests and path not in limits
                if (early_copy or closed) and fingerprint(before)!=fingerprint(after):
                    raise RuntimeError('Closed evidence changed during copy: '+str(path))
                if application_file:
                    if fingerprint(before)!=fingerprint(after):
                        raise RuntimeError('Application file changed during copy: '+str(path))
                    if path not in frozen_state:
                        if fingerprint(path.lstat())!=fingerprint(before):
                            raise RuntimeError('Application file changed during copy: '+str(path))
                        application_fingerprints[path]=fingerprint(before)
                entries.append({'path':name,'bytes':size,'sha256':reader.digest.hexdigest(),
                    'kind':'early-immutable-recording' if early_copy else 'application-file' if application_file else 'late-state-file' if path in frozen_state else 'sqlite-online-snapshot' if path in db_copies else 'durable-prefix' if path in limits else 'file',
                    'source_bytes':before.st_size,'mode':s.st_mode&0o777,'uid':s.st_uid,'gid':s.st_gid,'mtime':s.st_mtime})
        limits={}
        progress=time.monotonic();early_bytes=0
        for index,path in enumerate(sorted(early),1):
            add_path(path,early_copy=True);early_bytes+=early[path][2]
            now=time.monotonic()
            if now-progress>=10 or index==len(early):
                elapsed=now-started
                log('Closed evidence progress: '+str(index)+'/'+str(len(early))+' files, '+str(early_bytes)+' bytes checked, '+str(len(reused))+' reused; '+format(elapsed,'.1f')+' seconds, '+format(early_bytes/max(elapsed,.001)/1048576,'.2f')+' MiB/s.')
                progress=now
        phases['closed_recordings']=time.monotonic()-started
        # Drain the output buffer before selecting live state. Tar retains at
        # most one 10 KiB block, rather than the slow multi-gigabyte bulk copy.
        output.flush()
        baseline['early_immutable_completed_utc']=utc_now()
        baseline['early_immutable_files']=len(early)
        baseline['early_immutable_bytes']=sum(item[2] for item in early.values())
        baseline['reused_closed_files']=len(reused)
        baseline['reused_closed_bytes']=sum(item['bytes'] for item in reused)
        log('Closed evidence reuse: '+str(len(reused))+' files, '+str(baseline['reused_closed_bytes'])+' bytes omitted from transport after source hashing.')
        # Recheck at the actual late selection. Retention holds the same lock;
        # capture never reopens manifest-closed evidence. Fail if that contract
        # was violated, including replacement with same-length bytes.
        for path,expected in early.items():
            if fingerprint(path.lstat())!=expected:
                raise RuntimeError('Early immutable evidence changed before boundary: '+str(path))
        log('Immutable recording transfer complete; selecting fresh live recovery state.')
        boundary=utc_now()
        if select_live_metadata is not None: baseline.update(select_live_metadata())
        phase_started=time.monotonic()
        # Model cursors must precede the equal-or-later durable journal selection.
        for i,path in enumerate(sorted(data.rglob('*.sqlite3'))):
            if path.is_symlink(): raise RuntimeError('Unexpected SQLite symlink')
            target=P(tmp)/(str(i)+'.sqlite3');deadline=time.monotonic()+1800
            def progress(status,remaining,total):
                if time.monotonic()>deadline: raise TimeoutError('SQLite snapshot timeout')
            with pinned_sqlite_source(path) as src, closing(sqlite3.connect(target)) as dst:
                dst.execute('PRAGMA journal_mode=OFF');dst.execute('PRAGMA synchronous=OFF')
                src.backup(dst,pages=256,progress=progress,sleep=.02)
                if dst.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
                    raise RuntimeError('SQLite integrity failure: '+str(path))
                tables={r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                check={'quick_check':'ok'}
                if 'analysis_offsets' in tables: check['analysis_offsets']=dst.execute('SELECT path,offset FROM analysis_offsets').fetchall()
                db_checks[str(path)]=check
            db_copies[path]=target
            log('SQLite snapshot ready: '+path.name)
        phases['sqlite_snapshots']=time.monotonic()-phase_started
        phase_started=time.monotonic()
        # Hold exact late manifests and inventory. A segment created during the
        # slow early stream is part of this backup, not silently omitted.
        for attempt in range(5):
            before_open=open_recording_directories()
            manifests=recording_manifests(data)
            paths=inventory(roots)
            for target,info in frozen_state.values(): target.unlink()
            frozen_state={}
            for path in paths:
                if path.suffix!='.json' or path in early or path in manifests or path.is_symlink(): continue
                # Copy JSON to the existing owner-only scratch directory with
                # bounded memory, including unexpectedly large operator files.
                target=P(tmp)/('state-'+str(attempt)+'-'+str(len(frozen_state)))
                with path.open('rb') as source, target.open('xb') as destination:
                    info=os.fstat(source.fileno())
                    shutil.copyfileobj(source,destination,1024*1024)
                    if fingerprint(info)!=fingerprint(os.fstat(source.fileno())) or fingerprint(info)!=fingerprint(path.lstat()):
                        raise RuntimeError('State file changed while selecting snapshot: '+str(path))
                frozen_state[path]=(target,info)
            if open_recording_directories()==before_open: break
        else: raise RuntimeError('Recording rotated repeatedly while selecting snapshot boundary')
        if configuration_path is not None:
            if configuration_path not in frozen_state: raise RuntimeError('Configuration missing from late state selection')
            validate_storage_roots(frozen_state[configuration_path][0],data,archive)
        path_members=set(paths)
        for path,raw in manifests.items():
            m=json.loads(raw)
            if not m.get('closed_utc') and path.parent in before_open[1]:
                committed=m.get('committed_bytes')
                if not isinstance(committed,dict): raise RuntimeError('Active manifest lacks durable prefixes')
                for name,n in committed.items():
                    if not isinstance(name,str) or '/' in name or name in ('.','..') or type(n)!=int or n<0:
                        raise RuntimeError('Invalid durable prefix')
                    member=path.parent/name
                    if member not in path_members: raise RuntimeError('Durable recording member missing: '+str(member))
                    limits[member]=n
        if any(path not in path_members for path in early): raise RuntimeError('Early evidence missing from late inventory')
        baseline['active_recording_directories']=[str(p) for p in sorted(before_open[1])]
        baseline['snapshot_boundary_utc']=boundary
        baseline['recording_frontiers_selected_utc']=utc_now()
        baseline['snapshot_order']='immutable-closed-recordings-then-live-state'
        phases['late_selection']=time.monotonic()-phase_started
        phase_started=time.monotonic();late_progress=phase_started;late_members=late_bytes=0
        for path in paths:
            if path in early: continue
            if path.suffix=='.sqlite3' and path.is_relative_to(data) and path not in db_copies:
                raise RuntimeError('Database created after snapshot boundary; retry backup')
            if path.parent.name.startswith('segment-') and path.is_relative_to(data) and path.parent/'manifest.json' not in manifests:
                special.append({'path':str(path),'reason':'segment created after manifest boundary'});continue
            previous_entries=len(entries)
            add_path(path)
            if len(entries)>previous_entries:
                late_members+=1;late_bytes+=entries[-1].get('bytes',0)
            now=time.monotonic()
            if now-late_progress>=10:
                elapsed=now-phase_started
                log('Late snapshot progress: '+str(late_members)+' files, '+str(late_bytes)+' bytes checked, '+str(len(reused_application))+' application files reused; '+format(elapsed,'.1f')+' seconds, '+format(late_bytes/max(elapsed,.001)/1048576,'.2f')+' MiB/s.')
                late_progress=now
        # Fail closed if published immutable bytes changed during the late stream.
        for path,expected in early.items():
            if fingerprint(path.lstat())!=expected:
                raise RuntimeError('Early immutable evidence changed after boundary: '+str(path))
        if configuration_path is not None:
            validate_storage_roots(frozen_state[configuration_path][0],data,archive)
            validate_storage_roots(configuration_path,data,archive)
        for path,expected in application_fingerprints.items():
            if fingerprint(path.lstat())!=expected:
                raise RuntimeError('Application file changed after copy: '+str(path))
        baseline['reused_application_files']=len(reused_application)
        baseline['reused_application_bytes']=sum(item['bytes'] for item in reused_application)
        baseline['reused_files']=len(reused)
        baseline['reused_bytes']=sum(item['bytes'] for item in reused)
        log('Application reuse: '+str(len(reused_application))+' files, '+str(baseline['reused_application_bytes'])+' bytes omitted after hashing late snapshot bytes.')
        phases['late_transfer']=time.monotonic()-phase_started
        phases['total']=time.monotonic()-started
        baseline['phase_seconds']=phases
        baseline['completed_utc']=utc_now();baseline['sqlite']=db_checks;baseline['omitted']=special
        if reused:
            add_bytes('BACKUP-REUSE.json',json.dumps({'version':1,'entries':reused},indent=2).encode(),'backup-metadata')
        add_bytes('BACKUP-BASELINE.json',json.dumps(baseline,indent=2).encode(),'backup-metadata')
        manifest={'version':2 if reused else 1,'started_utc':baseline['started_utc'],'completed_utc':baseline['completed_utc'],'entries':entries}
        b=json.dumps(manifest,indent=2).encode();tar.addfile(info_for('BACKUP-MANIFEST.json',len(b)),io.BytesIO(b))
    output.flush()
    log('Snapshot complete: '+str(len(entries))+' members; protected source files not modified.')


def capture_stream():
    reuse=read_reuse_request(sys.stdin.buffer,transport_timeout=15)
    # Recording and sensor writes take precedence over this bulk read workload.
    os.nice(19)
    subprocess.run(['/usr/bin/ionice', '-c', '3', '-p', str(os.getpid())], check=True)
    P=pathlib.Path
    started=utc_now()
    config=json.loads(P('/var/lib/pendulum/config.json').read_text())
    data=P(config['data_dir']); archive=P(config['archive_dir'])
    assert data.is_absolute() and archive.is_absolute()
    operator = pwd.getpwnam(os.environ['SUDO_USER']) if os.environ.get('SUDO_USER') else pwd.getpwuid(os.getuid())
    operator_home = P(operator.pw_dir)
    roots=[P('/var/lib/pendulum'),data,archive,APPLICATION_ROOT,P('/etc'),P('/boot/firmware'),P('/usr/local/lib/pendulum-diagnostics'),P('/usr/local/bin'),P('/usr/local/sbin'),operator_home/'pps-logs',operator_home/'.local/bin',operator_home/'.config/systemd/user']
    def log(msg): print(msg,file=sys.stderr,flush=True)
    def command(args):
        p=subprocess.run(args,capture_output=True,text=True,timeout=30)
        return {'returncode':p.returncode,'stdout':p.stdout,'stderr':p.stderr}
    baseline={
     'hostname':socket.gethostname(),'started_utc':started,'data_root':str(data),'archive_root':str(archive),
    }
    def select_live_metadata():
        validate_storage_roots(P('/var/lib/pendulum/config.json'),data,archive)
        return {
         'uname':command(['uname','-a']),
         'packages':command(['dpkg-query','-W','-f=${binary:Package}\t${Version}\n']),
         'units':command(['systemctl','list-unit-files','--no-pager']),
         'chrony':command(['chronyc','tracking']),
         'installed_revision':(APPLICATION_ROOT/'source-revision.txt').read_text().strip(),
        }
    helper_revision = P(__file__).resolve().parent / 'source-revision.txt'
    if helper_revision.is_file():
        baseline['helper_revision'] = helper_revision.read_text().strip()
    def open_recording_directories():
        result=command(['systemctl','show','pendulum-acquire.service','--property=MainPID','--value'])
        if result['returncode']: raise RuntimeError('Cannot identify acquisition process')
        pid=int(result['stdout'].strip())
        if pid==0: return (0,set())
        directories=set()
        for fd in (P('/proc')/str(pid)/'fd').iterdir():
            try: path=P(os.readlink(fd))
            except FileNotFoundError: continue
            if path.is_absolute() and path.is_relative_to(data) and path.parent.name.startswith('segment-'):
                directories.add(path.parent)
        return pid,directories
    with tempfile.TemporaryDirectory(prefix='pendulum-backup-',dir='/var/tmp') as tmp:
        # Admission is already held. Lock application before storage;
        # installers cannot mutate releases/rollback while the full capture runs.
        with application_snapshot_lock():
            log('Application installation locked for shared backup read.')
            with (data/'.storage.lock').open('rb') as lock:
                fcntl.flock(lock,fcntl.LOCK_SH)
                log('Storage retention locked; acquisition continues.')
                stream_snapshot(data,archive,roots,sys.stdout.buffer,tmp,baseline,open_recording_directories,log,select_live_metadata,P('/var/lib/pendulum/config.json'),reuse=reuse)


def main():
    if len(sys.argv)!=1: raise SystemExit('This snapshot command accepts no arguments')
    os.umask(0o077)
    with snapshot_admission():
        capture_stream()


if __name__ == '__main__':
    main()
