#!/bin/sh
# Install or update Cockpit Media Manager on Debian or Ubuntu.
#
#   sudo sh install.sh [--user NAME] [--version X.Y.Z] [--from FOLDER] [--no-deps] [--no-services]
#   sudo sh install.sh --uninstall [--user NAME]
#
# --user        Cockpit account that runs the background workers (default: the sudo user)
# --version     release to install (default: the latest stable release)
# --from        install from release files already downloaded into FOLDER
# --no-deps     do not install packages with apt
# --no-services do not install or start the background workers
# --uninstall   stop the workers and remove the links; releases, settings and media stay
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

user="${SUDO_USER:-}" version="" from="" deps=1 services=1 uninstall=0
say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --user) [ $# -ge 2 ] || die "--user needs a name"; user=$2; shift ;;
        --version) [ $# -ge 2 ] || die "--version needs X.Y.Z"; version=$2; shift ;;
        --from) [ $# -ge 2 ] || die "--from needs a folder"; from=$2; shift ;;
        --no-deps) deps=0 ;;
        --no-services) services=0 ;;
        --uninstall) uninstall=1 ;;
        -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
        *) die "unknown option: $1 (see --help)" ;;
    esac
    shift
done

[ -n "$ROOT" ] || [ "$(id -u)" = 0 ] || die "run with sudo"
case "$user" in
    ""|root)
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

if [ "$uninstall" = 1 ]; then
    if [ -n "$user" ]; then
        systemctl_ disable --now "cockpit-media-encode@$user.service" "cockpit-media-audio@$user.service" \
            "cockpit-media-youtube@$user.timer" "cockpit-media-tvshows@$user.timer" || true
    fi
    rm -f "$UNITS/cockpit-media-encode@.service" "$UNITS/cockpit-media-audio@.service" \
          "$UNITS/cockpit-media-youtube@.service" "$UNITS/cockpit-media-youtube@.timer" \
          "$UNITS/cockpit-media-tvshows@.service" "$UNITS/cockpit-media-tvshows@.timer"
    systemctl_ daemon-reload || true
    for path in "$COCKPIT"/cockpit-media-manager "$COCKPIT"/disk-usage "$COCKPIT"/cockpit-plugins "$LIBEXEC"/* "$SBIN/$UPDATER"; do
        [ -L "$path" ] || [ "$path" = "$SBIN/$UPDATER" ] || continue
        case "$(readlink "$path" 2>/dev/null || true)" in "$BASE"/*) rm -f "$path" ;; esac
    done
    rm -f "$SBIN/$UPDATER"
    say "Removed the Media Manager links and workers. Releases in $BASE, settings in $CONFIG and"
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
if [ -z "$from" ]; then
    [ -z "$ROOT" ] || die "tests must use --from"
    work=$(mktemp -d)
    if [ -z "$version" ]; then
        version=$(curl -fsSL --proto '=https' --max-time 30 "https://api.github.com/repos/$REPO/releases/latest" |
            python3 -I -c 'import json,re,sys; t=json.load(sys.stdin)["tag_name"]; sys.exit("unexpected release tag") if not re.fullmatch(r"v\d+\.\d+\.\d+", t) else print(t[1:])')
    fi
    say "Downloading Media Manager $version…"
    for name in "$ARCHIVE" SHA256SUMS "$UPDATER" "$UPDATER.sha256"; do
        curl -fsSL --proto '=https' --max-time 120 -o "$work/$name" \
            "https://github.com/$REPO/releases/download/v$version/$name"
    done
    from=$work
fi
[ -f "$from/$ARCHIVE" ] && [ -f "$from/SHA256SUMS" ] && [ -f "$from/$UPDATER" ] && [ -f "$from/$UPDATER.sha256" ] ||
    die "$from must hold $ARCHIVE, SHA256SUMS, $UPDATER and $UPDATER.sha256 from one release"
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
    unit cockpit-media-youtube@.service "[Unit]
Description=Media Manager YouTube shortcuts for %i

[Service]
Type=oneshot
User=%i
ExecStart=/usr/bin/python3 $LIBEXEC/cockpit-youtube/youtube.py scheduled
NoNewPrivileges=yes"
    unit cockpit-media-youtube@.timer "[Unit]
Description=Daily check for Media Manager YouTube shortcuts for %i

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target"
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
    systemctl_ daemon-reload
    systemctl_ enable --now "cockpit-media-encode@$user.service" "cockpit-media-audio@$user.service" \
        "cockpit-media-youtube@$user.timer" "cockpit-media-tvshows@$user.timer"
    systemctl_ restart "cockpit-media-encode@$user.service" "cockpit-media-audio@$user.service"
fi

installed=$("$HELPER" status 2>/dev/null | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("installed") or "")' || true)
say "Media Manager ${installed:-$version} is installed."
say "Next: open Cockpit, turn on administrative access, and go to Media Manager → Settings to add your"
say "libraries and the Emby, qBittorrent and Prowlarr connections. Updates are then offered in Settings → Plugins."
