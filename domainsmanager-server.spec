# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_data_files

a = Analysis(
    ['domainsmanager_api/server.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        ('frontend/dist', 'domainsmanager_api/frontend'),
        ('domainsmanager_api/email_templates', 'domainsmanager_api/email_templates'),
        ('alembic.ini', 'domainsmanager_persistence'),
        ('migrations', 'domainsmanager_persistence/migrations'),
        *collect_data_files('captcha'),
        *collect_data_files('tldextract'),
    ],
    hiddenimports=['aiosqlite', 'asyncpg'],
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
    name='domainsmanager-server',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
