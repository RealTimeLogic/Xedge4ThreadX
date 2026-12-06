"""Generate this RT1020 profile's resources using the public Windows generator."""
import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from sources import ROOT, inspect


def write_changed(path, data):
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)


def verify_opcua(archive, source):
    expected = set()
    for line in (source / 'build/opcua-min.txt').read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        folder, *excluded = line.split()
        for path in (source / 'src/opcua' / folder).glob('*.lua'):
            if not any(fnmatch.fnmatchcase(path.name, mask) for mask in excluded):
                expected.add('.lua/opcua/' + path.relative_to(source / 'src/opcua').as_posix())
    actual = {name for name in archive.namelist() if name.startswith('.lua/opcua/') and not name.endswith('/')}
    if not expected or actual != expected:
        raise RuntimeError(f'OPC UA minimal profile mismatch: missing={sorted(expected-actual)}, extra={sorted(actual-expected)}')
    return len(expected)


def generate(output):
    revisions = inspect()
    source = ROOT / 'BAS-Resources'
    output = output.resolve()
    if output == ROOT or output.is_relative_to(source) or output.is_relative_to(ROOT / 'BAS'):
        raise RuntimeError('Resource output must be a separate build directory')
    output.mkdir(parents=True, exist_ok=True)
    inputs = {}
    # A new isolated directory prevents optional neighboring repositories or
    # old generated files from changing this fixed native-softTPM profile.
    with tempfile.TemporaryDirectory(prefix='stage-', dir=output) as temporary:
        stage = Path(temporary) / 'BAS-Resources'
        for name in ('core', 'xedge', 'opcua'):
            origin = source / 'src' / name
            shutil.copytree(origin, stage / 'src' / name,
                            ignore=shutil.ignore_patterns('*~', '*.bak', '.git'))
            for p in sorted(origin.rglob('*')):
                if p.is_file() and not p.name.endswith(('~', '.bak')):
                    inputs[p.relative_to(source).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        work = stage / 'build'
        work.mkdir()
        generators = [source / 'build' / name for name in
                      ('Xedge.cmd', 'copy-opcua.cmd', 'opcua-min.txt', 'resource-zip.cmd', 'luapack.lua')]
        for generator in generators:
            shutil.copyfile(generator, work / generator.name)
        windows = source / 'tools/windows'
        for p in (*generators, windows / 'zip.exe', windows / 'bin2c.exe', windows / 'xlua.exe'):
            if not p.is_file():
                raise RuntimeError('Missing public resource tool: ' + str(p))
            inputs[p.relative_to(source).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        env = os.environ.copy()
        env.update(BA_ENABLE_LUA_OPCUA='3', SHARKSSL_PSA_CONSUMER='0',
                   MinifyXedgeZip='no', NO_BIN2C='1')
        env['PATH'] = str(windows) + os.pathsep + env['PATH']
        subprocess.run(['cmd.exe', '/d', '/c', 'Xedge.cmd'], cwd=work, env=env, check=True)
        # The shared packager verifies Lua minification. Verify its unmodified
        # staging input separately to identify the selected TPM backend.
        tpm = (source / 'src/xedge/.lua/tpm.lua').read_bytes()
        if (work / 'XedgeBuild/.lua/tpm.lua').read_bytes() != tpm:
            raise RuntimeError('Resource TPM backend does not match native SharkSSL')
        archive_path = output / 'Xedge.zip'
        normalized = work / 'normalized.zip'
        with zipfile.ZipFile(work / 'Xedge.zip') as original, zipfile.ZipFile(normalized, 'w') as archive:
            if original.testzip() is not None:
                raise RuntimeError('Public generator produced a corrupt archive')
            for name in sorted(original.namelist()):
                if name.endswith('/'):
                    continue
                info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, original.read(name), compresslevel=9)
        with zipfile.ZipFile(normalized) as archive:
            names = archive.namelist()
            for name in ('.config', '.lua/tpm.lua', '.lua/seed.lua', '.lua/acme/runtime.lua',
                         '.lua/opcua/api.lua', '.lua/opcua/model/packed_provider.lua'):
                if name not in names:
                    raise RuntimeError('Required resource absent: ' + name)
            if '.certificate/cacert.shark' in names:
                raise RuntimeError('This profile uses the CA store compiled into BAS')
            opcua_count = verify_opcua(archive, source)
            lua_minified = archive.read('.lua/tpm.lua') != tpm
        cfile = work / 'XedgeZip.c'
        subprocess.run([str(windows / 'bin2c.exe'), '-z', 'getLspZipReader',
                        normalized.name, cfile.name], cwd=work, check=True)
        write_changed(archive_path, normalized.read_bytes())
        guard = (b'#include "TargConfig.h"\n'
                 b'#if BA_ENABLE_LUA_OPCUA != 3 || SHARKSSL_PSA_CONSUMER\n'
                 b'#error Xedge resources require minimal OPC UA and native SharkSSL\n'
                 b'#endif\n')
        write_changed(output / 'XedgeZip.c', guard + cfile.read_bytes().replace(b'\r\n', b'\n'))
    manifest = {'submodules': revisions, 'opcua': True, 'opcua_profile': 'min',
                'opcua_selector': 3, 'opcua_lua_files': opcua_count, 'psa': False,
                'minified': lua_minified, 'js_css_minified': False,
                'files': {p: hashlib.sha256((output / p).read_bytes()).hexdigest()
                          for p in ('Xedge.zip', 'XedgeZip.c')}, 'inputs': inputs,
                'entries': names}
    write_changed(output / 'resources.json', (json.dumps(manifest, indent=2) + '\n').encode())
    print('Generated', len(names), 'resources in', output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    generate(parser.parse_args().output)
