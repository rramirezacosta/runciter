# 0.1 QA checklist

Manual checks before tagging a release. Run on a clean user account (or with
`XDG_*` dirs pointed at a scratch location) on Fedora and on Ubuntu LTS, both
from the Flatpak.

## Automated gates

Run `make release-check`: ruff lint/format, strict mypy, the full pytest suite,
AppStream validation and desktop-file validation. Two smoke tests run
automatically where their host requirements are met:

- `test_windows11_preset_launches_with_secure_boot_and_tpm` (needs Secure Boot
  OVMF and swtpm) verifies the Windows 11 device model launches.
- `tests/test_aarch64_smoke.py` (needs a native aarch64 host, QEMU and AAVMF)
  boots a native aarch64 guest.

## First run

- [ ] Fresh install starts with no console errors; the onboarding dialog lists
      KVM/QEMU/GL/firmware correctly.
- [ ] Without `/dev/kvm` the app still starts and warns that VMs will be slow
      (TCG).
- [ ] Main window empty state shows the "Create your first VM" button.

## Create & install

- [ ] New VM wizard: pick Linux preset, choose an ISO, create with defaults.
- [ ] The disk is created under the VM directory and the VM appears selected.
- [ ] Run starts the VM and the console window opens on the first frame.
- [ ] Install a distro end to end with mouse + keyboard inside the console.
- [x] Windows 11 preset is labelled experimental and boots the installer with
      Secure Boot + vTPM (when the Windows module is present); the install was
      completed end to end.

## Console

- [ ] Keyboard and mouse work; Ctrl+Alt releases input.
- [ ] Pause/Resume and Reset work from the console toolbar.
- [ ] Closing the console never stops the VM.
- [ ] Guest shutdown closes cleanly with a notification; a QEMU crash shows
      the log tail and an error state.
- [ ] Fullscreen toggles (F11) and the guest scales with letterboxing.

## Lifecycle from the main window

- [ ] Run / Pause / Resume / Stop update the row and detail within a second.
- [ ] Stop is graceful (ACPI) and falls back to quit/kill after the timeout.
- [ ] Killing QEMU externally surfaces "unexpected exit" with the log tail.
- [ ] Quitting with running VMs prompts (no tray) or hides to the tray (with
      a StatusNotifierItem host) and stops VMs gracefully on Quit.

## Settings

- [ ] Every page saves instantly; restarting the app keeps the values.
- [ ] Editing is blocked while the VM runs, with the banner explaining why.
- [ ] Disk add/grow/remove work; removing deletes the file after confirming.
- [ ] Port forwards validate duplicates; MAC regenerate persists.
- [ ] Snapshot create/restore/delete round-trips on a stopped VM.

## Appearance & accessibility

- [ ] Light and dark themes both match the tokens; switching the scheme in
      Preferences restyles every open window.
- [ ] Tab through the main window, wizard, console, settings and preferences:
      every stop has a visible focus ring and nothing traps focus.
- [ ] The selected VM row exposes its quick action without a pointer, and the
      context menu opens with the Menu key / Shift+F10.
- [ ] Text remains readable in high-contrast mode; status is never conveyed by
      color alone.
- [ ] At 760×540 (and with text scaling) nothing clips or becomes unreachable;
      hero badges collapse into the `+N` pill.
- [ ] Orca reads the main window controls and the wizard steps.
- [ ] With `LANGUAGE=es` (after `make translations`) the main window, wizard
      and dialogs read in Spanish and no `{}` placeholders leak into the UI.
- [ ] Guest tiles and stat cards render with the bundled Inter font
      (`fc-match Inter` should not be required).
- [ ] Empty state shows the illustration; a VM on an unmounted disk shows the
      "disk image not available" hints instead of a traceback.

## Packaging

- [ ] `flatpak run io.github.rramirezacosta.runciter --version` works.
- [ ] A VM boots from inside the Flatpak with KVM + DRI access.
- [ ] Files at arbitrary host paths (ISO on another disk) can be used.
- [ ] No console warnings from GL/dmabuf on Intel, AMD and NVIDIA hosts.
- [ ] AppStream metadata validates (`appstreamcli validate`), icon renders in
      the app grid, desktop file launches the app.

## Hibernate

- [ ] Hibernate a running VM (GL off): QEMU stops and the row/detail show
      Hibernated within a second.
- [ ] Resume restores the guest exactly (open windows and apps still there)
      and returns to Running (or stays Paused if it was paused).
- [ ] Starting a hibernated VM is refused with a hint; Discard then boots it
      normally.
- [ ] Restore is refused after changing hardware settings (unless forced) and
      after a disk/NVRAM change.
- [ ] Hibernate is refused with a clear message for GL-on, virtiofs shares,
      USB passthrough and vTPM.
- [ ] Disk full or a QEMU crash during save leaves no half-written state and
      the VM stays usable.
- [ ] `hibernate/` is 0700 and `state.bin` is 0600; deleting the VM removes it.
- [ ] Hibernate/resume work from the Flatpak build.
