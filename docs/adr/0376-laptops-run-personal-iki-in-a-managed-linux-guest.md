# 0376. Laptops run personal Iki in a managed Linux guest

- Status: Accepted
- Date: 2026-12-07
- Builds on: [0360](0360-a-signed-installer-runs-iki-on-one-machine.md),
  [0358](0358-personal-setup-uses-a-passkey-for-one-owner.md)

## Context

ADR 0360 runs Iki for one person on their own Linux machine, on its loopback,
with a passkey. Most people trying Iki have a Mac or a Windows laptop. ADR 0360
chose Lima with Apple's Virtualization framework on macOS, and a dedicated
Ubuntu instance under WSL 2 with systemd on Windows, so that the installer
runs unchanged in a Linux guest. What remained was the tool that makes and
runs that guest, and the boundary between the guest and the laptop.

A laptop is not a server. It runs a person's other work: a dev server on
`localhost:3000`, a password manager's agent, a database for a course. Those
listen on the laptop's loopback because they trust everything that can reach
it. The guest must not widen that: neither Iki's listeners nor the guest's
pods may reach what only the laptop's own programs should.

## Decision

### One host tool, the same installer

`iki-personal` is a Rust program in the worker workspace, for Apple-silicon
and Intel Macs and x86-64 Windows. It makes the guest, hands it the verified
installer archive, and runs `install.py` in it as root with `--loopback
--access personal --managed-guest lima|wsl`. Everything Iki needs inside the
guest is the Linux personal install of ADR 0360: k3s, the chart, the socket
units on the guest's loopback, the passkey link. The host tool adds nothing
the installer could do itself.

If Ubuntu needs packages before Python is available, embed the same apt
lock verifier as the installer. Hold the verified lock across the package
index refresh and installation, with a bounded wait for dpkg. WSL hands
the backup mount to the installed guest's service controller. The only
direct systemd query on the laptop path checks guest boot readiness.

Its commands are the installer's, run from the laptop: `preflight`,
`install` (which resumes), `status`, `start`, `stop`, `restart`, `upgrade`,
`backup configure|run|status`, `restore-test`, `owner-reset`, `samples load`
and `uninstall`.

- **macOS: Lima.** A Lima VM (`vmType: vz`) under iki-personal's own
  `LIMA_HOME` in `~/Library/Application Support/Iki`, so a person's own Lima
  VMs are untouched. Lima itself is unpacked there from a pinned release.
  The guest boots the pinned Ubuntu 24.04 cloud image. Defaults: 4 CPUs,
  10 GiB of memory, a 64 GiB disk that grows as used; `--cpus`,
  `--memory-gib` and `--disk-gib` change them.
- **Windows: WSL 2.** A distribution named `Iki`, imported from Ubuntu's
  pinned 24.04 WSL image into `%LOCALAPPDATA%\Iki\wsl`, with systemd. WSL
  sizes one VM for all of a person's distributions in their own
  `.wslconfig`, which iki-personal reads and never writes. The preflight
  asks for 10 GiB there when WSL's default (half the computer's memory)
  is less.

The pins (Lima's archives, the Ubuntu images, the WSL versions) are in the
installer's dependency lock (`deploy/installer/dependencies.json`), each by
URL and SHA-256 and at least three days old. The release packaging checks
them like the k3s pins.

### What the guest sees of the laptop

Nothing but what the person gives it. The Lima template mounts no folder,
turns off containerd, SSH agent forwarding and the host's SSH keys, and adds
no network. The WSL distribution's `wsl.conf` turns off drive automounting,
`/etc/fstab` mounts, Windows interop (running Windows programs, and Windows'
`PATH`) and the GPU. WSL still registers its binfmt entry for Windows
programs, whatever `wsl.conf` says, but with interop off none runs: the
drill mounts `C:` itself, as the guest's root could, and its `whoami.exe` is
refused. `backup configure --backup-folder DIR` gives the guest
one laptop folder, at `/mnt/backups`, for its encrypted backups: a Lima
mount, or a systemd drvfs mount unit with `noexec,nosuid,nodev`.

### What the laptop sees of the guest

Iki and its files, on the laptop's loopback, and nothing else.

- **Lima** forwards guest ports 8460 and 8461 to the Mac's `127.0.0.1`. A
  last rule ignores every other port, either protocol, on any guest address,
  so k3s's API server and kubelet stay in the guest. Lima takes the first
  matching rule.
- **WSL** forwards a guest's loopback listeners to Windows' `127.0.0.1` and
  `::1` (`localhostForwarding`). The guest's socket units listen on its
  loopback. With NAT, the default, Windows' relay listens on the loopback
  only. With mirrored networking, the guest shares Windows' addresses, and
  the installer's firewall drops what another machine sends to anything but
  Iki's own ports, as on a Linux server (ADR 0360). Windows Server has no
  mirrored networking (WSL falls back to none), so the preflight refuses it
  there.

The relay residual is accepted: under NAT, WSL's relay also forwards the
k3s API server's and kubelet's guest ports to Windows' loopback, where only
the laptop's own programs reach them, as on a Linux laptop. Both require
credentials that stay in the guest.

### Iki's pods never reach the laptop's loopback

A pod is code Iki runs: plugins, actions, a worker. The guest's root is the
laptop's user by another name, so the guest itself may reach the laptop.
Pods may not.

The installer's loopback mode gains a pod guard in its nftables table, on
every loopback install, Linux laptops included. Pods (10.42.0.0/16) may ask
for DNS and talk to the API server and kubelet, which the cluster needs. A
pod's replies pass too: the kubelet's probes and the API server's calls
start on the machine. Pods have IPv4 addresses alone (k3s's default single
stack), so IPv6 traffic is the machine's own and passes. Every other packet from a pod to an address of the machine itself is dropped
(`fib daddr type local`). That covers the guest's own addresses, which under
WSL's mirrored networking are Windows' own. For a managed guest, a `laptop`
set also holds the laptop's addresses as the guest sees them: its default
gateways (the Mac's, through Lima's user network, and Windows', through WSL's
NAT) and `host.lima.internal`, Lima's name for the Mac's loopback.
`iki-host-guard.service` fills the set at each boot, before k3s starts. k3s
waits if the guest has no route yet.

A service the laptop already offers its whole network, on an address the
guest can't name, is reachable from pods as from any machine on that
network. That is no wider than the network itself.

### Release and verification

`iki-personal` is built in the release workflow with the release repository
built in. It verifies the installer archive's cosign bundle offline against
Sigstore's trusted root before using anything in it. The bundle must come
from the release workflow at the version's tag, through GitHub Actions'
issuer. A build from source can't check a signature. It installs only an
archive the person names whose `.sha256` matches, and says so. The release
signs iki-personal's archives with cosign and attests their SLSA provenance.
People verify them with `gh attestation verify` before running them.

Apple notarization and Authenticode signing are deferred. They need an
Apple Developer ID and a Windows code-signing certificate or Azure Trusted
Signing: a recurring cost and an identity decision not yet made. Until then,
a browser-downloaded binary warns, and docs/installer.md says how to verify
it and run it.

### Commands that keep their promises

- The preflight reads the laptop without changing it: OS version, CPU
  architecture and Rosetta, virtualization (`kern.hv_support`, Windows'
  hypervisor), memory, CPUs, disk, Iki's ports, WSL's version and
  `.wslconfig`, and a guest of Iki's name made by something else. WSL's
  `bridged`, `none` and `consomme` networking are refused, because
  `localhostForwarding` and the guard's view of the laptop assume NAT or
  mirrored. It downloads nothing. Without `--archive` it checks against the
  pins built into the binary.
- The owner's name and email reach the guest on standard input, never in a
  command line. The one-time link comes back to the terminal, or with
  `--invitation-out` to a new 0600 file. It is removed from the guest once
  read.
- `stop` asks the guest's installer to power off, which waits for a running
  backup or restore test like `restart` (ADR 0360). iki-personal then makes
  sure the guest is down. WSL keeps a distribution running only while a
  session is open, so `start` holds one open with no window, and `stop` ends
  it. That session starts through `Start-Process`, which hands it none of
  iki-personal's handles: a script or an agent reading iki-personal's output
  sees it end.
- `uninstall` needs the installation's ID typed back
  (`--confirm-delete ID`). It removes the guest and iki-personal's files and
  leaves the backups where they are.

### Qualification

`laptop-drill.yml` runs `scripts/ci/laptop_drill.py` nightly, on demand and
on `drill/**` branches, on a Windows runner with WSL 2's NAT networking and
`memory=10GB`. The report records the guest's peak sampled memory use and
least available memory during installation, backup and restore testing, and
upgrade. A lower limit needs to pass the same stages with its own measurements.
GitHub's Apple-silicon runners can't nest a VM, so
`scripts/ci/laptop-drill-mac.sh` runs the same drill on a real Apple-silicon
Mac in one command, from the arm64 archives the workflow builds. Linux
laptops run the installer's own personal drill (ADR 0360). Each leg installs
from the commit's own archives. Each checks:

- every listener the install adds to the laptop is on the loopback, and the
  drill fails on any other. The one exception is Windows' own NetBIOS
  (`System`), which Windows binds to its address on WSL's virtual switch
  whenever any distribution starts. Only WSL's guests reach that switch, and
  to Iki's pods that address is the laptop's gateway, in the guard's set;
- a canary on the laptop's `127.0.0.1` (and, on Windows, one on every
  address) is out of reach of a pod through every address the guest knows
  the laptop by, while the guest's own root reaches one (the positive
  control). On a Mac the root reaches the loopback canary through Lima's
  host address. Under WSL's NAT, Windows' loopback is out of the guest's
  reach altogether, and its firewall keeps the guest off every other
  address, so the drill lets the canaries through the firewall, as a person
  allowing a program would, and the root reaches the every-address one;
- nothing of the laptop is mounted in the guest, and no Windows program runs
  from it, even from a drive the drill mounts itself;
- the passkey made in the laptop's Chromium at `http://localhost:8460` signs
  in again after stop and start and after the upgrade;
- a backup to a laptop folder and a restore test;
- owner-reset, the upgrade, and an uninstall that leaves the backups and no
  listener;
- that iki-personal leaves nothing holding its output open.

On the Apple-silicon Mac (macOS 15.7.7) and on Windows with NAT networking,
no pod reached a canary through any address, and the guest's root did.

Unit tests prove the firewall in a network namespace of their own: pods
reach neither the machine nor the laptop's addresses, while the machine's
own connections to pods, and IPv6, pass.

Two setups have no runner. Windows Server, the only Windows GitHub offers,
has no mirrored networking, so mirrored mode is covered by the unit tests
and the listener rules but not drilled end to end. The Intel Mac runner's
guest is itself nested: k3s took five minutes to start there, and Iki's pods
missed their deadlines. Intel Macs are built and preflighted, and the
preflight says they aren't tested.

## Consequences

A person on a Mac or Windows laptop installs Iki with one command and gets
the Linux installer's guarantees. The cost is a guest of 10 GiB of memory
and a disk that grows to 64 GiB.

The guest's boundary is drilled on Apple-silicon Macs and on Windows with
NAT networking. Windows on Arm and start-at-login are not supported yet.
Intel Macs aren't the target: macOS 26 is their last release.
