# Fusion acceptance with Ableton Live and World of Warcraft: Forever

This adds a real-app acceptance case to the two-desktop owner GUI. Keep it open until both apps run in distinct Fusion guests during one measured interval. A native Mac app alongside a single guest is a separate fallback case. The owned Chromium and relay fixtures qualify their own components.

## Compatibility before provisioning

| Check | Published evidence and remaining proof |
| --- | --- |
| Fusion and Windows | On Apple silicon, Fusion runs Arm64 guests. Broadcom excludes macOS Arm guests and documents Windows 11 Arm plus DirectX 11 acceleration with VMware Tools. Confirm the exact Fusion build, host macOS build, Windows Arm release/build and Tools combination. Record the signed installer, ARM64 ISO provenance, edition, vTPM, UEFI and Secure Boot before a live start. [Broadcom Arm guest compatibility](https://knowledge.broadcom.com/external/article/315602/) · [Fusion Windows Arm guidance](https://knowledge.broadcom.com/external/article/375069/powering-on-windows-11-vm-on-vmware-fusi.html) · [Windows Arm media](https://www.microsoft.com/en-us/software-download/windows11arm64) |
| Ableton | Live 12 lists 8 GB RAM and about 6 GB for the base Windows installation. Ableton lists Prism support for Windows Arm and recommends ASIO. Use an official Live 12 build available under the owner’s license and confirm the Windows executable architecture, edition and exact version. First test the app with an owned audio clip, stock devices and the supported guest audio endpoint. Record the driver, sample rate, buffer, playback and dropouts separately from a successful offline export. Verify any additional driver and plug-in support before including it. [Live requirements](https://help.ableton.com/hc/en-us/articles/115001663530-Live-Minimum-System-Requirements) · [Live 12 release notes](https://www.ableton.com/en/release-notes/live-12/) · [Ableton Windows audio guidance](https://help.ableton.com/hc/en-us/articles/209071469-Optimizing-Windows-for-Audio) |
| WoW: Forever | Blizzard lists a DirectX 12-capable 4 GB GPU, 8 GB RAM, and 128 GB free SSD capacity as Windows minimums. Fusion’s documented DirectX 11 path does not establish that requirement. Confirm vendor support for the selected Forever build, Windows Arm/virtual GPU and any required controls before sign-in. Compare the full product, branch, version and build from the authorized client. Record the actual Windows executable architecture and display feature levels, including the adapter and driver in `dxdiag`. Keep the case open if the vendor requirements cannot be met. [Battle.net Forever requirements](https://tw.shop.battle.net/en-us/product/world-of-warcraft-forever) · [Fusion Windows Arm features](https://knowledge.broadcom.com/external/article/315609/) · [Windows on Arm limitations](https://support.microsoft.com/en-us/windows/experience/platform-variants/windows-arm-based-pcs-faq) |
| Licenses | Confirm rights for each running Windows guest under the exact license terms. Record the Ableton authorization status for the assigned guest and the owner’s WoW subscription or game time. Keep keys, authorization files, Battle.net caches, game profiles and personal app data out of the baseline. Authorize only the assigned app in each guest after the clones are distinct. [Microsoft license terms](https://www.microsoft.com/en-us/useterms/) · [Live authorization](https://help.ableton.com/hc/en-us/articles/209771885-Authorizing-Live-on-a-new-computer) · [Battle.net Forever requirements](https://tw.shop.battle.net/en-us/product/world-of-warcraft-forever) |

### First Windows guest preflight

Microsoft currently lists Windows 11 26H2 on its official Arm64 download
page. After confirming the exact Fusion host and guest support and obtaining
the approved media, record the ISO language, edition and SHA-256 from
Microsoft's verification table. Check the installed guest build separately.
Microsoft documents AVX2 emulation in Prism on 24H2 and newer and requires
compatible Arm64 drivers. For Ableton, verify audible playback through the
guest audio device with stock devices before checking the export. For a
separate ASIO interface, confirm the exact model's Arm64 driver and availability
without interrupting the host's audio. Schedule the guest Ableton test with
the Mac copy of Live closed if both use the same single-user license.
[Windows Arm64 ISO](https://www.microsoft.com/en-us/software-download/windows11arm64) ·
[Prism CPU support](https://learn.microsoft.com/en-us/windows/arm/apps-on-arm-program-compat-troubleshooter) ·
[Windows Arm driver requirements](https://learn.microsoft.com/en-us/windows/arm/faq) ·
[Ableton license use](https://www.ableton.com/en/live-manual/12/first-steps/)

Before installing the game, verify that the supported Windows guest driver
exposes suitable hardware acceleration and sufficient graphics memory for
Forever. Record the actual adapter, hardware feature levels, and dedicated and
shared memory separately. The Windows DirectX runtime version by itself gives
no evidence of GPU capabilities. Leave the WoW lane open if only the published
Fusion DirectX 11 route can be established. Verify this before allocating or
cloning the second Windows guest. A Windows-capable private display,
input and saved-readback endpoint must pass the owned fixture on each guest
before joining the owner GUI. The existing Linux guest tests qualify their
Linux implementation. [Microsoft graphics feature levels](https://learn.microsoft.com/en-us/windows/win32/direct3d12/hardware-feature-levels) ·
[Blizzard Forever GPU requirements](https://news.blizzard.com/en-us/article/24301512/world-of-warcraft-forever-gpu-requirements) ·
[Broadcom Windows Arm graphics](https://knowledge.broadcom.com/external/article/315609/)

### Windows build and driver evidence

Record the exact installed macOS build and the independently observed
Windows build separately for each app. The Live 12.4.2 release appears in
Ableton’s release notes. The Windows installer archive requires sign-in, so
verify the entitled edition and installer when the owner authorizes that
step. For Forever use the installed Windows client’s product, branch and
full version. The local macOS package version establishes only its own
build. [Live 12 release notes](https://www.ableton.com/en/release-notes/live-12/) ·
[Ableton installer archive](https://www.ableton.com/en/download/archive/)

Once a supported Windows guest is available in an authorized window, use
`(Get-Item -LiteralPath $exe).VersionInfo` and
`Get-AuthenticodeSignature -LiteralPath $exe` on the exact installed
executables. Keep the local evidence for file version, product version,
PE machine architecture and signature status. Record the exact VMware
Tools and display driver versions from the same guest as the `dxdiag`
report. Blizzard calls out RGBA16F UAV support in compute shaders for
Forever. Confirm support for the exact virtual adapter and driver before
sign-in. An OS DirectX version or nominal allocated video memory alone is
insufficient. [Microsoft version info](https://learn.microsoft.com/en-us/dotnet/api/system.diagnostics.fileversioninfo) ·
[Microsoft Authenticode check](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.security/get-authenticodesignature) ·
[Microsoft PE format](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format) ·
[Blizzard Forever GPU note](https://news.blizzard.com/en-us/article/24301512/world-of-warcraft-forever-gpu-requirements)

## Clone and budget

1. After compatibility, license and owner approval, create one clean Windows Arm baseline using official media and Tools on approved SSD-backed storage. Keep it free of accounts and app activations. Use Microsoft’s Windows generalization procedure and shut down before taking two Fusion full clones. Verify new VM, disk, NIC, Windows and vTPM identities on the selected build. Keep the baseline powered off during tests. Record private endpoint fingerprints and separate persistent Codex bindings. [Microsoft Windows generalization guidance](https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/sysprep--generalize--a-windows-installation?view=windows-11) · [Broadcom’s Fusion copy and identity guidance](https://knowledge.broadcom.com/external/article/344574)
2. Start sizing at 8 GiB and 4 vCPUs for Ableton and 12 GiB and 4 vCPUs for the first WoW measurement, below Blizzard’s 16 GB recommendation. On a 32 GiB Mac this leaves 12 GiB before hypervisor overhead, shared graphics and the host workload. Measure each app alone first. Compare memory pressure, swap change, host responsiveness, frame behavior and audio under both workloads. Stop or resize if the host cannot carry its scheduled work. Reserve about 128 GiB for the Ableton guest and 256 GiB for the WoW guest, plus the baseline, installer, export, update and snapshot space. Confirm actual SSD behavior and usable free space before provisioning.
3. Verify approved display and input routes using owned Windows fixtures first. Keep both guests on private management endpoints. Permit normal Blizzard connectivity for the owner’s game guest only once the authorized live test starts. Verify wrong and revoked routes dispatch zero events into the fixtures before opening either production app.

## Authorized live sequence

1. Start in a separately agreed owner window. Check the exact Mac display, window and pointer owner before input and recheck after any focus change. Verify two distinct assigned guest IDs, displays and authenticated Codex bindings. Keep the host pointer available and record normal host interaction during the paired run.
2. In Alpha, open a disposable Live Set with an owned audio clip and stock processing. Export a 48 kHz, 24-bit stereo PCM WAV to Alpha’s private storage. Capture render start and finish on the common clock. Reopen the file to verify its frame count, audible signal and SHA-256, then reopen from the same guest after the owner GUI restarts. Record frame or audio problems separately. [Ableton export workflow](https://www.ableton.com/en/live-manual/12/managing-files-and-sets/#exporting-audio-and-video)
3. In Beta, the owner uses a supported manual input route for one ordinary WoW interaction. Record the observed game outcome and a separate local receipt with the exact game build, interaction interval and reopen readback. Keep the Codex pairing available as route evidence. Blizzard prohibits unauthorized gameplay automation and input mirroring. Agent gameplay stays out of scope without explicit Blizzard authorization. If the environment is refused, record the gate and stop. [Blizzard EULA](https://www.blizzard.com/en-us/legal/08b946df-660a-40e4-a072-1fbde65173b1/blizzard-end-user-license-agreement) · [Blizzard input policy](https://us.forums.blizzard.com/en/wow/t/policy-update-for-input-broadcasting-may-2021/956611)
4. Verify the render and manual interaction overlapped after clock uncertainty. Reconcile the two distinct saved outputs, the exact bindings after restart, rejected crossover, and the host pointer check. Keep license evidence, personal clips, account details, screenshots and artifacts local.

### Check the saved Ableton export after reopen

Collect a private copy from the assigned Alpha guest immediately after export.
After the owner GUI restarts and authenticates Alpha's original route, reopen
the original saved file in that guest and collect a second copy from the same
guest location. Keep both copies outside the source tree. Run from the project
root, substituting the two local copy paths.

```sh
python3 -B fusion-real-app-evidence.py --compare-exports "$saved_copy" "$reopened_copy"
```

Exit `0` and `export_readback_matches: true` confirm non-silent 48 kHz,
24-bit stereo PCM with the same SHA-256 and frame count. Exit `1` means the
comparison failed. Use the independent Alpha route receipts to substantiate
where and when the two copies were collected. The command reports file readback
only and keeps `live_acceptance_verified` false.

## Offline rehearsal

Run `python3 -B fusion-real-app-evidence.py --self-test`. The test uses an owned synthetic WAV and disposable receipts. It checks exact file readback, distinct bindings across restart and conservative overlap. It never launches either application or marks the real-app case passed.
