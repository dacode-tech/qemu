# Local harness code (qemu:U7); not QEMU source and not pxdgen code.
#
# Regression harness for the pinned pxdgen fork.  The profile builder is
# adapted from the U53 scratch mkprofile.py and the validation steps from
# the U53 check.sh (/tmp/opencode/u53-probe/).  Nothing here edits the
# fork, the QEMU sources or the build tree; all scratch output goes to
# $PXDGEN_SCRATCH.
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                       # .agents/tests/pxdgen
SYN = os.path.join(ROOT, 'synthetic')
GOLDEN = os.path.join(ROOT, 'golden')
PROFILES = os.path.join(ROOT, 'profiles')
MANIFEST = os.path.join(ROOT, 'manifest.json')
REPO = os.path.dirname(os.path.dirname(os.path.dirname(ROOT)))

sys.path.insert(0, HERE)
import derive_flags  # noqa: E402
import gen_stub  # noqa: E402


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(p):
    with open(p, 'rb') as f:
        return sha256_bytes(f.read())


def tree_digest(root, exts=None):
    """sha256 over sorted (relpath, content) of every file under root."""
    h = hashlib.sha256()
    for d, dirs, files in os.walk(root):
        dirs.sort()
        for f in sorted(files):
            if exts and not f.endswith(exts):
                continue
            p = os.path.join(d, f)
            h.update(os.path.relpath(p, root).encode() + b'\0')
            with open(p, 'rb') as fh:
                h.update(fh.read())
            h.update(b'\0')
    return h.hexdigest()


class Config:
    def __init__(self):
        with open(MANIFEST) as f:
            self.manifest = json.load(f)
        pins = self.manifest['pins']
        env = os.environ.get
        self.src = os.path.abspath(env('QEMU_SRC', REPO))
        self.build = os.path.abspath(
            env('QEMU_BUILD',
                '/media/2TB/mouse/qemu/qemu-u51/build-default'))
        self.fork = os.path.abspath(env('PXDGEN_FORK', pins['pxdgen_fork']))
        self.llvm = os.path.abspath(env('PXDGEN_LLVM', pins['llvm_root']))
        self.venv = os.path.abspath(env('PXDGEN_VENV', pins['venv']))
        self.scratch = os.path.abspath(
            env('PXDGEN_SCRATCH', '/tmp/opencode/u7-pxdgen'))
        self.py = os.path.join(self.venv, 'bin', 'python')
        self.cython = os.path.join(self.venv, 'bin', 'cython')
        self.resdir = os.path.join(self.llvm, 'lib', 'clang',
                                   pins['libclang_version'].split('.')[0],
                                   'include')
        self.clang_py = os.path.join(self.llvm, 'python')
        self.gcc = env('PXDGEN_CC', 'gcc')
        self._db = None
        self._pyinc = None
        self._profiles = {}

    # -- normalisation -------------------------------------------------
    def roots(self):
        r = [(self.src, '@QEMU_SRC@'), (self.build, '@QEMU_BUILD@'),
             (SYN, '@FIXTURES@'), (self.llvm, '@LLVM@'),
             (self.scratch, '@SCRATCH@'), (self.fork, '@PXDGEN@')]
        return sorted(r, key=lambda x: len(x[0]), reverse=True)

    def norm(self, s):
        for path, tok in self.roots():
            s = s.replace(path, tok)
        return s

    def expand(self, s, case_dir=None):
        s = s.replace('@QEMU_SRC@', self.src).replace('@QEMU_BUILD@',
                                                      self.build)
        if case_dir:
            s = s.replace('@CASE@', case_dir)
        return s

    # -- compile_commands ----------------------------------------------
    def compdb(self):
        if self._db is None:
            with open(os.path.join(self.build,
                                   'compile_commands.json')) as f:
                self._db = json.load(f)
            with open(os.path.join(self.build, 'meson-info',
                                   'meson-info.json')) as f:
                dirs = json.load(f)['directories']
                self.compdb_src = os.path.abspath(dirs['source'])
                self.compdb_build = os.path.abspath(dirs['build'])
        return self._db

    def _remap(self, p):
        """compdb build/source roots -> QEMU_BUILD/QEMU_SRC.

        The build root is checked first: a build dir may live inside the
        source tree (qemu-u51/build-default)."""
        for old, new in ((self.compdb_build, self.build),
                         (self.compdb_src, self.src)):
            if p == old or p.startswith(old + os.sep):
                return new + p[len(old):]
        return p

    def tu_flags(self, tu):
        db = self.compdb()
        d = derive_flags.derive(db, os.path.join(self.compdb_src, tu))
        kept = []
        for o, v in d['kept']:
            if o in derive_flags.PATH_ARG:
                v = self._remap(v)
            # Meson private dirs hold .c-only generated files (U53)
            if o == '-I' and (v.endswith('.a.p') or v.endswith('.p')):
                continue
            kept.append((o, v))
        return {'output': d['output'], 'kept': kept, 'pp': d['pp']}

    @staticmethod
    def defines(kept):
        return [v for o, v in kept if o == '-D']

    def class_check(self, cls, kept):
        spec = self.manifest['classes'][cls]
        names = {d.split('=')[0] for d in self.defines(kept)}
        full = set(self.defines(kept))
        miss = [r for r in spec['require']
                if (r not in full if '=' in r else r not in names)]
        bad = [f for f in spec['forbid'] if f in names]
        return miss, bad

    def profile(self, anchor):
        """Mapped pxdgen argv + gcc argv for one anchor TU (mkprofile).

        D12 generates each header with the flags of the TU that compiles
        it.  The define set is the class signature; the include set also
        varies per Meson target (libqemuutil adds pkg-config dirs), so
        the profile is keyed by the anchor TU, not by the class."""
        if anchor in self._profiles:
            return self._profiles[anchor]
        f = self.tu_flags(anchor)
        kept = f['kept']
        unsupported = [o for o, v in kept
                       if o not in ('-I', '-iquote', '-isystem', '-D')]
        if unsupported:
            raise RuntimeError(f'{anchor}: unmappable flags {unsupported}')
        inc = []
        for want in ('-iquote', '-I', '-isystem'):   # clang search order
            for o, v in kept:
                if o == want and v not in inc:
                    inc.append(v)
        inc.append(self.resdir)
        mapped = []
        for i in inc:
            mapped += ['-I', i]
        for d in self.defines(kept):
            mapped += ['-D', d]
        mapped += ['-i', 'qemu/osdep.h']
        gcc = []
        for o, v in kept:
            gcc += [o, v]
        gcc += f['pp'] + ['-include', 'qemu/osdep.h']
        prof = {'anchor': anchor, 'compdb_output': f['output'],
                'kept': [list(k) for k in kept], 'pp': f['pp'],
                'pxdgen_argv': mapped, 'gcc_argv': gcc}
        self._profiles[anchor] = prof
        return prof

    def pyinc(self):
        if self._pyinc is None:
            self._pyinc = subprocess.run(
                [self.py, '-c',
                 'import sysconfig;print(sysconfig.get_paths()["include"])'],
                capture_output=True, text=True, check=True).stdout.strip()
        return self._pyinc

    # -- pins ----------------------------------------------------------
    def live_pins(self):
        def run(cmd, **kw):
            return subprocess.run(cmd, capture_output=True, text=True,
                                  **kw).stdout.strip()
        git = ['git', '-C', self.fork]
        diff = subprocess.run(git + ['diff'], capture_output=True).stdout
        st = subprocess.run(git + ['status', '--porcelain',
                                   '--untracked-files=no'],
                            capture_output=True, text=True).stdout
        dirty = sorted(line[3:] for line in st.splitlines())
        ver = run([self.py, '-c',
                   'import sys,Cython;sys.path.insert(0,sys.argv[1]);'
                   'import clang.cindex as c;'
                   'c.Config.set_library_path(sys.argv[2]);'
                   'print(sys.version.split()[0]);print(Cython.__version__);'
                   'print(c._CXString.from_result(c.conf.lib.clang_getClangVersion()))',
                   self.clang_py, os.path.join(self.llvm, 'lib')])
        pyv, cyv, clangv = (ver.splitlines() + ['?', '?', '?'])[:3]
        m = re.search(r'version (\S+)', clangv)
        return {
            'pxdgen_head': run(git + ['rev-parse', '--short=7', 'HEAD']),
            'pxdgen_dirty_files': dirty,
            'pxdgen_diff_sha256': sha256_bytes(diff),
            'pxdgen_cursors_sha256': sha256_file(
                os.path.join(self.fork, 'src/pxdgen/cursors.py')),
            'libclang_version': m.group(1) if m else clangv,
            'python_version': pyv,
            'cython_version': cyv,
        }

    def input_digests(self):
        return {
            'qemu_include_sha256': tree_digest(os.path.join(self.src,
                                                            'include')),
            'qemu_trace_control_sha256': sha256_file(
                os.path.join(self.src, 'trace/control.h')),
            'qemu_target_arm_sha256': tree_digest(
                os.path.join(self.src, 'target/arm'), ('.h',)),
            'build_config_host_sha256': sha256_file(
                os.path.join(self.build, 'config-host.h')),
            'build_config_target_sha256': sha256_file(
                os.path.join(self.build, 'arm-softmmu-config-target.h')),
            'synthetic_sha256': tree_digest(SYN),
        }


# ---------------------------------------------------------------------
def fixture_paths(cfg, fx):
    """(abs header, -p root, case dir or None, anchor TU or None).

    A synthetic fixture with 'profile' (a header of the class manifest)
    also takes that header's anchor-TU flags, for pxdgen and gcc: its
    input includes real QEMU headers, which are never copied here."""
    if 'profile' in fx:
        prof = fx['profile']
        if 'synthetic' not in fx:
            raise ValueError(f"{fx['id']}: 'profile' is only for synthetic "
                             "fixtures (a QEMU header takes its own anchor)")
        if fx.get('no_resource_dir'):
            raise ValueError(f"{fx['id']}: 'profile' and 'no_resource_dir' "
                             "exclude each other (the profile carries the "
                             "resource dir)")
        if prof.startswith('_') or prof not in cfg.manifest['headers']:
            raise ValueError(f"{fx['id']}: unknown profile {prof!r}; it must "
                             "name a header of the manifest 'headers' table")
    if 'synthetic' in fx:
        h = os.path.join(SYN, fx['synthetic'])
        case = os.path.dirname(h)
        anchor = (cfg.manifest['headers'][fx['profile']]['anchor']
                  if 'profile' in fx else None)
        return h, case, case, anchor
    h = os.path.join(cfg.src, fx['header'])
    anchor = cfg.manifest['headers'][fx['header']]['anchor']
    return h, os.path.join(cfg.src, 'include'), None, anchor


def pxdgen_argv(cfg, fx, out):
    h, rel, case, anchor = fixture_paths(cfg, fx)
    argv = ['-L', os.path.join(cfg.llvm, 'lib'), '-x', 'c', '-j', '1']
    if case:
        argv += ['-p', case, '-P', case]
        if anchor:
            argv += cfg.profile(anchor)['pxdgen_argv']
        elif not fx.get('no_resource_dir'):
            argv += ['-I', cfg.resdir]
    else:
        argv += ['-p', rel, '-P', rel, '-P', cfg.src, '-P', cfg.build]
        argv += cfg.profile(anchor)['pxdgen_argv']
    argv += [cfg.expand(a, case) for a in fx.get('args', [])]
    argv += ['-o', out]
    if fx.get('relative'):
        argv.append(os.path.relpath(h, case))
    else:
        argv.append(h)
    return argv, (case if fx.get('relative') else cfg.scratch)


DIAG_RE = re.compile(r'^\[Clang\]\.*(Error|Fatal|Warning|Remark): (.*)$')


def strip_ansi(s):
    return re.sub(r'\x1b\[[0-9;]*m', '', s)


def generate(cfg, fx, work):
    """Run the fork for one fixture into work/out; return the result."""
    out = os.path.join(work, 'out')
    trace = os.path.join(work, 'trace.txt')
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    argv, cwd = pxdgen_argv(cfg, fx, out)
    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1',
               PXDGEN_FORK=cfg.fork, PXDGEN_CLANG_PY=cfg.clang_py,
               PXDGEN_TRACE=trace,
               PXDGEN_TRACE_ROOTS=':'.join(f'{t}={p}'
                                           for p, t in cfg.roots()))
    env.pop('PYTHONPATH', None)
    os.makedirs(cwd, exist_ok=True)
    p = subprocess.run([cfg.py, os.path.join(HERE, 'drive.py')] + argv,
                       cwd=cwd, env=env, capture_output=True, text=True)
    stderr = strip_ansi(p.stderr)
    diags = []
    for line in stderr.splitlines():
        m = DIAG_RE.match(line)
        if m and m.group(1) in ('Error', 'Fatal'):
            diags.append(cfg.norm(f'{m.group(1)}: {m.group(2)}'))
    files = {}
    texts = {}
    if os.path.isdir(out):
        for d, _, fs in os.walk(out):
            for f in sorted(fs):
                pth = os.path.join(d, f)
                rel = os.path.relpath(pth, out)
                with open(pth, 'rb') as fh:
                    raw = fh.read()
                text = cfg.norm(raw.decode())
                texts[rel] = text
                files[rel] = sha256_bytes(text.encode())
    tr = ''
    if os.path.exists(trace):
        with open(trace) as f:
            tr = f.read()
    result = {
        'argv': [cfg.norm(a) for a in argv],
        'cwd': cfg.norm(cwd),
        'rc': p.returncode,
        'stdout': cfg.norm(p.stdout),
        'diagnostics': diags,
        'exception': ('Traceback' in stderr or 'Error: file=' in stderr),
        'files': dict(sorted(files.items())),
        'trace_sha256': sha256_bytes(tr.encode()),
        'trace_events': sum(1 for l in tr.splitlines()
                            if not l.startswith('ROOT ')),
    }
    with open(os.path.join(work, 'stderr.txt'), 'w') as f:
        f.write(cfg.norm(stderr))
    return result, texts, tr


def write_golden(fx_id, result, texts, trace):
    g = os.path.join(GOLDEN, fx_id)
    shutil.rmtree(g, ignore_errors=True)
    os.makedirs(os.path.join(g, 'out'))
    for rel, text in texts.items():
        p = os.path.join(g, 'out', rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w') as f:
            f.write(text)
    with open(os.path.join(g, 'trace.txt'), 'w') as f:
        f.write(trace)
    with open(os.path.join(g, 'result.json'), 'w') as f:
        json.dump(result, f, indent=1, sort_keys=True)
        f.write('\n')


def compare_golden(fx_id, result, texts, trace):
    """Byte comparison against the golden; returns a list of differences."""
    g = os.path.join(GOLDEN, fx_id)
    if not os.path.isdir(g):
        return ['no golden (run: run.py regen)']
    diffs = []
    with open(os.path.join(g, 'result.json')) as f:
        gold = json.load(f)
    for k in sorted(set(gold) | set(result)):
        if gold.get(k) != result.get(k):
            diffs.append(f'result.{k}')
    gfiles = {}
    for d, _, fs in os.walk(os.path.join(g, 'out')):
        for f in fs:
            p = os.path.join(d, f)
            with open(p, 'rb') as fh:
                gfiles[os.path.relpath(p, os.path.join(g, 'out'))] = fh.read()
    for rel in sorted(set(gfiles) | set(texts)):
        if gfiles.get(rel) != (texts[rel].encode() if rel in texts
                               else None):
            diffs.append(f'out/{rel}')
    with open(os.path.join(g, 'trace.txt'), 'rb') as f:
        if f.read() != trace.encode():
            diffs.append('trace.txt')
    return diffs


# ---------------------------------------------------------------------
def module_of(rel):
    return os.path.splitext(rel)[0].replace(os.sep, '.')


def run_cython(cfg, pyx, out, c):
    p = subprocess.run([cfg.cython, '-3', '-I', out, pyx, '-o', c],
                       capture_output=True, text=True,
                       cwd=os.path.dirname(pyx))
    with open(pyx[:-4] + '.cy.log', 'w') as f:
        f.write(p.stdout + p.stderr)
    return p.returncode, cfg.norm(p.stdout + p.stderr)


def run_cc(cfg, fx, c):
    _, _, case, anchor = fixture_paths(cfg, fx)
    if case:
        flags = ['-I', case]
        if anchor:
            flags += cfg.profile(anchor)['gcc_argv']
    else:
        flags = cfg.profile(anchor)['gcc_argv']
    cmd = [cfg.gcc, '-fsyntax-only'] + flags + ['-I', cfg.pyinc(), c]
    p = subprocess.run(cmd, capture_output=True, text=True)
    with open(c[:-2] + '.cc.log', 'w') as f:
        f.write(' '.join(cmd) + '\n' + p.stdout + p.stderr)
    return p.returncode, cfg.norm(p.stdout + p.stderr)


LOC_RE = re.compile(r'^(\S+?):(\d+):(\d+): (?:error: )?(.*)$')


def first_error(log):
    """First located error: '<file basename>:<line>: <message>'."""
    for line in log.splitlines():
        m = LOC_RE.match(line.strip())
        if m and 'warning' not in m.group(4).lower()[:8] and \
                not m.group(4).startswith('note:'):
            return (f'{os.path.basename(m.group(1))}:{m.group(2)}: '
                    f'{m.group(4)}')[:200]
    return log.strip().splitlines()[-1][:200] if log.strip() else ''


def check_names(fx):
    names = ['bytes', 'stdout_empty', 'no_abs_path']
    names += ['hard_error'] if fx.get('hard_error') else ['rc_on_error']
    if not fx.get('hard_error'):
        names += ['cimport', 'stub', 'cc']
    for i, c in enumerate(fx.get('checks', [])):
        names.append(f"c{i}_{c['type']}")
    return names


ABS_RE = re.compile(r'(?<![@\w])/(?:media|tmp|home|usr|opt)/[^\s)"\']+')


def validate(cfg, fx, result, texts, trace, work):
    """Run every check; return {name: (outcome, detail)}."""
    res = {}
    diffs = compare_golden(fx['id'], result, texts, trace)
    res['bytes'] = ('pass', '') if not diffs else ('fail', ', '.join(diffs))
    res['stdout_empty'] = (('pass', '') if not result['stdout'] else
                           ('fail', result['stdout'].strip()[:120]))
    raw = ''.join(texts.values()) + result['stdout']
    m = ABS_RE.search(raw)
    tm = re.search(r'@(QEMU_SRC|QEMU_BUILD|FIXTURES|LLVM|SCRATCH|PXDGEN)@',
                   ''.join(texts.values()))
    if m:
        res['no_abs_path'] = ('fail', m.group(0)[:120])
    elif tm:
        res['no_abs_path'] = ('fail', 'host path in output (normalised '
                              f'to {tm.group(0)})')
    else:
        res['no_abs_path'] = ('pass', '')
    errs = result['diagnostics'] or (['worker exception']
                                     if result['exception'] else [])
    if fx.get('hard_error'):
        ok = result['rc'] != 0 and not texts
        res['hard_error'] = (('pass', '') if ok else
                             ('fail', f"rc={result['rc']} files="
                              f"{len(texts)} diags={errs[:1]}"))
    else:
        res['rc_on_error'] = (('pass', '') if not errs or result['rc'] else
                              ('fail', f"rc=0 with {len(errs)} error(s): "
                               f"{errs[0][:120]}"))
    chk = os.path.join(work, 'chk')
    os.makedirs(chk, exist_ok=True)
    out = os.path.join(work, 'out')
    pxds = [r for r in texts if r.endswith('.pxd')
            and not r.endswith('__init__.pxd')]
    if not fx.get('hard_error'):
        if not pxds:
            for n in ('cimport', 'stub', 'cc'):
                res[n] = ('fail', 'no pxd written')
        else:
            mod = module_of(pxds[0])
            c1 = os.path.join(chk, 'c1.pyx')
            with open(c1, 'w') as f:
                f.write(f'# cython: language_level=3\ncimport {mod}\n')
            rc, log = run_cython(cfg, c1, out, c1[:-4] + '.c')
            res['cimport'] = ('pass', '') if rc == 0 else ('fail',
                                                           first_error(log))
            c2 = os.path.join(chk, 'c2.pyx')
            with open(c2, 'w') as f:
                f.write(gen_stub.stub(os.path.join(out, pxds[0]), mod))
            rc, log = run_cython(cfg, c2, out, c2[:-4] + '.c')
            if rc:
                res['stub'] = ('fail', first_error(log))
                res['cc'] = ('skip', 'stub did not cythonize')
            else:
                res['stub'] = ('pass', '')
                rc, log = run_cc(cfg, fx, c2[:-4] + '.c')
                res['cc'] = ('pass', '') if rc == 0 else ('fail',
                                                          first_error(log))
    joined = ''.join(texts[r] for r in pxds)
    for i, c in enumerate(fx.get('checks', [])):
        name = f"c{i}_{c['type']}"
        t = c['type']
        if t == 'absent':
            ok = c['pattern'] not in joined
            res[name] = (('pass', '') if ok else
                         ('fail', f"found {c['pattern']!r}"))
        elif t == 'contains':
            ok = c['pattern'] in joined
            res[name] = (('pass', '') if ok else
                         ('fail', f"missing {c['pattern']!r}"))
        elif t == 'stderr_contains':
            # The normalised stderr generate() wrote; not part of the golden.
            with open(os.path.join(work, 'stderr.txt')) as fh:
                ok = c['pattern'] in fh.read()
            res[name] = (('pass', '') if ok else
                         ('fail', f"stderr missing {c['pattern']!r}"))
        elif t == 'regex':
            ok = re.search(c['pattern'], joined) is not None
            res[name] = (('pass', '') if ok else
                         ('fail', f"no match /{c['pattern']}/"))
        elif t == 'same_as':
            g = os.path.join(GOLDEN, c['fixture'], 'out')
            other = {}
            for d, _, fs in os.walk(g):
                for fn in fs:
                    pth = os.path.join(d, fn)
                    with open(pth) as fh:
                        other[os.path.relpath(pth, g)] = fh.read()
            ok = bool(other) and other == texts
            res[name] = (('pass', '') if ok else
                         ('fail', f"output differs from {c['fixture']}"))
        elif t == 'rc':
            ok = result['rc'] == 0 and bool(pxds)
            res[name] = (('pass', '') if ok else
                         ('fail', f"rc={result['rc']} files={len(pxds)}"))
        elif t == 'stub':
            src = os.path.join(ROOT, c['pyx']) if c['pyx'].startswith(
                'qemu_stubs/') else os.path.join(SYN, c['pyx'])
            dst = os.path.join(chk, f'{name}.pyx')
            shutil.copyfile(src, dst)
            if not pxds:
                res[name] = ('fail', 'no pxd written')
                continue
            rc, log = run_cython(cfg, dst, out, dst[:-4] + '.c')
            if rc:
                res[name] = ('fail', 'cython: ' + first_error(log))
            else:
                rc, log = run_cc(cfg, fx, dst[:-4] + '.c')
                res[name] = (('pass', '') if rc == 0 else
                             ('fail', 'cc: ' + first_error(log)))
    return res


def classify(fx, res, honour_xfail=True):
    """Apply the fixture's expected failures: -> {name: (status, id, det)}."""
    xf = dict(fx.get('xfail', {}))
    for i, c in enumerate(fx.get('checks', [])):
        if c.get('xfail'):
            xf[f"c{i}_{c['type']}"] = c['xfail']
    out = {}
    for name in check_names(fx):
        outcome, detail = res.get(name, ('skip', 'not run'))
        did = xf.get(name)
        if outcome == 'skip':
            st = 'SKIP'
        elif not did or not honour_xfail:
            st = 'PASS' if outcome == 'pass' else 'FAIL'
        else:
            st = 'XFAIL' if outcome == 'fail' else 'XPASS'
        out[name] = (st, did, detail)
    return out


def run_fixture(cfg, fx, regen=False):
    work = os.path.join(cfg.scratch, 'work', fx['id'])
    result, texts, trace = generate(cfg, fx, work)
    if regen:
        write_golden(fx['id'], result, texts, trace)
    res = validate(cfg, fx, result, texts, trace, work)
    return result, res
