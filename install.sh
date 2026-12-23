#!/bin/sh
# Install or update Cockpit Media Manager on Debian or Ubuntu.
#
#   sudo sh install.sh [--user NAME] [--version X.Y.Z] [--from FOLDER] [--no-deps] [--no-services]
#   sudo sh install.sh --uninstall [--user NAME]
#   sh install.sh --status [--user NAME]
#
# --user        Cockpit account that runs the background workers (default: the sudo user)
# --version     release to install (default: the latest stable release)
# --from        install from release files already downloaded into FOLDER
# --no-deps     do not install packages with apt
# --no-services do not install or start the background workers
# --uninstall   stop the workers and remove the links; releases, settings and media stay
# --status      show the installed release and the state of the five background units
#               for --user (default: the sudo user, else you); needs no sudo
#
# The background units, one set per --user:
#   cockpit-media-encode@NAME.service   encode queue worker
#   cockpit-media-audio@NAME.service    audio language jobs worker
#   cockpit-media-tvshows@NAME.timer    hourly TV Shows check
#   cockpit-media-health@NAME.timer     hourly File Health check (when turned on)
#   cockpit-media-alerts@NAME.timer     alerts, every 15 minutes, through Updates' notifications
#
# Each release's files are checked against its SHA256SUMS before anything is installed.
# Settings, credentials, queues and media are never changed by this script.
set -eu

REPO="rzv1dk/cockpit-media-manager"
ARCHIVE="cockpit-media-manager.tar.gz"
UPDATER="cockpit-media-manager-update"
# MM_TEST_ROOT is for the automated tests only: it prefixes every system path and
# skips the root check, apt, downloads and systemctl.
ROOT="${MM_TEST_ROOT:-}"
SBIN="$ROOT/usr/local/sbin"
LIBEXEC="$ROOT/usr/local/libexec"
COCKPIT="$ROOT/usr/local/share/cockpit"
UNITS="$ROOT/etc/systemd/system"
BASE="$ROOT/opt/cockpit-media-manager"
CONFIG="$ROOT/etc/cockpit-media-manager"
HELPER="${MM_TEST_HELPER:-$SBIN/$UPDATER}"

user="${SUDO_USER:-}" version="" from="" deps=1 services=1 uninstall=0 status=0
say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }
# The five background units of one user, in the order they are started.
units_for() {
    printf '%s\n' "cockpit-media-encode@$1.service" "cockpit-media-audio@$1.service" \
        "cockpit-media-tvshows@$1.timer" "cockpit-media-health@$1.timer" "cockpit-media-alerts@$1.timer"
}
# YouTube shortcuts were removed in 2.15.0: stop the timers an older install enabled, for every user, and
# remove their unit files. The .strm files and each user's saved channel list stay.
retire_youtube() {
    set --
    for path in "$UNITS"/*.wants/cockpit-media-youtube@*.timer; do
        [ -L "$path" ] || continue
        name=$(basename "$path")
        instance=${name#*@}; instance=${instance%.timer}
        case "$instance" in ""|*[!a-z0-9_-]*) continue ;; esac
        set -- "$@" "$name"
    done
    if [ $# -gt 0 ]; then
        systemctl_ disable --now "$@" || true
        say "Stopped the YouTube shortcuts timer, which this release no longer has: $*"
    fi
    rm -f "$UNITS/cockpit-media-youtube@.service" "$UNITS/cockpit-media-youtube@.timer"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --user) [ $# -ge 2 ] || die "--user needs a name"; user=$2; shift ;;
        --version) [ $# -ge 2 ] || die "--version needs X.Y.Z"; version=$2; shift ;;
        --from) [ $# -ge 2 ] || die "--from needs a folder"; from=$2; shift ;;
        --no-deps) deps=0 ;;
        --no-services) services=0 ;;
        --uninstall) uninstall=1 ;;
        --status) status=1 ;;
        -h|--help) sed -n '/^set -eu/q;2,$p' "$0"; exit 0 ;;
        *) die "unknown option: $1 (see --help)" ;;
    esac
    shift
done

[ "$status" = 0 ] || [ "$uninstall" = 0 ] || die "choose one of --status and --uninstall"
if [ "$status" = 1 ] && [ -z "$user" ] && [ "$(id -u)" != 0 ]; then
    user=$(id -un)
fi
[ -n "$ROOT" ] || [ "$status" = 1 ] || [ "$(id -u)" = 0 ] || die "run with sudo"
case "$user" in
    ""|root)
        if [ "$status" = 1 ]; then
            die "choose the Cockpit account whose background units to show with --user NAME (not root)"
        fi
        if [ "$services" = 1 ] && [ "$uninstall" = 0 ]; then
            die "choose the Cockpit account that runs the workers with --user NAME (not root)"
        fi
        user="" ;;
    *[!a-z0-9_-]*) die "invalid user name: $user" ;;
esac
if [ -n "$user" ] && [ -z "$ROOT" ]; then
    getent passwd "$user" >/dev/null || die "no such user: $user"
fi
case "$version" in ""|[0-9]*.[0-9]*.[0-9]*) ;; *) die "invalid version: $version" ;; esac

systemctl_() { if [ -n "$ROOT" ]; then printf 'systemctl %s\n' "$*" >> "$ROOT/systemctl.log"; else systemctl "$@"; fi; }

# Point a link at the active release, keeping anything that was already there.
link() {
    target=$1 path=$2
    if [ -L "$path" ] || [ ! -e "$path" ]; then
        ln -sfn "$target" "$path"
    else
        backup="$path.before-media-manager"
        [ -e "$backup" ] && backup="$backup.$(date +%Y%m%d%H%M%S)"
        mv "$path" "$backup"
        ln -s "$target" "$path"
        say "Kept the previous $path as $backup"
    fi
}

if [ "$status" = 1 ]; then
    # Read-only: the installed release, then each unit's enabled and active state (and a timer's last run).
    installed=$("$HELPER" status 2>/dev/null | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("installed") or "")' 2>/dev/null || true)
    if [ -n "$installed" ]; then
        say "Media Manager $installed is installed in $BASE."
    else
        say "Media Manager is not installed in $BASE."
    fi
    say "Background units for $user:"
    problems=0
    for name in $(units_for "$user"); do
        enabled=$(systemctl is-enabled "$name" 2>/dev/null || true)
        active=$(systemctl is-active "$name" 2>/dev/null || true)
        [ -f "$UNITS/${name%%@*}@.${name##*.}" ] || enabled="not installed"
        extra=""
        case "$name" in
            *.timer)
                result=$(systemctl show --property=Result --value "${name%.timer}.service" 2>/dev/null || true)
                [ -z "$result" ] || extra="  last run: $result" ;;
        esac
        [ "$enabled" = enabled ] && [ "$active" = active ] || problems=$((problems + 1))
        printf '  %-40s %-14s %-10s%s\n' "$name" "${enabled:-unknown}" "${active:-unknown}" "$extra"
    done
    if [ "$problems" = 0 ]; then
        say "All five are enabled and active."
        exit 0
    fi
    say "$problems of the five are not enabled and active. Rerun: sudo sh install.sh --user $user --from FOLDER (or without --from)."
    exit 3
fi

if [ "$uninstall" = 1 ]; then
    # This user's units, and those of any other user that an earlier install enabled.
    set --
    seen=" "
    for name in $( [ -z "$user" ] || units_for "$user"; for path in "$UNITS"/*.wants/cockpit-media-*@*; do [ -L "$path" ] && basename "$path"; done; true ); do
        case "$name" in
            cockpit-media-encode@*.service|cockpit-media-audio@*.service|cockpit-media-youtube@*.timer|cockpit-media-tvshows@*.timer|cockpit-media-health@*.timer|cockpit-media-alerts@*.timer) ;;
            *) continue ;;
        esac
        instance=${name#*@}; instance=${instance%.*}
        case "$instance" in ""|*[!a-z0-9_-]*) continue ;; esac
        case "$seen" in *" $name "*) continue ;; esac
        seen="$seen$name "
        set -- "$@" "$name"
    done
    if [ $# -gt 0 ]; then
        systemctl_ disable --now "$@" || true
        say "Stopped and disabled: $*"
    else
        say "No background units were enabled."
    fi
    rm -f "$UNITS/cockpit-media-encode@.service" "$UNITS/cockpit-media-audio@.service" \
          "$UNITS/cockpit-media-youtube@.service" "$UNITS/cockpit-media-youtube@.timer" \
          "$UNITS/cockpit-media-tvshows@.service" "$UNITS/cockpit-media-tvshows@.timer" \
          "$UNITS/cockpit-media-health@.service" "$UNITS/cockpit-media-health@.timer" \
          "$UNITS/cockpit-media-alerts@.service" "$UNITS/cockpit-media-alerts@.timer"
    systemctl_ daemon-reload || true
    for path in "$COCKPIT"/cockpit-media-manager "$COCKPIT"/disk-usage "$COCKPIT"/cockpit-plugins "$LIBEXEC"/* "$SBIN/$UPDATER"; do
        [ -L "$path" ] || [ "$path" = "$SBIN/$UPDATER" ] || continue
        case "$(readlink "$path" 2>/dev/null || true)" in "$BASE"/*) rm -f "$path" ;; esac
    done
    rm -f "$SBIN/$UPDATER"
    say "Removed the Media Manager links and the encode, audio, TV Shows, File Health and alerts units. Releases in $BASE, settings in $CONFIG and"
    say "each user's saved state were kept; delete them yourself if you no longer need them."
    exit 0
fi

if [ "$deps" = 1 ] && [ -z "$ROOT" ]; then
    command -v apt-get >/dev/null || die "apt-get not found; install cockpit, python3, ffmpeg and iso-codes, then rerun with --no-deps"
    say "Installing dependencies with apt…"
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        cockpit python3 ffmpeg iso-codes curl ca-certificates coreutils
fi

work=""
errors=$(mktemp)
cleanup() { rm -f -- "$errors"; [ -z "$work" ] || rm -rf -- "$work"; }
trap cleanup EXIT
# Release files are checked and installed from a folder only root can change (mktemp -d makes it
# private), so nothing can replace them between the checksum check and their use.
work=$(mktemp -d)
if [ -n "$from" ]; then
    for name in "$ARCHIVE" SHA256SUMS "$UPDATER" "$UPDATER.sha256"; do
        [ -f "$from/$name" ] ||
            die "$from must hold $ARCHIVE, SHA256SUMS, $UPDATER and $UPDATER.sha256 from one release"
        cp -- "$from/$name" "$work/$name"
    done
else
    [ -z "$ROOT" ] || die "tests must use --from"
    if [ -z "$version" ]; then
        # The newest release, from where GitHub's /releases/latest page leads. Its API is not asked: without a
        # sign-in it answers only 60 times an hour for a whole network, and then refuses (403).
        latest=$(curl -fsSL --proto '=https' --max-time 30 -o /dev/null -w '%{url_effective}' "https://github.com/$REPO/releases/latest") ||
            die "could not reach GitHub to find the newest Media Manager release"
        version=${latest##*/tag/v}
        printf '%s\n' "$version" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' ||
            die "could not tell the newest Media Manager release from GitHub's answer; try again, or give one with --version"
    fi
    say "Downloading Media Manager $version…"
    for name in "$ARCHIVE" SHA256SUMS "$UPDATER" "$UPDATER.sha256"; do
        curl -fsSL --proto '=https' --max-time 120 -o "$work/$name" \
            "https://github.com/$REPO/releases/download/v$version/$name"
    done
fi
from=$work
(cd "$from" && sha256sum -c --quiet "$UPDATER.sha256") || die "the update helper does not match its checksum"
(cd "$from" && sha256sum -c --quiet SHA256SUMS) || die "the release archive does not match SHA256SUMS"

mkdir -p "$SBIN" "$LIBEXEC" "$COCKPIT" "$UNITS"
install -m 0755 "$from/$UPDATER" "$SBIN/$UPDATER"
[ -n "$ROOT" ] || chown root:root "$SBIN/$UPDATER"
say "Installing the release…"
if ! "$HELPER" install-local "$from" 2>"$errors" >/dev/null; then
    if grep -q "already equal or newer" "$errors"; then
        say "That release, or a newer one, is already installed."
    else
        die "$(cat "$errors")"
    fi
fi
[ -d "$BASE/current/cockpit-media-manager" ] || die "no active release under $BASE/current"

# The pages are at /cockpit-media-manager since 2.10.0; /disk-usage and /cockpit-plugins only send old links there.
link "$BASE/current/cockpit-media-manager" "$COCKPIT/cockpit-media-manager"
link "$BASE/current/disk-usage" "$COCKPIT/disk-usage"
link "$BASE/current/cockpit-plugins" "$COCKPIT/cockpit-plugins"
for helper in "$BASE"/current/libexec/*; do
    link "$BASE/current/libexec/$(basename "$helper")" "$LIBEXEC/$(basename "$helper")"
done
install -d -m 0755 "$CONFIG"

if [ "$services" = 1 ]; then
    unit() {
        cat > "$UNITS/$1" <<UNIT
# Installed by Cockpit Media Manager's install.sh
$2
UNIT
        chmod 0644 "$UNITS/$1"
    }
    unit cockpit-media-encode@.service "[Unit]
Description=Media Manager encode queue for %i
After=local-fs.target

[Service]
User=%i
ExecStart=/usr/bin/python3 $LIBEXEC/cockpit-disk-usage-queue/queue.py worker
Restart=on-failure
RestartSec=30
Nice=10
IOSchedulingClass=idle
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target"
    unit cockpit-media-audio@.service "[Unit]
Description=Media Manager audio language jobs for %i
After=local-fs.target

[Service]
User=%i
ExecStart=/usr/bin/python3 $LIBEXEC/cockpit-disk-usage-queue/audio-languages.py --worker
Restart=on-failure
RestartSec=30
Nice=10
IOSchedulingClass=idle
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target"
    unit cockpit-media-tvshows@.service "[Unit]
Description=Media Manager TV Shows check for %i
After=network-online.target

[Service]
Type=oneshot
User=%i
ExecStart=/usr/bin/python3 $LIBEXEC/cockpit-disk-usage-queue/tvshows.py scheduled
NoNewPrivileges=yes"
    unit cockpit-media-tvshows@.timer "[Unit]
Description=Hourly TV Shows check for %i (it acts only when automatic checks are on and due)

[Timer]
OnCalendar=hourly
RandomizedDelaySec=10min
Persistent=true

[Install]
WantedBy=timers.target"
    unit cockpit-media-health@.service "[Unit]
Description=Media Manager File Health check for %i
After=local-fs.target

[Service]
Type=oneshot
User=%i
ExecStart=/usr/bin/python3 $LIBEXEC/cockpit-disk-usage-queue/health.py scheduled
Nice=19
IOSchedulingClass=idle
NoNewPrivileges=yes"
    unit cockpit-media-health@.timer "[Unit]
Description=Hourly File Health check for %i (it acts only when turned on)

[Timer]
OnCalendar=hourly
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target"
    # As root, because only root may send with Updates' notifications; it looks things up as the user.
    unit cockpit-media-alerts@.service "[Unit]
Description=Media Manager alerts for %i
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I $LIBEXEC/cockpit-disk-usage-queue/alerts.py send %i
Nice=10
PrivateTmp=yes
ProtectSystem=full"
    unit cockpit-media-alerts@.timer "[Unit]
Description=Media Manager alerts for %i, every 15 minutes

[Timer]
OnCalendar=*:7/15
RandomizedDelaySec=60

[Install]
WantedBy=timers.target"
    retire_youtube
    systemctl_ daemon-reload
    # shellcheck disable=SC2046  # five checked unit names, no spaces
    systemctl_ enable --now $(units_for "$user")
    systemctl_ restart "cockpit-media-encode@$user.service" "cockpit-media-audio@$user.service"
    say "Background units for $user are enabled and running:"
    say "  cockpit-media-encode@$user.service (encode queue), cockpit-media-audio@$user.service (audio languages),"
    say "  cockpit-media-tvshows@$user.timer (TV Shows, hourly), cockpit-media-health@$user.timer (File Health, hourly),"
    say "  cockpit-media-alerts@$user.timer (alerts, every 15 minutes)."
    say "Check them any time with: sh install.sh --status --user $user"
else
    say "The background units (encode, audio, TV Shows, File Health and alerts) were not installed or changed (--no-services)."
fi

installed=$("$HELPER" status 2>/dev/null | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("installed") or "")' || true)
say "Media Manager ${installed:-$version} is installed."
say "Next: open Cockpit, turn on administrative access, and go to Media Manager → Settings to add your"
say "libraries and the Emby, qBittorrent and Prowlarr connections. Updates are then offered in Settings → Plugins."
