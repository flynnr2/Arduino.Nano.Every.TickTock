# Shared by host installers which never own a recorder. Keep the application
# installation lock until all recording checks have finished, even on failure.
guard_install_begin() {
    guard_script="$1/recording_guard.py"
    [[ ! -L /opt/pendulum && ! -L /opt/pendulum/install.lock ]] || return 1
    mkdir -p /opt/pendulum
    exec 9>>/opt/pendulum/install.lock
    flock -n 9 || { echo 'Another installation is in progress.' >&2; return 1; }
    guard_directory=$(mktemp -d /run/pendulum-install.XXXXXXXX)
    trap 'guard_install_end "$?"' EXIT
    python3 -B "$guard_script" begin "$guard_directory/before.json"
}

guard_install_end() {
    local result=$1
    trap - EXIT
    if [[ -s "$guard_directory/before.json" ]]; then
        python3 -B "$guard_script" end "$guard_directory/before.json" || result=1
    fi
    rm -f -- "$guard_directory/before.json"
    rmdir "$guard_directory"
    exit "$result"
}
