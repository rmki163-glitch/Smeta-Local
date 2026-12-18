# -*- mode: python ; coding: utf-8 -*-
# Сборка «Система учёта смет» — чистая, для новой инсталляции.
# Отличие от build.spec: без smeta_clean.db внутри exe.
# При первом запуске create_all создаёт пустую базу, тариф импортируется
# из bundled Excel (tarif_smr.xlsx / tarif_inj.xlsx, ~1 минута).

a = Analysis(
    ['run_app.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        ('app/templates', 'app/templates'),
        ('static', 'static'),
        ('resources/smeta_template.xlsx', '.'),
        ('resources/tarif_smr.xlsx', '.'),
        ('resources/tarif_inj.xlsx', '.'),
        ('resources/ЧИТАЙ_ТАРИФ.txt', '.'),
    ],
    hiddenimports=[
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.h11_impl',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='СистемаУчётаСмет',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='СистемаУчётаСмет_Чистая',
)
