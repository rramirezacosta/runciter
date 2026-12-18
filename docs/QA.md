# 0.1 QA checklist

Manual checks before tagging a release. Run on a clean user account (or with
`XDG_*` dirs pointed at a scratch location) on Fedora and on Ubuntu LTS, both
from the Flatpak.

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
- [ ] Windows 11 preset is labelled experimental and boots the installer with
      Secure Boot + vTPM (when the Windows module is present).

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

## Packaging

- [ ] `flatpak run io.github.rramirezacosta.runciter --version` works.
- [ ] A VM boots from inside the Flatpak with KVM + DRI access.
- [ ] Files at arbitrary host paths (ISO on another disk) can be used.
- [ ] No console warnings from GL/dmabuf on Intel, AMD and NVIDIA hosts.
- [ ] AppStream metadata validates (`appstreamcli validate`), icon renders in
      the app grid, desktop file launches the app.
