# lmproxy-openwrt

Build a preconfigured OpenWrt x86_64 image that runs lmproxy as a LAN mixed-port
host. The VM does not act as a router: each NIC takes an IPv4 DHCP address
from the LAN it is attached to, leaves gateway and DNS on the main router,
and exposes HTTP/SOCKS on port `53660`.

This repository is self-contained and does not depend on nix.router.

## Firmware version

Each image is identified by two versions from `lock.json`:

```text
lmproxy-<lmproxy-version>+openwrt-<openwrt-version>
```

Current lock:

```text
lmproxy-7.5.1-r1796494606+openwrt-25.12.6
```

Print it with:

```bash
python3 scripts/build.py --print-version
```

## What the image contains

- Official OpenWrt Image Builder, profile `generic`
- LuCI, installed as `luci-ssl`
- QEMU Guest Agent (`qemu-ga`), so Proxmox can show the guest IPv4 address
  and shut the VM down cleanly
- The locked lmproxy APK from `lock.json`
- First-boot defaults in `files/etc/uci-defaults/99z-lan-proxy`:
  - hostname `lmproxy-openwrt`
  - every physical NIC as a LAN IPv4 DHCP client (`lan`, then `lan2`,
    `lan3`, ...). Extra NICs stay on separate interfaces and are not bridged
    together. The default WAN interface is removed
  - if a LAN interface is later switched to a static address with a gateway
    and no DNS, `/etc/hotplug.d/iface/99-lan-static-dns` uses the gateway as DNS
  - IPv6 disabled on the host, so the VM does not take a global address
  - local DHCP, DHCPv6, and RA disabled
  - firewall default deny; private IPv4 clients may reach TCP 22/80/443/53660
    and UDP 53660
  - LAN access enabled
  - transparent proxy and DNS hijack disabled
  - root password `lmproxy`
- `/etc/sysctl.d/99-lmproxy-ipv4.conf` keeps IPv6 off on external interfaces
- `/etc/lmproxy-openwrt-release` with the firmware, OpenWrt, and lmproxy versions

The vendor APK installs several shared directories as mode `0700`, including
`/usr/lib`. The build resets those directories to `0755` before packing the
disk image, otherwise `ubusd` cannot start.

## Default login

The administrator account is `root`. The preset password is `lmproxy`.
It is used for the serial console, SSH, and LuCI.

This password is stored in the image and written in this document. Change it
after the first login if the VM is reachable by other people:

```sh
passwd
```

After boot, open `http://<vm-ip>/` over IPv4, log in to lmproxy, then start the
proxy. Clients on each attached private IPv4 LAN can use the mixed port at the
VM address on that same LAN. Public IPv4 sources and IPv6 clients are dropped
by the guest firewall.

To keep a fixed LAN address, edit the matching LAN interface in LuCI (`lan`,
or `lan2` / `lan3` for extra NICs): set the protocol to static, fill in the
IPv4 address, netmask, and gateway, then save and apply. DNS is on the
Advanced Settings tab as `Use custom DNS servers`. If that field is left
empty, the image uses the gateway as DNS. A static address without DNS can
reach the LAN and public IPs, but name lookups fail and lmproxy cannot log in.

## Build

Host tools: `make`, `gcc`, `gawk`, `getopt`, `unzip`, `rsync`, `wget`, `file`,
`tar`, `zstd`, `python3`, `qemu-img`. On Debian and Ubuntu, `getopt` comes
from the essential `util-linux` package. OpenWrt Image Builder itself
requires `python3`. `qemu-img` converts the boot disks to `.qcow2` for
Proxmox.

```bash
python3 scripts/build.py
```

Reuse a local vendor archive:

```bash
python3 scripts/build.py --zip /path/to/lmapp-openwrt-speed.zip
```

Fetch and verify only the APK:

```bash
python3 scripts/fetch_apk.py
```

Inspect a vendor zip or APK URL and refresh `lock.json`:

```bash
python3 scripts/prepare_lock.py --url "$VENDOR_URL" --write
```

Artifacts are written to `dist/<firmware-version>/`, including `SHA256SUMS`.
Image names keep the OpenWrt and proxy versions, for example:

```text
lmproxy-7.5.1-r1796494606+openwrt-25.12.6-x86-64-generic-ext4-combined.qcow2
```

## Image files

This repository exports the two Proxmox boot disks as `.qcow2`. Image
Builder still produces squashfs, rootfs, and gzip files internally.

- SeaBIOS: `...-generic-ext4-combined.qcow2`
- OVMF: `...-generic-ext4-combined-efi.qcow2`

Names without `-efi` are for BIOS. Proxmox Import accepts `.qcow2` directly.

## GitHub Actions

`.github/workflows/build.yml` builds the image on pushes to `master` or
`main`, manual dispatch, and `lmproxy-*` tags. A tag must match
`<firmware-version>`. Tagged builds are published as a GitHub Release.

`.github/workflows/update-image.yml` is a manual workflow. Pass a vendor zip
or APK download URL. The job extracts the OpenWrt 25.x x86_64 APK, reads its
package name and version, and looks up the GitHub Release
`<firmware-version>`. If that release already stores the same APK, the job
stops. If the release is missing, the job updates `lock.json`, builds the
image, commits the new lock to the branch that started the workflow, and
publishes the `.qcow2` files, `SHA256SUMS`, and `lock.json` on that release.

## Deploy on Proxmox

Upload the combined ext4 `.qcow2` disk to Proxmox. Use
`generic-ext4-combined.qcow2` for SeaBIOS, or
`generic-ext4-combined-efi.qcow2` for OVMF. Attach the imported file as the
VM boot disk.

On Proxmox 8.4 or later, enable the storage `Import` content type, upload
the `.qcow2`, then import it while creating the VM.

Example for SeaBIOS:

```bash
qm create 200 --name lmproxy-openwrt --memory 2048 --cores 2 --cpu host \
  --net0 virtio,bridge=vmbr0 --ostype l26 --scsihw virtio-scsi-single \
  --agent enabled=1 --boot order=scsi0 --onboot 1
qm importdisk 200 /root/lmproxy-....qcow2 local-lvm
qm set 200 --scsi0 local-lvm:vm-200-disk-0
qm start 200
```

Attach each VirtIO NIC to the LAN bridge that NIC should serve. Each NIC
becomes a separate LAN DHCP client, so different NICs can sit on different
segments. Keep the VM without a swap disk.
lmproxy refuses to run when swap is present. Enable **QEMU Guest Agent** on
the VM; Proxmox attaches the virtio serial port when the VM starts. If that
option is turned on while the VM is already running, shut the VM down and
start it again.

After the agent is running, the VM summary page shows the guest IPv4
addresses. The same addresses are also in the DHCP leases of the networks
attached to the VM NICs. Open LuCI at `http://<vm-ip>/` using the address on
the client LAN. Log in as `root` with password `lmproxy`. Point clients at
`http://<vm-ip>:53660` or `socks5://<vm-ip>:53660`, again using the VM address
on that client LAN. Use IPv4. The VM does not listen for management or proxy
traffic on IPv6.

## Updating the lock

`lock.json` pins the OpenWrt Image Builder checksum and the lmproxy APK name,
package, version, and SHA-256. After the OpenWrt or vendor package changes,
update those fields before rebuilding. The firmware version changes whenever
either version changes.

To rebuild from a new vendor download URL, run the `update-image` workflow
and paste the URL. The workflow skips firmware that is already published.
