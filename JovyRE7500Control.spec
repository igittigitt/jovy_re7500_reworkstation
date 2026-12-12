# -*- mode: python ; coding: utf-8 -*-

import os
import re
from pathlib import Path
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

_version_text = Path('src/version.py').read_text(encoding='utf-8')
_match = re.search(r'__version__\s*=\s*"(\d+)\.(\d+)\.(\d+)"', _version_text)
if not _match:
    raise RuntimeError('Could not parse __version__ from src/version.py')

_major, _minor, _patch = (int(x) for x in _match.groups())
_ver_tuple = (_major, _minor, _patch, 0)
_ver_str = f'{_major}.{_minor}.{_patch}.0'

_version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=_ver_tuple,
        prodvers=_ver_tuple,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    '040904B0',
                    [
                        StringStruct('CompanyName', 'Jovy RE-7500 Project'),
                        StringStruct('FileDescription', 'Jovy RE-7500 Control & Profiler'),
                        StringStruct('FileVersion', _ver_str),
                        StringStruct('InternalName', 'JovyRE7500Control'),
                        StringStruct('OriginalFilename', 'JovyRE7500Control.exe'),
                        StringStruct('ProductName', 'Jovy RE-7500 Control & Profiler'),
                        StringStruct('ProductVersion', f'{_major}.{_minor}.{_patch}'),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
    ],
)

a = Analysis(
    ['src/main.py'],
    pathex=['src'],
    binaries=[],
    datas=[('src/assets/tc_positioning.png', 'assets'), ('src/assets/chip_nudge_test.png', 'assets')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=os.environ.get('JOVY_EXE_NAME', 'JovyRE7500Control'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=_version_info,
)
