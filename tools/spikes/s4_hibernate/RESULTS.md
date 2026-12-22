# S4 spike results - hibernate-to-disk

Generated 2026-12-21 23:57 · QEMU QEMU emulator version 11.1.3 (qemu-11.1.3-1.fc45) · accel=kvm

| Scenario | Status | Migrate | State size | Restore | RAM match | NVRAM (save/restore) | Disk (save/restore) | Error |
|---|---|---|---|---|---|---|---|---|
| bios-file | ok | completed (0.2s) | 1.1 MB | completed | yes | missing / missing | - / - |  |
| bios-exec | ok | completed (0.21s) | 1.1 MB | completed | yes | missing / missing | - / - |  |
| dbus-2d | ok | completed (0.2s) | 1.1 MB | completed | yes | missing / missing | - / - |  |
| uefi-pflash | ok | completed (0.21s) | 3.1 MB | completed | yes | 6ed987af3a3c155b / 6ed987af3a3c155b | - / - |  |
| disk-qcow2 | ok | completed (0.21s) | 1.1 MB | completed | yes | missing / missing | 196640/1797922658144596340 / 196640/1797922658144596340 |  |
| gl-none | failed | - (0.0s) | 0.0 MB | - | - | - / - | - / - | QEMU did not start: could not connect to QMP socket /tmp/opencode/s4-gl-none-gu5r2j7x/run/qmp.sock: Failed to establish connection: [Errno 111] Connection refus |
| gl-dbus | failed | - (0.0s) | 0.0 MB | - | - | - / - | - / - | QmpError: QMP command 'migrate' failed: virgl is not yet migratable |
