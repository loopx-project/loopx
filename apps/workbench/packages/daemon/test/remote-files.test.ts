import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { exchangeDirectory, handoffFile, listRemoteDir, readRemoteText, readResult, resultFile, writeHandoff, writeRemoteText, type RemoteExec } from '../src/remote-files.js';

/** The same scripts run under this machine's sh; the "remote" folder is a temp directory. */
const local: RemoteExec = (command, opts = {}) => new Promise((resolve, reject) => {
  const child = spawn('sh', ['-c', command], { stdio: ['pipe', 'pipe', 'pipe'] });
  const out: Buffer[] = [];
  let stderr = '';
  child.stdout.on('data', (chunk: Buffer) => out.push(chunk));
  child.stderr.on('data', (chunk: Buffer) => { stderr += chunk.toString('utf8'); });
  child.on('error', reject);
  child.on('exit', (code) => resolve({ stdout: Buffer.concat(out), stderr, code: code ?? 255 }));
  child.stdin.end(opts.input ?? '');
});

function workspace() {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-remote-files-'));
  const root = join(dir, 'project'); mkdirSync(root);
  return { dir, root, done: () => rmSync(dir, { recursive: true, force: true }) };
}

test('read returns text, size, hash and pages; a binary file is refused', async () => {
  const w = workspace();
  try {
    writeFileSync(join(w.root, 'a.txt'), 'remote content\n');
    const whole = await readRemoteText(local, w.root, 'a.txt');
    assert.equal(whole.text, 'remote content\n');
    assert.equal(whole.size, 15);
    assert.equal(whole.truncated, false);
    assert.match(whole.hash, /^[a-f0-9]{64}$/);
    const page = await readRemoteText(local, w.root, 'a.txt', { offset: 7, limit: 7 });
    assert.equal(page.text, 'content');
    assert.equal(page.truncated, true);
    assert.match(page.hash, /^[a-f0-9]{64}$/);
    assert.notEqual(page.hash, whole.hash, 'the hash describes the part read');
    writeFileSync(join(w.root, 'bin'), Buffer.from([0, 1, 2]));
    await assert.rejects(readRemoteText(local, w.root, 'bin'), (err: any) => err.status === 415);
  } finally { w.done(); }
});

test('paths outside the member folder are refused, including through a symlink', async () => {
  const w = workspace();
  try {
    writeFileSync(join(w.dir, 'outside.txt'), 'outside\n');
    await assert.rejects(readRemoteText(local, w.root, '../outside.txt'), (err: any) => err.status === 403);
    await assert.rejects(readRemoteText(local, w.root, join(w.dir, 'outside.txt')), (err: any) => err.status === 403);
    symlinkSync(join(w.dir, 'outside.txt'), join(w.root, 'link.txt'));
    await assert.rejects(readRemoteText(local, w.root, 'link.txt'), (err: any) => err.status === 403);
    await assert.rejects(writeRemoteText(local, w.root, '../outside.txt', 'no'), (err: any) => err.status === 403);
    assert.equal(readFileSync(join(w.dir, 'outside.txt'), 'utf8'), 'outside\n');
  } finally { w.done(); }
});

test('write creates and replaces atomically, keeps the mode, and refuses a stale hash or a missing parent', async () => {
  const w = workspace();
  try {
    const created = await writeRemoteText(local, w.root, 'new.txt', 'one\n');
    assert.equal(created.size, 4);
    assert.equal(readFileSync(join(w.root, 'new.txt'), 'utf8'), 'one\n');
    chmodSync(join(w.root, 'new.txt'), 0o640);
    await writeRemoteText(local, w.root, 'new.txt', 'two\n');
    assert.equal(readFileSync(join(w.root, 'new.txt'), 'utf8'), 'two\n');
    assert.equal(statSync(join(w.root, 'new.txt')).mode & 0o777, 0o640, 'the old mode stays');
    await assert.rejects(
      writeRemoteText(local, w.root, 'new.txt', 'three\n', { expectHash: '0'.repeat(64) }),
      (err: any) => err.status === 409,
    );
    await assert.rejects(writeRemoteText(local, w.root, 'gone/x.txt', 'x'), (err: any) => err.status === 400);
    assert.equal(readFileSync(join(w.root, 'new.txt'), 'utf8'), 'two\n');
  } finally { w.done(); }
});

test('the write size cap is enforced before anything reaches the machine', async () => {
  const w = workspace();
  try {
    await assert.rejects(writeRemoteText(local, w.root, 'big.txt', 'x'.repeat(1024 * 1024 + 1)), (err: any) => err.status === 413);
  } finally { w.done(); }
});

test('a listing shows folders first, hides .git, and marks a cut list', async () => {
  const w = workspace();
  try {
    mkdirSync(join(w.root, 'src'));
    mkdirSync(join(w.root, '.git'));
    writeFileSync(join(w.root, 'b.txt'), 'b');
    writeFileSync(join(w.root, 'a.txt'), 'aaa');
    const listed = await listRemoteDir(local, w.root, '.');
    assert.deepEqual(listed.entries.map(e => e.name), ['src', 'a.txt', 'b.txt']);
    assert.equal(listed.truncated, false);
    const src = await listRemoteDir(local, w.root, 'src');
    assert.deepEqual(src.entries, []);
  } finally { w.done(); }
});

test('the handoff and the result are files in a hub-owned exchange folder', async () => {
  const w = workspace();
  try {
    const dir = exchangeDirectory(join(w.dir, 'exchange'), 'thread-1', 'message-1');
    assert.equal(dir, join(w.dir, 'exchange', 'thread-1', 'message-1'));
    assert.equal(handoffFile(dir), `${dir}/handoff.md`);
    assert.equal(resultFile(dir), `${dir}/result.md`);
    await writeHandoff(local, dir, '# 交接\n\n做事\n');
    assert.equal(readFileSync(handoffFile(dir), 'utf8'), '# 交接\n\n做事\n');
    assert.equal(await readResult(local, dir), null, 'no result yet is not an error');
    writeFileSync(resultFile(dir), '# REPORT\n\nall done\n');
    const got = await readResult(local, dir);
    assert.equal(got?.text, '# REPORT\n\nall done\n');
    assert.equal(got?.truncated, false);
    assert.equal(statSync(handoffFile(dir)).mode & 0o777, 0o600);
    assert.throws(() => exchangeDirectory(join(w.dir, 'exchange'), '../thread', 'message'), (err: any) => err.status === 400);
  } finally { w.done(); }
});

test('BSD/POSIX listing preserves dotfiles, spaces/tabs, symlinks (incl. broken), hides .git, and truncates past 500 entries', async () => {
  const w = workspace();
  try {
    mkdirSync(join(w.root, '.git'));
    mkdirSync(join(w.root, '.hidden-dir'));
    writeFileSync(join(w.root, '.env'), 'KEY=1\n');
    writeFileSync(join(w.root, '..double-dot'), 'dd\n');
    writeFileSync(join(w.root, 'file with spaces\tand\ttabs.txt'), 'hello\n');
    symlinkSync(join(w.root, '.env'), join(w.root, 'good-link'));
    symlinkSync(join(w.root, 'does-not-exist'), join(w.root, 'broken-link'));

    const listed = await listRemoteDir(local, w.root, '.');
    assert.equal(listed.truncated, false);
    const byName = new Map(listed.entries.map((e) => [e.name, e]));
    assert.equal(byName.has('.git'), false, '.git must stay hidden');
    assert.equal(byName.get('.hidden-dir')?.type, 'dir');
    assert.equal(byName.get('.env')?.type, 'file');
    assert.equal(byName.get('.env')?.size, 6);
    assert.equal(byName.get('..double-dot')?.type, 'file');
    assert.equal(byName.get('file with spaces\tand\ttabs.txt')?.type, 'file');
    assert.equal(byName.get('good-link')?.type, 'link');
    assert.equal(byName.get('broken-link')?.type, 'link');

    // Truncation past 500 entries
    const manyDir = join(w.root, 'many');
    mkdirSync(manyDir);
    for (let i = 0; i < 505; i++) {
      writeFileSync(join(manyDir, `f-${String(i).padStart(3, '0')}.txt`), '');
    }
    const many = await listRemoteDir(local, w.root, 'many');
    assert.equal(many.entries.length, 500);
    assert.equal(many.truncated, true);
  } finally { w.done(); }
});

test('matching expectHash succeeds on BSD/GNU, dangling symlink escape and symlink loop are refused with 403', async () => {
  const w = workspace();
  try {
    const initial = await writeRemoteText(local, w.root, 'tracked.txt', 'v1\n');
    chmodSync(join(w.root, 'tracked.txt'), 0o640);
    const updated = await writeRemoteText(local, w.root, 'tracked.txt', 'v2\n', { expectHash: initial.hash });
    assert.equal(updated.size, 3);
    assert.equal(readFileSync(join(w.root, 'tracked.txt'), 'utf8'), 'v2\n');
    assert.equal(statSync(join(w.root, 'tracked.txt')).mode & 0o777, 0o640);

    // Dangling symlink pointing outside workspace must be refused for write
    symlinkSync(join(w.dir, 'escaped-new.txt'), join(w.root, 'dangling-escape.txt'));
    await assert.rejects(
      writeRemoteText(local, w.root, 'dangling-escape.txt', 'should-fail\n'),
      (err: any) => err.status === 403,
    );

    // Symlink loop must fail closed with 403 instead of hanging, on GNU as on BSD
    symlinkSync(join(w.root, 'loop-b'), join(w.root, 'loop-a'));
    symlinkSync(join(w.root, 'loop-a'), join(w.root, 'loop-b'));
    await assert.rejects(
      readRemoteText(local, w.root, 'loop-a'),
      (err: any) => err.status === 403,
    );
    await assert.rejects(
      writeRemoteText(local, w.root, 'loop-a', 'should-fail\n'),
      (err: any) => err.status === 403,
    );
    // The loop as an inner component, and the loop as the listed directory, refuse the same way
    await assert.rejects(
      readRemoteText(local, w.root, 'loop-a/child.txt'),
      (err: any) => err.status === 403,
    );
    await assert.rejects(
      writeRemoteText(local, w.root, 'loop-a/child.txt', 'should-fail\n'),
      (err: any) => err.status === 403,
    );
    await assert.rejects(
      listRemoteDir(local, w.root, 'loop-a'),
      (err: any) => err.status === 403,
    );
    // A dangling link inside the workspace is still an ordinary missing file, not an escape
    symlinkSync(join(w.root, 'missing-target.txt'), join(w.root, 'dangling-inside.txt'));
    await assert.rejects(
      readRemoteText(local, w.root, 'dangling-inside.txt'),
      (err: any) => err.status === 404,
    );
  } finally { w.done(); }
});

test('GNU fast-path tooling remains compatible alongside BSD fallback', async () => {
  const w = workspace();
  const fakeBin = join(w.dir, 'gnu-bin');
  mkdirSync(fakeBin);
  try {
    // Provide minimal GNU-compatible shims for `find -printf`, `head -z`, `realpath -m`, `stat -c`, `sha256sum`
    // using Node so both macOS/BSD and Linux CI verify the GNU branch explicitly.
    const nodeBin = process.execPath;
    const writeShim = (name: string, body: string) => {
      const p = join(fakeBin, name);
      writeFileSync(p, `#!/bin/sh\n${body}\n`, { mode: 0o755 });
    };
    writeShim(
      'realpath',
      `if [ "$1" = "-m" ] && [ "$2" = "--" ]; then
        exec "${nodeBin}" -e 'const fs=require("fs"),path=require("path");let p=path.resolve(process.argv[1]);const segs=[];while(!fs.existsSync(p)){const b=path.basename(p),d=path.dirname(p);if(d===p)break;segs.unshift(b);p=d;}try{p=fs.realpathSync(p);}catch{}console.log(path.join(p,...segs));' "$3"
      fi
      PATH="\${PATH#*:}" exec realpath "$@"`,
    );
    writeShim(
      'sha256sum',
      `exec "${nodeBin}" -e 'const fs=require("fs"),c=require("crypto");const arg=process.argv[1]==="--"?process.argv[2]:process.argv[1];const fromStdin=!arg||arg==="-";const buf=fs.readFileSync(fromStdin?0:arg);const hex=c.createHash("sha256").update(buf).digest("hex");const esc=!fromStdin&&/[\\\\\\n]/.test(arg);console.log((esc?"\\\\":"")+hex+"  "+(fromStdin?"-":arg));' -- "$@"`,
    );
    writeShim(
      'stat',
      `if [ "$1" = "-c" ] && [ "$2" = "%a" ]; then
        exec "${nodeBin}" -e 'const fs=require("fs");console.log((fs.statSync(process.argv[1]).mode & 0o777).toString(8));' "$3"
      fi
      PATH="\${PATH#*:}" exec stat "$@"`,
    );
    writeShim(
      'find',
      `exec "${nodeBin}" -e '
        const fs=require("fs"),path=require("path");
        const args=process.argv.slice(1);
        const dir=args[0];
        if (args.includes("-maxdepth") && args[args.indexOf("-maxdepth")+1]==="0" && args.includes("-printf")) process.exit(0);
        if (args.includes("-printf")) {
          for (const name of fs.readdirSync(dir)) {
            if (name === ".git") continue;
            const st = fs.lstatSync(path.join(dir, name));
            const k = st.isSymbolicLink() ? "l" : st.isDirectory() ? "d" : st.isFile() ? "f" : "o";
            process.stdout.write(k + "\\t" + st.size + "\\t" + name + "\\0");
          }
          process.exit(0);
        }
        process.exit(1);
      ' "$@"`,
    );
    writeShim(
      'head',
      `if [ "$1" = "-z" ] && [ "$2" = "-n" ]; then
        exec "${nodeBin}" -e 'const n=Number(process.argv[1]);const buf=require("fs").readFileSync(0);const parts=buf.toString("binary").split("\\0");const out=parts.slice(0,n).join("\\0")+(parts.length>n?"\\0":"");process.stdout.write(Buffer.from(out,"binary"));' "$3"
      fi
      PATH="\${PATH#*:}" exec head "$@"`,
    );

    const gnuExec: RemoteExec = (command, opts = {}) =>
      new Promise((resolve, reject) => {
        const child = spawn('sh', ['-c', command], {
          stdio: ['pipe', 'pipe', 'pipe'],
          env: { ...process.env, PATH: `${fakeBin}:${process.env.PATH ?? '/usr/bin:/bin'}` },
        });
        const out: Buffer[] = [];
        let stderr = '';
        child.stdout.on('data', (chunk: Buffer) => out.push(chunk));
        child.stderr.on('data', (chunk: Buffer) => { stderr += chunk.toString('utf8'); });
        child.on('error', reject);
        child.on('exit', (code) => resolve({ stdout: Buffer.concat(out), stderr, code: code ?? 255 }));
        child.stdin.end(opts.input ?? '');
      });

    mkdirSync(join(w.root, 'sub'));
    mkdirSync(join(w.root, '.git'));
    const written = await writeRemoteText(gnuExec, w.root, 'gnu.txt', 'gnu ok\n');
    const read = await readRemoteText(gnuExec, w.root, 'gnu.txt');
    assert.equal(read.text, 'gnu ok\n');
    assert.equal(read.hash, written.hash);
    await writeRemoteText(gnuExec, w.root, 'gnu.txt', 'gnu v2\n', { expectHash: written.hash });
    const gnuBackslash = await writeRemoteText(gnuExec, w.root, 'gnu\\back.txt', 'bs v1\n');
    await writeRemoteText(gnuExec, w.root, 'gnu\\back.txt', 'bs v2\n', { expectHash: gnuBackslash.hash });
    const listed = await listRemoteDir(gnuExec, w.root, '.');
    assert.deepEqual(listed.entries.map((e) => e.name), ['sub', 'gnu.txt', 'gnu\\back.txt']);
    assert.equal(listed.truncated, false);
  } finally { w.done(); }
});

test('forced BSD fallback exercises POSIX canon_path, stat -f, and glob listing even on GNU hosts', async () => {
  const w = workspace();
  const bsdBin = join(w.dir, 'bsd-bin');
  mkdirSync(bsdBin);
  try {
    const nodeBin = process.execPath;
    const writeShim = (name: string, body: string) => {
      const p = join(bsdBin, name);
      writeFileSync(p, `#!/bin/sh\n${body}\n`, { mode: 0o755 });
    };
    writeShim('realpath', 'exit 1');
    writeShim('find', 'exit 1');
    writeShim(
      'head',
      `if [ "$1" = "-z" ]; then exit 1; fi
      PATH="\${PATH#*:}" exec head "$@"`,
    );
    writeShim(
      'stat',
      `if [ "$1" = "-c" ]; then exit 1; fi
      if [ "$1" = "-f" ] && [ "$2" = "%Lp" ]; then
        exec "${nodeBin}" -e 'const fs=require("fs");console.log((fs.statSync(process.argv[1]).mode & 0o777).toString(8));' "$3"
      fi
      if [ "$1" = "-f" ] && [ "$2" = "%z" ]; then
        exec "${nodeBin}" -e 'const fs=require("fs");console.log(fs.lstatSync(process.argv[1]).size);' "$3"
      fi
      PATH="\${PATH#*:}" exec stat "$@"`,
    );

    const bsdExec: RemoteExec = (command, opts = {}) =>
      new Promise((resolve, reject) => {
        const child = spawn('sh', ['-c', command], {
          stdio: ['pipe', 'pipe', 'pipe'],
          env: { ...process.env, PATH: `${bsdBin}:${process.env.PATH ?? '/usr/bin:/bin'}` },
        });
        const out: Buffer[] = [];
        let stderr = '';
        child.stdout.on('data', (chunk: Buffer) => out.push(chunk));
        child.stderr.on('data', (chunk: Buffer) => { stderr += chunk.toString('utf8'); });
        child.on('error', reject);
        child.on('exit', (code) => resolve({ stdout: Buffer.concat(out), stderr, code: code ?? 255 }));
        child.stdin.end(opts.input ?? '');
      });

    mkdirSync(join(w.root, '.git'));
    mkdirSync(join(w.root, 'dir-a'));
    const written = await writeRemoteText(bsdExec, w.root, '.bsd-note.txt', 'bsd v1\n');
    chmodSync(join(w.root, '.bsd-note.txt'), 0o640);
    await writeRemoteText(bsdExec, w.root, '.bsd-note.txt', 'bsd v2\n', { expectHash: written.hash });
    assert.equal(statSync(join(w.root, '.bsd-note.txt')).mode & 0o777, 0o640);
    const read = await readRemoteText(bsdExec, w.root, '.bsd-note.txt');
    assert.equal(read.text, 'bsd v2\n');
    const listed = await listRemoteDir(bsdExec, w.root, '.');
    assert.deepEqual(listed.entries.map((e) => e.name), ['dir-a', '.bsd-note.txt']);
    await assert.rejects(readRemoteText(bsdExec, w.root, '../outside.txt'), (err: any) => err.status === 403);
  } finally { w.done(); }
});

test('the glob listing fallback keeps real sizes when only stat is GNU', async () => {
  const w = workspace();
  const bsdBin = join(w.dir, 'bsd-bin');
  mkdirSync(bsdBin);
  try {
    // No find -printf and no head -z: the glob branch runs, but `stat` is the host's own.
    const writeShim = (name: string, body: string) => {
      writeFileSync(join(bsdBin, name), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
    };
    writeShim('realpath', 'exit 1');
    writeShim('find', 'exit 1');
    writeShim('head', 'if [ "$1" = "-z" ]; then exit 1; fi\nPATH="${PATH#*:}" exec head "$@"');
    const mixedExec: RemoteExec = (command, opts = {}) =>
      new Promise((resolve, reject) => {
        const child = spawn('sh', ['-c', command], {
          stdio: ['pipe', 'pipe', 'pipe'],
          env: { ...process.env, PATH: `${bsdBin}:${process.env.PATH ?? '/usr/bin:/bin'}` },
        });
        const out: Buffer[] = [];
        let stderr = '';
        child.stdout.on('data', (chunk: Buffer) => out.push(chunk));
        child.stderr.on('data', (chunk: Buffer) => { stderr += chunk.toString('utf8'); });
        child.on('error', reject);
        child.on('exit', (code) => resolve({ stdout: Buffer.concat(out), stderr, code: code ?? 255 }));
        child.stdin.end(opts.input ?? '');
      });
    await writeRemoteText(mixedExec, w.root, 'sized.txt', 'seven\n');
    mkdirSync(join(w.root, 'a-dir'));
    const listed = await listRemoteDir(mixedExec, w.root, '.');
    assert.deepEqual(listed.entries.map((e) => e.name), ['a-dir', 'sized.txt']);
    assert.equal(listed.entries.find((e) => e.name === 'sized.txt')?.size, 6);
    assert.equal(Number.isInteger(listed.entries.find((e) => e.name === 'a-dir')?.size), true);
  } finally { w.done(); }
});

test('filenames containing literal backslashes save with matching expectHash across shasum, sha256sum, sha256, and openssl while preserving mode and stale-hash 409', async () => {
  const w = workspace();
  try {
    const nodeBin = process.execPath;
    const backslashName = 'back\\slash\\note.txt';

    // 1. Default host toolchain (macOS/BSD shasum or Linux sha256sum)
    const created = await writeRemoteText(local, w.root, backslashName, 'line one\n');
    chmodSync(join(w.root, backslashName), 0o640);
    const readBack = await readRemoteText(local, w.root, backslashName);
    assert.equal(readBack.text, 'line one\n');
    assert.equal(readBack.hash, created.hash);

    const saved = await writeRemoteText(local, w.root, backslashName, 'line two\n', {
      expectHash: readBack.hash,
    });
    assert.equal(readFileSync(join(w.root, backslashName), 'utf8'), 'line two\n');
    assert.equal(statSync(join(w.root, backslashName)).mode & 0o777, 0o640, '0640 mode must be preserved');

    // Genuine stale expectHash must still reject with 409 and a canonical 64-hex actualHash (no leading backslash)
    await assert.rejects(
      writeRemoteText(local, w.root, backslashName, 'stale overwrite\n', { expectHash: readBack.hash }),
      (err: any) => err.status === 409 && err.details?.actualHash === saved.hash && /^[0-9a-f]{64}$/.test(err.details?.actualHash),
    );
    assert.equal(readFileSync(join(w.root, backslashName), 'utf8'), 'line two\n');
    assert.equal(statSync(join(w.root, backslashName)).mode & 0o777, 0o640);

    const listed = await listRemoteDir(local, w.root, '.');
    assert.deepEqual(listed.entries.map((e) => e.name), [backslashName]);

    // 2. Explicitly exercise isolated shasum-only, BSD sha256-only, openssl-only (with malformed prior tool fallback), and total failure (502)
    const makeIsolatedExec = (setupBins: (binDir: string) => void): RemoteExec => {
      const binDir = mkdtempSync(join(w.dir, 'iso-bin-'));
      // Symlink only core POSIX utilities (excluding sha256sum/shasum/sha256/openssl) so we control exact checksum tool selection.
      for (const util of ['awk', 'cat', 'chmod', 'dirname', 'head', 'mkdir', 'mv', 'pwd', 'readlink', 'rm', 'sh', 'stat', 'tail', 'tr', 'wc']) {
        for (const sysDir of ['/bin', '/usr/bin']) {
          try {
            if (statSync(join(sysDir, util)).isFile()) {
              symlinkSync(join(sysDir, util), join(binDir, util));
              break;
            }
          } catch { /* try next sysDir */ }
        }
      }
      setupBins(binDir);
      return (command, opts = {}) =>
        new Promise((resolve, reject) => {
          const child = spawn('/bin/sh', ['-c', command], {
            stdio: ['pipe', 'pipe', 'pipe'],
            env: { ...process.env, PATH: binDir },
          });
          const out: Buffer[] = [];
          let stderr = '';
          child.stdout.on('data', (chunk: Buffer) => out.push(chunk));
          child.stderr.on('data', (chunk: Buffer) => { stderr += chunk.toString('utf8'); });
          child.on('error', reject);
          child.on('exit', (code) => resolve({ stdout: Buffer.concat(out), stderr, code: code ?? 255 }));
          child.stdin.end(opts.input ?? '');
        });
    };

    // 2a. shasum-only shim that faithfully prepends `\` whenever a backslash filename argument is passed
    const shasumExec = makeIsolatedExec((binDir) => {
      writeFileSync(
        join(binDir, 'shasum'),
        `#!/bin/sh\nexec "${nodeBin}" -e 'const fs=require("fs"),c=require("crypto");const args=process.argv.slice(1).filter(a=>a!=="-a"&&a!=="256");const arg=args[0];const fromStdin=!arg||arg==="-";const buf=fs.readFileSync(fromStdin?0:arg);const hex=c.createHash("sha256").update(buf).digest("hex");const esc=!fromStdin&&/[\\\\\\n]/.test(arg);console.log((esc?"\\\\":"")+hex+"  "+(fromStdin?"-":arg));' -- "$@"\n`,
        { mode: 0o755 },
      );
    });
    const afterShasum = await writeRemoteText(shasumExec, w.root, backslashName, 'via shasum\n', {
      expectHash: saved.hash,
    });
    assert.equal(readFileSync(join(w.root, backslashName), 'utf8'), 'via shasum\n');
    assert.equal(statSync(join(w.root, backslashName)).mode & 0o777, 0o640);

    // 2b. FreeBSD/OpenBSD `sha256 -q` stdin mode (rejecting filename args to prove stdin is used, plus uppercase hex normalization)
    const bsdSha256Exec = makeIsolatedExec((binDir) => {
      writeFileSync(
        join(binDir, 'sha256'),
        `#!/bin/sh\nif [ "$1" != "-q" ] || [ $# -gt 1 ]; then exit 2; fi\nexec "${nodeBin}" -e 'const fs=require("fs"),c=require("crypto");console.log(c.createHash("sha256").update(fs.readFileSync(0)).digest("hex").toUpperCase());'\n`,
        { mode: 0o755 },
      );
    });
    const afterBsdSha = await writeRemoteText(bsdSha256Exec, w.root, backslashName, 'via bsd sha256\n', {
      expectHash: afterShasum.hash,
    });
    assert.equal(readFileSync(join(w.root, backslashName), 'utf8'), 'via bsd sha256\n');

    // 2c. Malformed non-hex output from `sha256` falls back cleanly to `openssl dgst -sha256` stdin
    const opensslFallbackExec = makeIsolatedExec((binDir) => {
      writeFileSync(join(binDir, 'sha256'), '#!/bin/sh\necho "not-a-valid-64-char-hex-digest"\n', { mode: 0o755 });
      writeFileSync(
        join(binDir, 'openssl'),
        `#!/bin/sh\nif [ "$1" != "dgst" ] || [ "$2" != "-sha256" ] || [ $# -gt 2 ]; then exit 2; fi\nexec "${nodeBin}" -e 'const fs=require("fs"),c=require("crypto");console.log("SHA2-256(stdin)= "+c.createHash("sha256").update(fs.readFileSync(0)).digest("hex"));'\n`,
        { mode: 0o755 },
      );
    });
    const afterOpenssl = await writeRemoteText(opensslFallbackExec, w.root, backslashName, 'via openssl\n', {
      expectHash: afterBsdSha.hash,
    });
    assert.equal(readFileSync(join(w.root, backslashName), 'utf8'), 'via openssl\n');
    assert.equal(statSync(join(w.root, backslashName)).mode & 0o777, 0o640);

    // 2d. If every checksum utility is missing or emits invalid output, fail closed with 502 without mutating file
    const brokenChecksumExec = makeIsolatedExec((binDir) => {
      writeFileSync(join(binDir, 'shasum'), '#!/bin/sh\necho "\\\\bad"\n', { mode: 0o755 });
    });
    await assert.rejects(
      writeRemoteText(brokenChecksumExec, w.root, backslashName, 'must not write\n', { expectHash: afterOpenssl.hash }),
      (err: any) => err.status === 502,
    );
    assert.equal(readFileSync(join(w.root, backslashName), 'utf8'), 'via openssl\n');
  } finally { w.done(); }
});

test('strict offset, limit, and expectHash validation rejects empty/boolean coercions while supporting root "/" scope', async () => {
  const w = workspace();
  try {
    const initial = await writeRemoteText(local, w.root, 'strict.txt', '0123456789abcdef\n');
    const numericStringPage = await readRemoteText(local, w.root, 'strict.txt', {
      offset: '4' as unknown as number,
      limit: '6' as unknown as number,
    });
    assert.equal(numericStringPage.text, '456789');

    for (const badOffset of ['', '   ', false, true, [], {}, '1.5', '-1', '10px', NaN]) {
      await assert.rejects(
        readRemoteText(local, w.root, 'strict.txt', { offset: badOffset as unknown as number }),
        (err: any) => err.status === 400,
      );
    }
    for (const badLimit of ['', '   ', false, true, [], {}, '0', '2.5', 'abc', 0, -5, NaN]) {
      await assert.rejects(
        readRemoteText(local, w.root, 'strict.txt', { limit: badLimit as unknown as number }),
        (err: any) => err.status === 400,
      );
    }
    for (const badHash of ['', '   ', 123, true, false, [], {}, 'not-64-hex']) {
      await assert.rejects(
        writeRemoteText(local, w.root, 'strict.txt', 'tampered\n', { expectHash: badHash as unknown as string }),
        (err: any) => err.status === 400,
      );
    }
    assert.equal(readFileSync(join(w.root, 'strict.txt'), 'utf8'), '0123456789abcdef\n');

    // Root "/" workspace containment does not produce a false "//*" mismatch.
    const relFromSlash = join(w.root, 'strict.txt').replace(/^\/+/, '');
    const viaSlashRead = await readRemoteText(local, '/', relFromSlash);
    assert.equal(viaSlashRead.hash, initial.hash);
    const viaSlashWrite = await writeRemoteText(local, '/', join(w.root, 'slash-root.txt'), 'root ok\n');
    assert.equal(viaSlashWrite.size, 8);
    const viaSlashList = await listRemoteDir(local, '/', w.root);
    assert.ok(viaSlashList.entries.some((e) => e.name === 'slash-root.txt'));
  } finally { w.done(); }
});
