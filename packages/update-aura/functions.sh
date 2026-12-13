# SPDX-License-Identifier: MIT
# Adapted from AsahiLinux/asahi-scripts functions.sh (20261023).
# NOTE: These functions are used in the initramfs, so they must be ash/busybox compatible!

info() {
    quiet=0
    if [ -e /lib/dracut-lib.sh ]; then
        if grep -q "rd.debug" /proc/cmdline; then
            quiet=0
        elif grep -q "quiet" /proc/cmdline; then
            quiet=1
        fi
    fi

    [ "$quiet" -eq 0 ] && echo "$@" 1>&2
}

warn() {
    echo "$@" 1>&2
}

# Read a valid UUID from a single /chosen device-tree property file, stopping
# at the first NUL byte and stripping surrounding whitespace only (never
# embedded whitespace).
aurora_read_dt_uuid_file() (
    LC_ALL=C
    prop="$1"
    [ -f "$prop" ] && [ -r "$prop" ] || return 1
    val="$(tr '\n\0' '\r\n' < "$prop" 2>/dev/null | head -n 1)"
    val="${val#"${val%%[![:space:]]*}"}"
    val="${val%"${val##*[![:space:]]}"}"
    case "$val" in
        [0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]-[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]-[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]-[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]-[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F])
            ;;
        *)
            return 1
            ;;
    esac
    printf '%s\n' "$val"
)

# Prefer aurora,efi-system-partition; LEGACY-ASAHI(2027-02-28): aura builds
# before the rename write only asahi,efi-system-partition.
aurora_chosen_esp_uuid() {
    root="${AURORA_INITRD_ROOT:-}"
    chosen="$root/proc/device-tree/chosen"
    aurora_read_dt_uuid_file "$chosen/aurora,efi-system-partition" && return 0
    aurora_read_dt_uuid_file "$chosen/asahi,efi-system-partition" && return 0
    return 1
}

mount_sys_esp() {
    set -e
    root="${AURORA_INITRD_ROOT:-}"
    mountpoint="$1"

    mkdir -p "$mountpoint"
    while grep -q " $mountpoint " "$root/proc/mounts" 2>/dev/null; do
        umount "$mountpoint"
    done

    esp_uuid="$(aurora_chosen_esp_uuid || true)"
    if [ -e "$root/boot/efi/.builder" ] || [ -e "$root/boot/.builder" ] || [ -z "$esp_uuid" ]; then
        if [ -e "$root/boot/efi/aurora" ] || [ -e "$root/boot/efi/m1n1" ]; then
            bootmnt="$root/boot/efi"
        elif [ -e "$root/boot/aurora" ] || [ -e "$root/boot/m1n1" ]; then
            bootmnt="$root/boot"
        else
            warn "ESP not found and cannot determine ESP PARTUUID."
            warn "Make sure that aura sets aurora,efi-system-partition,"
            warn "or that your ESP is mounted at /boot/efi or /boot."
            return 1
        fi
        mount --bind "$bootmnt" "$mountpoint"
        warn "System ESP not identified in device tree, using $bootmnt"
    else
        mount "PARTUUID=$esp_uuid" "$mountpoint"
    fi
    dev="$(grep " $mountpoint " "$root/proc/mounts" 2>/dev/null | cut -d" " -f1)"
    info "Mounted System ESP $dev at $mountpoint"
}

mount_boot_esp() {
    set -e
    root="${AURORA_INITRD_ROOT:-}"
    mountpoint="$1"

    mkdir -p "$mountpoint"
    while grep -q " $mountpoint " "$root/proc/mounts" 2>/dev/null; do
        umount "$mountpoint"
    done

    if [ -e "$root/boot/efi/efi/boot" ]; then
        mount --bind "$root/boot/efi" "$mountpoint"
    elif [ -e "$root/boot/efi/boot" ]; then
        mount --bind "$root/boot" "$mountpoint"
    else
        esp_uuid="$(aurora_chosen_esp_uuid || true)"

        if [ -z "$esp_uuid" ]; then
            echo "Boot ESP not found and cannot determine ESP PARTUUID."
            echo "Make sure your ESP is mounted at /boot/efi or /boot,"
            echo "or that aura sets aurora,efi-system-partition."
            return 1
        fi

        mount "PARTUUID=$esp_uuid" "$mountpoint"
    fi
    info "Mounted Boot ESP at $mountpoint"
}
