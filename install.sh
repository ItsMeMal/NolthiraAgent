#!/usr/bin/env bash
# ==============================================================================
#  ⚡ Nolthira Agent Orchestrator - Universal Linux, macOS & Termux Installer
#  Usage: curl -fsSL https://raw.githubusercontent.com/ItsMeMal/NolthiraAgent/main/install.sh | bash
# ==============================================================================

set -e

# Terminal color codes
CYAN='\033[0;36m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
GRAY='\033[0;90m'
WHITE='\033[1;37m'
NC='\033[0m' # No Color

# Animated output only on a real colour terminal; plain text otherwise (pipes, CI, TERM=dumb).
FANCY=0
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != "dumb" ]; then FANCY=1; fi
TOTAL_STAGES=7
STAGE_NO=0
SPIN_FRAMES=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏)
INSTALL_LOG="$(mktemp 2>/dev/null || echo /tmp/nolthira-install.log)"

stage() {
    STAGE_NO=$((STAGE_NO + 1))
    printf "${GRAY}  [%d/%d]${NC} ${WHITE}%s${NC}\n" "$STAGE_NO" "$TOTAL_STAGES" "$1"
}

# spin "message" cmd args... : run a command with a spinner; output goes to the log, shown only on failure.
spin() {
    local msg="$1"; shift
    if [ "$FANCY" -ne 1 ]; then
        printf "${CYAN}  [..] %s\n${NC}" "$msg"
        "$@" >>"$INSTALL_LOG" 2>&1 || { local rc=$?; tail -n 15 "$INSTALL_LOG" >&2; return $rc; }
        return 0
    fi
    "$@" >>"$INSTALL_LOG" 2>&1 &
    local pid=$! i=0 rc=0
    while kill -0 "$pid" 2>/dev/null; do
        printf "\r${CYAN}  %s${NC}  %s\033[K" "${SPIN_FRAMES[$((i % 10))]}" "$msg"
        i=$((i + 1)); sleep 0.1
    done
    wait "$pid" || rc=$?
    if [ "$rc" -eq 0 ]; then
        printf "\r${GREEN}  ✔${NC}  %s\033[K\n" "$msg"
    else
        printf "\r${RED}  ✘${NC}  %s\033[K\n" "$msg"
        tail -n 15 "$INSTALL_LOG" >&2
    fi
    return $rc
}

show_logo() {
    local rows=(
"███╗   ██╗  ██████╗  ██╗      ████████╗ ██╗  ██╗ ██████╗ ██████╗   █████╗ "
"████╗  ██║ ██╔═══██╗ ██║      ╚══██╔══╝ ██║  ██║ ╚═██╔═╝ ██╔══██╗ ██╔══██╗"
"██╔██╗ ██║ ██║   ██║ ██║         ██║    ███████║   ██║   ██████╔╝ ███████║"
"██║╚██╗██║ ██║   ██║ ██║         ██║    ██╔══██║   ██║   ██╔══██╗ ██╔══██║"
"██║ ╚████║ ╚██████╔╝ ███████╗    ██║    ██║  ██║ ██████╗ ██║  ██║ ██║  ██║"
"╚═╝  ╚═══╝  ╚═════╝  ╚══════╝    ╚═╝    ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═╝ ╚═╝  ╚═╝")
    local colors=("0;255;215" "0;215;175" "56;189;248" "96;165;250" "129;140;248" "167;139;250")
    local r
    echo ""
    for r in 0 1 2 3 4 5; do
        printf "\033[1;38;2;%sm  %s\033[0m\n" "${colors[$r]}" "${rows[$r]}"
        [ "$FANCY" -eq 1 ] && sleep 0.05
    done
    echo ""
}

show_logo
printf "${GREEN}  ⚡ Nolthira Agent Orchestrator Installer\n${NC}"
# Detect OS. Android/Termux reports Linux, so check its environment markers first.
IS_TERMUX=0
if [ -n "${TERMUX_VERSION:-}" ] || [[ "${PREFIX:-}" == *"/com.termux/"* ]]; then
    IS_TERMUX=1
    PLATFORM="Termux"
else
    OS_NAME="$(uname -s)"
    case "${OS_NAME}" in
        Linux*)  PLATFORM="Linux" ;;
        Darwin*) PLATFORM="macOS" ;;
        *)       PLATFORM="Unknown" ;;
    esac
fi

# Rust/PyO3 builds on Android require the device's Android API level.
if [ "$IS_TERMUX" -eq 1 ]; then
    if [ -z "${ANDROID_API_LEVEL:-}" ] && command -v getprop >/dev/null 2>&1; then
        ANDROID_API_LEVEL="$(getprop ro.build.version.sdk 2>/dev/null || true)"
    fi
    if ! [[ "${ANDROID_API_LEVEL:-}" =~ ^[0-9]+$ ]]; then
        printf "${RED}  [X] Could not detect Android API level required by native Python dependencies.\\n${NC}"
        printf "${YELLOW}      Check that Android's getprop command is available, or set ANDROID_API_LEVEL manually.\\n${NC}"
        exit 1
    fi
    export ANDROID_API_LEVEL
    printf "${GREEN}  [OK] Android API level: ${ANDROID_API_LEVEL}\\n${NC}"
fi

# Bootstrap Termux packages before checking Python or Git.
if [ "$IS_TERMUX" -eq 1 ]; then
    if ! command -v pkg >/dev/null 2>&1; then
        printf "${RED}  [X] Termux package manager 'pkg' was not found. Run this inside the Termux app.\n${NC}"
        exit 1
    fi
    NEED_TERMUX_PACKAGES=0
    for cmd in python python3 git curl; do
        if ! command -v "$cmd" >/dev/null 2>&1; then
            NEED_TERMUX_PACKAGES=1
        fi
    done
    if [ "$NEED_TERMUX_PACKAGES" -eq 1 ]; then
        printf "${CYAN}  [..] Installing Termux runtime packages (Python, Git, curl)...\n${NC}"
        pkg install -y python git curl
    fi
    # Use Termux's prebuilt lxml binding instead of compiling it on-device.
    # Provide the native cryptography backend required by PyJWT RS256 without a pip source build.
    pkg install -y python-lxml python-cryptography
fi

# Rust/PyO3 builds on Android require the device's Android API level.
if [ "$IS_TERMUX" -eq 1 ]; then
    if [ -z "${ANDROID_API_LEVEL:-}" ] && command -v getprop >/dev/null 2>&1; then
        ANDROID_API_LEVEL="$(getprop ro.build.version.sdk 2>/dev/null || true)"
    fi
    if ! [[ "${ANDROID_API_LEVEL:-}" =~ ^[0-9]+$ ]]; then
        printf "${RED}  [X] Could not detect Android API level required by native Python dependencies.\\n${NC}"
        printf "${YELLOW}      Check that Android's getprop command is available, or set ANDROID_API_LEVEL manually.\\n${NC}"
        exit 1
    fi
    export ANDROID_API_LEVEL
    printf "${GREEN}  [OK] Android API level: ${ANDROID_API_LEVEL}\\n${NC}"
fi

# Optional shared installation. This remains opt-in; the default stays per-user.
SHARED_HOME_ARG=""
SHARED_GROUP="nolthira"
SHARED_USERS=()
SHARED_ACCOUNTS=()
MERGE_FROM=()
SHARED_INSTALL=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --shared-home)
            [[ $# -ge 2 && -n "$2" ]] || { echo "Missing path for --shared-home" >&2; exit 2; }
            SHARED_HOME_ARG="$2"; shift 2 ;;
        --shared-group)
            [[ $# -ge 2 && -n "$2" ]] || { echo "Missing name for --shared-group" >&2; exit 2; }
            SHARED_GROUP="$2"; shift 2 ;;
        --shared-users)
            [[ $# -ge 2 && -n "$2" ]] || { echo "Missing user list for --shared-users" >&2; exit 2; }
            IFS=',' read -r -a parsed_users <<< "$2"
            for account in "${parsed_users[@]}"; do
                [[ -n "$account" ]] && SHARED_USERS+=("$account")
            done
            shift 2 ;;
        --merge-from)
            [[ $# -ge 2 && -n "$2" ]] || { echo "Missing path for --merge-from" >&2; exit 2; }
            MERGE_FROM+=("$2"); shift 2 ;;
        -h|--help)
            cat <<'HELP'
Usage: install.sh [--shared-home PATH] [--shared-group GROUP]
                  [--shared-users USER[,USER...]] [--merge-from PATH ...]

Default installation remains per-user at ~/.nolthira.
Shared mode is opt-in and requires root on Linux. All named users share the
same engine, virtual environment, provider credentials, OAuth state, memory,
skills, sessions, and other persistent data. Source directories passed with
--merge-from are preserved; existing destination configuration wins conflicts.
HELP
            exit 0 ;;
        *)
            echo "Unknown installer option: $1" >&2
            exit 2 ;;
    esac
done

if [[ ${#MERGE_FROM[@]} -gt 0 || ${#SHARED_USERS[@]} -gt 0 ]] && [[ -z "$SHARED_HOME_ARG" ]]; then
    echo "--merge-from and --shared-users require --shared-home." >&2
    exit 2
fi
if [[ -n "$SHARED_HOME_ARG" && ! "$SHARED_GROUP" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
    echo "Invalid shared group name: $SHARED_GROUP" >&2
    exit 2
fi

if [[ -n "$SHARED_HOME_ARG" ]]; then
    if [[ "$PLATFORM" != "Linux" || "$IS_TERMUX" -eq 1 ]]; then
        echo "Shared installation is currently supported on standard Linux hosts only." >&2
        exit 1
    fi
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "Run shared installation as root so group permissions can be configured safely." >&2
        exit 1
    fi
    case "$SHARED_HOME_ARG" in
        /*) ;;
        *) echo "--shared-home must be an absolute path." >&2; exit 2 ;;
    esac
    if ! command -v getent >/dev/null 2>&1 || ! command -v groupadd >/dev/null 2>&1 || ! command -v usermod >/dev/null 2>&1 || ! command -v runuser >/dev/null 2>&1; then
        echo "Shared installation requires getent, groupadd, usermod, and runuser." >&2
        exit 1
    fi
    if ! getent group "$SHARED_GROUP" >/dev/null 2>&1; then
        groupadd --system "$SHARED_GROUP"
    fi
    if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
        SHARED_USERS+=("$SUDO_USER")
    fi

    for account in "${SHARED_USERS[@]}"; do
        if [[ ! "$account" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
            echo "Invalid shared account name: $account" >&2
            exit 1
        fi
    done

    declare -A account_seen=()
    for account in "${SHARED_USERS[@]}" "$(id -un)"; do
        [[ -n "$account" && -z "${account_seen["$account"]:-}" ]] || continue
        account_seen["$account"]=1
        SHARED_ACCOUNTS+=("$account")
    done

    # A shared home cannot live inside, or above, any selected user's own
    # ~/.nolthira path. Exact matches are valid canonical homes.
    shared_home_real="$(readlink -m "$SHARED_HOME_ARG")"
    for account in "${SHARED_ACCOUNTS[@]}"; do
        account_home="$(getent passwd "$account" | cut -d: -f6)"
        [[ -n "$account_home" ]] || continue
        for home_name in .nolthira .nexus; do
            user_home_real="$(readlink -m "$account_home/$home_name")"
            if [[ "$shared_home_real" != "$user_home_real" ]] && \
               { [[ "$shared_home_real" == "$user_home_real/"* ]] || [[ "$user_home_real" == "$shared_home_real/"* ]]; }; then
                echo "Shared home must not be nested inside or above $account's ~/$home_name." >&2
                exit 1
            fi
        done
    done

    declare -A seen_users=()
    for account in "${SHARED_USERS[@]}"; do
        [[ -n "$account" && -z "${seen_users["$account"]:-}" ]] || continue
        seen_users["$account"]=1
        if [[ ! "$account" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
            echo "Invalid shared account name: $account" >&2
            exit 1
        fi
        if ! id "$account" >/dev/null 2>&1; then
            echo "Shared user does not exist: $account" >&2
            exit 1
        fi
        account_uid="$(id -u "$account")"
        if [[ "$account_uid" -ne 0 ]]; then
            usermod -aG "$SHARED_GROUP" "$account"
        fi
    done
    NOLTHIRA_HOME="$SHARED_HOME_ARG"
    SHARED_INSTALL=1
    umask 0007
else
    NOLTHIRA_HOME="${HOME}/.nolthira"
fi

printf "${GRAY}  Target OS: ${PLATFORM} · Home: ${NOLTHIRA_HOME}\n"
printf "  ────────────────────────────────────────────────────────────\n${NC}"
echo ""

# Install missing system packages with whatever package manager this machine has.
SUDO=""
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then SUDO="sudo"; fi

system_install() {  # system_install apt-pkgs... (names are mapped per package manager below)
    local what="$1"; shift
    if [ "$IS_TERMUX" -eq 1 ]; then
        spin "Installing ${what} (pkg)" pkg install -y "$@"
    elif [ "$PLATFORM" = "macOS" ]; then
        command -v brew >/dev/null 2>&1 || return 1
        spin "Installing ${what} (brew)" brew install "$@"
    elif command -v apt-get >/dev/null 2>&1; then
        [ -z "$SUDO" ] || $SUDO -v || return 1   # ask for the password up front, not inside the spinner
        $SUDO apt-get update -qq >>"$INSTALL_LOG" 2>&1 || true
        spin "Installing ${what} (apt)" $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
    elif command -v dnf >/dev/null 2>&1; then
        spin "Installing ${what} (dnf)" $SUDO dnf install -y "$@"
    elif command -v yum >/dev/null 2>&1; then
        spin "Installing ${what} (yum)" $SUDO yum install -y "$@"
    elif command -v pacman >/dev/null 2>&1; then
        spin "Installing ${what} (pacman)" $SUDO pacman -S --noconfirm --needed "$@"
    elif command -v zypper >/dev/null 2>&1; then
        spin "Installing ${what} (zypper)" $SUDO zypper --non-interactive install "$@"
    elif command -v apk >/dev/null 2>&1; then
        spin "Installing ${what} (apk)" $SUDO apk add "$@"
    else
        return 1
    fi
}

# Package names differ per distro; pick the right set for each tool.
pkgs_for() {  # pkgs_for python|git|curl|node
    if [ "$IS_TERMUX" -eq 1 ]; then
        case "$1" in python) echo "python";; git) echo "git";; curl) echo "curl";; node) echo "nodejs";; esac
    elif [ "$PLATFORM" = "macOS" ]; then
        case "$1" in python) echo "python";; git) echo "git";; curl) echo "curl";; node) echo "node";; esac
    elif command -v apt-get >/dev/null 2>&1; then
        case "$1" in python) echo "python3 python3-venv python3-pip";; git) echo "git";; curl) echo "curl";; node) echo "nodejs npm";; esac
    elif command -v pacman >/dev/null 2>&1; then
        case "$1" in python) echo "python python-pip";; git) echo "git";; curl) echo "curl";; node) echo "nodejs npm";; esac
    elif command -v apk >/dev/null 2>&1; then
        case "$1" in python) echo "python3 py3-pip";; git) echo "git";; curl) echo "curl";; node) echo "nodejs npm";; esac
    else
        case "$1" in python) echo "python3 python3-pip";; git) echo "git";; curl) echo "curl";; node) echo "nodejs npm";; esac
    fi
}

python_ok() {
    local cmd
    for cmd in python3 python python3.13 python3.12 python3.11 python3.10; do
        command -v "$cmd" >/dev/null 2>&1 || continue
        "$cmd" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null && return 0
    done
    return 1
}

ensure_tool() {  # ensure_tool label check-cmd key required(1/0)
    local label="$1" check="$2" key="$3" required="$4"
    if [ "$key" = "python" ]; then python_ok && return 0; else command -v "$check" >/dev/null 2>&1 && return 0; fi
    # shellcheck disable=SC2046
    if system_install "$label" $(pkgs_for "$key") && { [ "$key" = "python" ] && python_ok || command -v "$check" >/dev/null 2>&1; }; then
        return 0
    fi
    if [ "$required" -eq 1 ]; then
        printf "${RED}  [X] ${label} is required and could not be installed automatically.\n${NC}"
        return 1
    fi
    printf "${YELLOW}  [!] ${label} could not be installed automatically; features that need it will be unavailable.\n${NC}"
    return 0
}

stage "Python 3.10+"
ensure_tool "Python 3.10+" python3 python 1 || true
command -v curl >/dev/null 2>&1 || ensure_tool "curl" curl curl 0

# 1. Locate suitable Python 3.10+
PYTHON_BIN=""
for cmd in python3 python python3.13 python3.12 python3.11 python3.10; do
    if command -v "$cmd" >/dev/null 2>&1; then
        PY_VER="$($cmd -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
        if [ -n "$PY_VER" ]; then
            MAJOR=$(echo "$PY_VER" | cut -d. -f1)
            MINOR=$(echo "$PY_VER" | cut -d. -f2)
            if [ "$MAJOR" -ge 3 ] && [ "$MINOR" -ge 10 ]; then
                PYTHON_BIN="$cmd"
                break
            fi
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    printf "${RED}  [X] Python 3.10+ is required but not found.\n${NC}"
    printf "${YELLOW}      Please install Python 3.10+ using your package manager:\n"
    if [ "$IS_TERMUX" -eq 1 ]; then
        printf "        pkg install -y python git curl\n"
    elif [ "$PLATFORM" = "macOS" ]; then
        printf "        brew install python\n"
    else
        printf "        sudo apt update && sudo apt install -y python3 python3-venv python3-pip git curl\n"
    fi
    printf "${NC}\n"
    exit 1
fi

printf "${GREEN}  [OK] Found Python ($PYTHON_BIN)\n${NC}"

# 2. Verify Git (installed automatically when missing)
stage "Git"
ensure_tool "Git" git git 1 || true
if ! command -v git >/dev/null 2>&1; then
    printf "${RED}  [X] Git is required but not found. Please install git.\n${NC}"
    exit 1
fi
printf "${GREEN}  [OK] Found Git\n${NC}"

# 2b. Node.js provides npx for MCP servers (e.g. Playwright). Optional.
stage "Node.js (npx)"
ensure_tool "Node.js" npx node 0
if command -v npx >/dev/null 2>&1; then
    printf "${GREEN}  [OK] Found Node.js ($(node --version 2>/dev/null || echo unknown))\n${NC}"
fi

# 3. Migrate legacy ~/.nexus into canonical ~/.nolthira.
LEGACY_HOME="${HOME}/.nexus"

merge_missing_home_entries() {
    local source_dir="$1"
    local destination_dir="$2"
    local entry name target
    mkdir -p "$destination_dir"
    shopt -s dotglob nullglob
    for entry in "$source_dir"/*; do
        [[ -e "$entry" || -L "$entry" ]] || continue
        name="${entry##*/}"
        target="$destination_dir/$name"
        if [[ -e "$target" || -L "$target" ]]; then
            if [[ -d "$entry" && ! -L "$entry" && -d "$target" && ! -L "$target" ]]; then
                case "$name" in engine|venv|.git) continue ;; esac
                merge_missing_home_entries "$entry" "$target"
            fi
            continue
        fi
        mv -- "$entry" "$target"
    done
    rmdir "$source_dir" 2>/dev/null || true
}

if [[ "$SHARED_INSTALL" -eq 0 && -d "$LEGACY_HOME" && ! -L "$LEGACY_HOME" ]]; then
    if [[ ! -e "$NOLTHIRA_HOME" && ! -L "$NOLTHIRA_HOME" ]]; then
        mv -- "$LEGACY_HOME" "$NOLTHIRA_HOME"
    else
        printf "${CYAN}  [..] Merging legacy .nexus data into .nolthira without overwriting existing files...\n${NC}"
        merge_missing_home_entries "$LEGACY_HOME" "$NOLTHIRA_HOME"
        if [[ -d "$LEGACY_HOME" ]]; then
            printf "${YELLOW}  [!] Conflicting legacy data remains in ${LEGACY_HOME}; it was kept as a backup.\n${NC}"
        fi
    fi
fi

ENGINE_DIR="${NOLTHIRA_HOME}/engine"
BIN_DIR="${NOLTHIRA_HOME}/bin"
VENV_DIR="${NOLTHIRA_HOME}/venv"
printf "${CYAN}  [..] Initializing Nolthira Home at ${NOLTHIRA_HOME}...\n${NC}"

# Root may be updating an engine originally installed by an ordinary user.
# Trust only this exact selected engine directory before Git inspects it.
if [[ "$SHARED_INSTALL" -eq 1 ]]; then
    git config --global --get-all safe.directory 2>/dev/null | grep -Fxq "$ENGINE_DIR" || \
        git config --global --add safe.directory "$ENGINE_DIR"
fi
mkdir -p "${NOLTHIRA_HOME}"
mkdir -p "${BIN_DIR}"

# 4. Clone or update repository
stage "Engine Nolthira"
if [ -d "${ENGINE_DIR}/.git" ]; then
    printf "${CYAN}  [..] Updating existing Nolthira engine...\n${NC}"
    cd "${ENGINE_DIR}"
    git remote set-url origin https://github.com/ItsMeMal/NolthiraAgent.git || git remote add origin https://github.com/ItsMeMal/NolthiraAgent.git
    git sparse-checkout set --no-cone /nolthira/ /.skills/ /plugins/ /SOUL.md /pyproject.toml /.env.example /README.md /requirements.txt /requirements-termux.txt
    git fetch origin main --quiet
    git pull --ff-only origin main --quiet
else
    printf "${CYAN}  [..] Downloading Nolthira Agent Engine from GitHub...\n${NC}"
    rm -rf "${ENGINE_DIR}"
    git clone https://github.com/ItsMeMal/NolthiraAgent.git "${ENGINE_DIR}" --quiet
    cd "${ENGINE_DIR}"
    git sparse-checkout set --no-cone /nolthira/ /.skills/ /plugins/ /SOUL.md /pyproject.toml /.env.example /README.md /requirements.txt /requirements-termux.txt
fi

# Prune non-engine artifacts (website, tests, installers) from runtime engine directory
rm -rf "${ENGINE_DIR}/website" "${ENGINE_DIR}/tests" "${ENGINE_DIR}/install.ps1" "${ENGINE_DIR}/install.sh" "${ENGINE_DIR}/wrangler.toml"
printf "${GREEN}  [OK] Nolthira Engine ready at ${ENGINE_DIR}\n${NC}"

# 5. Create or verify virtual environment with auto-recovery
stage "Virtual environment"
VENV_PYTHON="${VENV_DIR}/bin/python"
USE_VENV=0

# Check if venv already exists and is healthy. Termux needs system-site-packages
# so its prebuilt native Python packages (for example python-lxml) are visible.
IS_HEALTHY_VENV=0
if [ -f "${VENV_PYTHON}" ] && "${VENV_PYTHON}" -m pip --version >/dev/null 2>&1; then
    IS_HEALTHY_VENV=1
fi
if [ "$IS_TERMUX" -eq 1 ] && [ -f "${VENV_DIR}/pyvenv.cfg" ] && ! grep -qi '^include-system-site-packages = true' "${VENV_DIR}/pyvenv.cfg"; then
    IS_HEALTHY_VENV=0
fi

if [ "$IS_HEALTHY_VENV" -eq 0 ]; then
    printf "${CYAN}  [..] Creating isolated virtual environment...\\n${NC}"
    rm -rf "${VENV_DIR}"

    # Termux shares prebuilt native Python packages from its app prefix.
    if [ "$IS_TERMUX" -eq 1 ]; then
        "$PYTHON_BIN" -m venv --system-site-packages "${VENV_DIR}"
    elif ! "$PYTHON_BIN" -m venv "${VENV_DIR}" 2>/dev/null; then
        # Debian/Ubuntu often requires python3-venv; fallback to --without-pip + bootstrap
        "$PYTHON_BIN" -m venv --without-pip "${VENV_DIR}" 2>/dev/null || true
    fi

    # If python exists in venv, check/bootstrap pip
    if [ -f "${VENV_PYTHON}" ]; then
        if ! "${VENV_PYTHON}" -m pip --version >/dev/null 2>&1; then
            printf "${CYAN}  [..] Bootstrapping pip into virtual environment...\n${NC}"
            "${VENV_PYTHON}" -m ensurepip --default-pip 2>/dev/null || \
            curl -fsSL https://bootstrap.pypa.io/get-pip.py 2>/dev/null | "${VENV_PYTHON}" --quiet 2>/dev/null || true
        fi
    fi
fi

# Termux keeps Python packages inside the app prefix; repair the venv with pkg's pip if needed.
if [ "$IS_TERMUX" -eq 1 ] && { [ ! -f "${VENV_PYTHON}" ] || ! "${VENV_PYTHON}" -m pip --version >/dev/null 2>&1; }; then
    printf "${CYAN}  [..] Installing Termux pip support and rebuilding the virtual environment...\n${NC}"
    pkg install -y python-pip python-ensurepip-wheels
    rm -rf "${VENV_DIR}"
    "$PYTHON_BIN" -m venv "${VENV_DIR}"
fi

# Determine final execution runtime (venv vs user-level fallback)
if [ -f "${VENV_PYTHON}" ] && "${VENV_PYTHON}" -m pip --version >/dev/null 2>&1; then
    USE_VENV=1
    RUN_PYTHON="${VENV_PYTHON}"
    printf "${GREEN}  [OK] Virtual environment active at ${VENV_DIR}\n${NC}"
else
    USE_VENV=0
    RUN_PYTHON="$PYTHON_BIN"
    printf "${YELLOW}  [!] Virtual environment pip unavailable. Using user-level Python packages.\n${NC}"
fi

# 6. Install core dependencies; desktop GUI packages are deliberately optional on mobile.
if [ "$IS_TERMUX" -eq 1 ] && [ "$USE_VENV" -ne 1 ]; then
    printf "${RED}  [X] Termux requires an isolated virtual environment; refusing to install into the app's system Python.\n${NC}"
    printf "${YELLOW}      Run: pkg install -y python python-pip python-ensurepip-wheels\n${NC}"
    exit 1
fi

stage "Dependensi"
printf "${CYAN}  [..] Installing Nolthira core dependencies...\n${NC}"
if [ "$IS_TERMUX" -eq 1 ]; then
    # Limit native Rust compilation parallelism to reduce memory pressure on phones.
    export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-1}"
    # Termux's stock Rust package lacks host .rlib artifacts needed by
    # proc-macro/build-script crates, so pydantic-core cannot compile from source.
    # Prefer the matching Android wheel from the Termux User Repository (TUR).
    if ! "${VENV_PYTHON}" -m pip install \
        --extra-index-url https://eutalix.github.io/android-pydantic-core/ \
        --only-binary=pydantic-core \
        -r "${ENGINE_DIR}/requirements-termux.txt"; then
        printf "${RED}  [X] Termux dependency installation failed.\n${NC}"
        printf "${YELLOW}      pydantic-core needs a matching Android wheel; source compilation is not supported by the stock Termux Rust package.\n${NC}"
        printf "${YELLOW}      Check that the Android wheel package index is reachable, then rerun this installer.\n${NC}"
        exit 1
    fi
else
    if [ "$USE_VENV" -eq 1 ]; then
        "${VENV_PYTHON}" -m pip install --quiet --upgrade pip 2>/dev/null || true
        spin "Installing core dependencies" "${VENV_PYTHON}" -m pip install --quiet -r "${ENGINE_DIR}/requirements.txt"
        printf "${CYAN}  [..] Installing optional desktop GUI dependencies...\n${NC}"
        spin "Installing desktop dependencies" "${RUN_PYTHON}" -m pip install --quiet "${ENGINE_DIR}[desktop]"
    else
        # Handles Debian/Ubuntu PEP 668 externally-managed environments.
        "$PYTHON_BIN" -m pip install --user --quiet --break-system-packages -r "${ENGINE_DIR}/requirements.txt" 2>/dev/null || \
        "$PYTHON_BIN" -m pip install --user --quiet -r "${ENGINE_DIR}/requirements.txt"
        printf "${CYAN}  [..] Installing optional desktop GUI dependencies...\n${NC}"
        "$PYTHON_BIN" -m pip install --user --quiet --break-system-packages "${ENGINE_DIR}[desktop]" 2>/dev/null || \
        "$PYTHON_BIN" -m pip install --user --quiet "${ENGINE_DIR}[desktop]"
    fi
fi
printf "${GREEN}  [OK] Dependencies installed successfully.\n${NC}"

# 6a. Automatically include existing homes of the invoking and selected accounts.
if [[ "$SHARED_INSTALL" -eq 1 ]]; then
    shared_home_real="$(readlink -f "$NOLTHIRA_HOME")"
    for account in "${SHARED_ACCOUNTS[@]}"; do
        account_home="$(getent passwd "$account" | cut -d: -f6)"
        [[ -n "$account_home" ]] || continue
        for home_name in .nolthira .nexus; do
            source_home="$account_home/$home_name"
            [[ -d "$source_home" ]] || continue
            source_real="$(readlink -f "$source_home")"
            [[ "$source_real" == "$shared_home_real" ]] && continue
            already_listed=0
            for existing_source in "${MERGE_FROM[@]}"; do
                if [[ "$(readlink -f "$existing_source")" == "$source_real" ]]; then
                    already_listed=1
                    break
                fi
            done
            [[ "$already_listed" -eq 1 ]] || MERGE_FROM+=("$source_home")
        done
    done
fi

# 6b. Import any additional homes without deleting or overwriting source data.
if [[ "$SHARED_INSTALL" -eq 1 && ${#MERGE_FROM[@]} -gt 0 ]]; then
    for source_home in "${MERGE_FROM[@]}"; do
        [[ -d "$source_home" ]] || { echo "Merge source does not exist: $source_home" >&2; exit 1; }
        if [[ "$(readlink -f "$source_home")" == "$(readlink -f "$NOLTHIRA_HOME")" ]]; then
            echo "Skipping merge source identical to shared home: $source_home"
            continue
        fi
        printf "${CYAN}  [..] Merging missing data from ${source_home}...\\n${NC}"
        NOLTHIRA_SHARED_HOME="$NOLTHIRA_HOME" NOLTHIRA_SHARED_MODE=1 PYTHONPATH="${ENGINE_DIR}:${PYTHONPATH}" \
            "${RUN_PYTHON}" -m nolthira.migrate_shared_home --source "$source_home" --target "$NOLTHIRA_HOME"
    done
fi

# 7. Setup default ~/.nolthira/.env if not present
GLOBAL_ENV="${NOLTHIRA_HOME}/.env"
EXAMPLE_ENV="${ENGINE_DIR}/.env.example"
if [ ! -f "${GLOBAL_ENV}" ]; then
    if [ -f "${EXAMPLE_ENV}" ]; then
        cp "${EXAMPLE_ENV}" "${GLOBAL_ENV}"
    else
        cat <<EOF > "${GLOBAL_ENV}"
OPENAI_API_BASE=https://openrouter.ai/api/v1
OPENAI_API_KEY=your_api_key_here
NOLTHIRA_MODEL=anthropic/claude-3.5-sonnet
NOLTHIRA_TEMPERATURE=0.7
EOF
    fi
    printf "${GREEN}  [OK] Generated global config at ${GLOBAL_ENV}\n${NC}"
fi

# 8. Create launcher scripts in ~/.nolthira/bin
stage "Launcher & PATH"
LAUNCHER="${BIN_DIR}/nolthira"
cat <<EOF > "${LAUNCHER}"
#!/usr/bin/env bash
export PYTHONPATH="${ENGINE_DIR}:\${PYTHONPATH}"
if [ "${SHARED_INSTALL}" = "1" ]; then
    export NOLTHIRA_SHARED_HOME="${NOLTHIRA_HOME}"
    export NOLTHIRA_SHARED_MODE=1
    umask 0007
fi
exec "${RUN_PYTHON}" -m nolthira.cli "\$@"
EOF
chmod +x "${LAUNCHER}"

# Remove old aliases created by previous Nolthira installer versions.
rm -f "${BIN_DIR}/nexus" "${BIN_DIR}/nexuss" "${BIN_DIR}/nexus-agent"
printf "${GREEN}  [OK] Created CLI launcher in ${BIN_DIR}\n${NC}"

# 9. Link directly into system PATH locations so 'nolthira' works INSTANTLY in any open shell
LINKED_SYSTEM=0
if [ "$IS_TERMUX" -eq 1 ]; then
    SYSTEM_PATH_DIRS=("$PREFIX/bin")
else
    SYSTEM_PATH_DIRS=(/usr/local/bin /usr/bin)
fi

for sys_dir in "${SYSTEM_PATH_DIRS[@]}"; do
    if [ -d "$sys_dir" ]; then
        if [ -w "$sys_dir" ] || [ "$(id -u)" -eq 0 ]; then
            ln -sf "${LAUNCHER}" "${sys_dir}/nolthira" 2>/dev/null
            for legacy_name in nexus nexuss nexus-agent; do
                legacy_path="${sys_dir}/${legacy_name}"
                if [ -L "$legacy_path" ] && [ "$(readlink -f "$legacy_path" 2>/dev/null)" = "$(readlink -f "${LAUNCHER}")" ]; then
                    rm -f "$legacy_path"
                fi
            done
            LINKED_SYSTEM=1
            printf "${GREEN}  [OK] Linked 'nolthira' to ${sys_dir} \n${NC}"
            break
        elif command -v sudo >/dev/null 2>&1; then
            if sudo -n ln -sf "${LAUNCHER}" "${sys_dir}/nolthira" 2>/dev/null; then
                for legacy_name in nexus nexuss nexus-agent; do
                    legacy_path="${sys_dir}/${legacy_name}"
                    if [ -L "$legacy_path" ] && [ "$(readlink -f "$legacy_path" 2>/dev/null)" = "$(readlink -f "${LAUNCHER}")" ]; then
                        sudo rm -f "$legacy_path"
                    fi
                done
                LINKED_SYSTEM=1
                printf "${GREEN}  [OK] Linked 'nolthira' to ${sys_dir} via sudo \n${NC}"
                break
            fi
        fi
    fi
done

# 9a. Finalize group-shared permissions and route selected accounts to
# the same launcher. No account name or machine path is baked into project code.
if [[ "$SHARED_INSTALL" -eq 1 ]]; then
    chgrp -R "$SHARED_GROUP" "$NOLTHIRA_HOME"
    find "$NOLTHIRA_HOME" -type d -exec chmod 2770 {} +
    find "$NOLTHIRA_HOME" -type f -exec chmod g+rwX,o-rwx {} +

    launcher_accounts=("${SHARED_ACCOUNTS[@]}")
    declare -A linked_accounts=()
    for account in "${launcher_accounts[@]}"; do
        [[ -n "$account" && -z "${linked_accounts["$account"]:-}" ]] || continue
        linked_accounts["$account"]=1
        account_home="$(getent passwd "$account" | cut -d: -f6)"
        [[ -n "$account_home" ]] || continue

        # Import account-level Agent skill directories into the shared skills
        # store without deleting source files or replacing existing shared skills.
        for skill_source in \
            "$account_home/.agents/skills" \
            "$account_home/.agents/nolthira/skills" \
            "$account_home/.agents/nexus/skills"; do
            if [[ -d "$skill_source" ]]; then
                mkdir -p "$NOLTHIRA_HOME/skills"
                cp -a -n "$skill_source/." "$NOLTHIRA_HOME/skills/"
            fi
        done

        # Fold account-level MCP catalogs into one shared global config.
        for mcp_source in \
            "$account_home/.agents/mcp.json" \
            "$account_home/.agents/mcp_servers.json" \
            "$account_home/.config/nolthira/mcp.json" \
            "$account_home/.config/nolthira/mcp_servers.json" \
            "$account_home/.config/nexus/mcp.json" \
            "$account_home/.config/nexus/mcp_servers.json"; do
            if [[ -f "$mcp_source" ]]; then
                NOLTHIRA_SHARED_HOME="$NOLTHIRA_HOME" NOLTHIRA_SHARED_MODE=1 PYTHONPATH="${ENGINE_DIR}:${PYTHONPATH}" \
                    "${RUN_PYTHON}" -m nolthira.migrate_shared_home --target "$NOLTHIRA_HOME" --mcp-source "$mcp_source" >/dev/null
            fi
        done

        if [[ "$(id -u "$account")" -eq 0 ]]; then
            git config --global --get-all safe.directory 2>/dev/null | grep -Fxq "$ENGINE_DIR" || \
                git config --global --add safe.directory "$ENGINE_DIR" || true
        else
            runuser -u "$account" -- env HOME="$account_home" git config --global --get-all safe.directory 2>/dev/null | grep -Fxq "$ENGINE_DIR" || \
                runuser -u "$account" -- env HOME="$account_home" git config --global --add safe.directory "$ENGINE_DIR" || true
        fi
        account_bin="${account_home}/.nolthira/bin"
        account_launcher="${account_bin}/nolthira"
        mkdir -p "$account_bin"
        if [[ "$(readlink -m "$account_launcher")" != "$(readlink -m "$LAUNCHER")" ]]; then
            ln -sfn "$LAUNCHER" "$account_launcher"
        fi
    done
    # Account-level skills are copied with archive permissions, so normalize
    # ownership and group-write access again after importing them.
    chgrp -R "$SHARED_GROUP" "$NOLTHIRA_HOME"
    find "$NOLTHIRA_HOME" -type d -exec chmod 2770 {} +
    find "$NOLTHIRA_HOME" -type f -exec chmod g+rwX,o-rwx {} +

    # Make every selected account's conventional ~/.nolthira path resolve
    # to the one shared home. Preserve replaced directories as dated backups.
    shared_home_real="$(readlink -m "$NOLTHIRA_HOME")"
    for account in "${launcher_accounts[@]}"; do
        account_home="$(getent passwd "$account" | cut -d: -f6)"
        [[ -n "$account_home" && -d "$account_home" ]] || continue
        account_nolthira="$account_home/.nolthira"
        account_nolthira_real="$(readlink -m "$account_nolthira")"
        [[ "$account_nolthira_real" == "$shared_home_real" ]] && continue

        backup_path=""
        if [[ -e "$account_nolthira" || -L "$account_nolthira" ]]; then
            stamp="$(date +%Y%m%d%H%M%S)"
            backup_path="$account_nolthira.pre-shared-$stamp"
            suffix=0
            while [[ -e "$backup_path" || -L "$backup_path" ]]; do
                suffix=$((suffix + 1))
                backup_path="$account_nolthira.pre-shared-$stamp-$suffix"
            done
            mv -- "$account_nolthira" "$backup_path"
        fi
        if ! ln -s "$NOLTHIRA_HOME" "$account_nolthira"; then
            if [[ -n "$backup_path" && ( -e "$backup_path" || -L "$backup_path" ) ]]; then
                mv -- "$backup_path" "$account_nolthira"
            fi
            echo "Could not link $account_nolthira to the shared home." >&2
            exit 1
        fi
    done

    chmod 2770 "$NOLTHIRA_HOME"
    printf "${GREEN}  [OK] Shared home enabled at ${NOLTHIRA_HOME} (group: ${SHARED_GROUP})\\n${NC}"
    printf "${YELLOW}  [!] Selected users must start a new login session to receive the shared group.\\n${NC}"
fi

# 10. Configure shell profile for permanent PATH fallback
SHELL_CONFIGS=()
[ -f "${HOME}/.bashrc" ] && SHELL_CONFIGS+=("${HOME}/.bashrc")
[ -f "${HOME}/.zshrc" ] && SHELL_CONFIGS+=("${HOME}/.zshrc")
[ -f "${HOME}/.profile" ] && SHELL_CONFIGS+=("${HOME}/.profile")

PATH_EXPORT="export PATH=\"${BIN_DIR}:\$PATH\""
ADDED_TO_PROFILE=0

for cfg in "${SHELL_CONFIGS[@]}"; do
    if ! grep -q ".nolthira/bin" "$cfg" 2>/dev/null; then
        echo "" >> "$cfg"
        echo "# Nolthira Agent CLI" >> "$cfg"
        echo "$PATH_EXPORT" >> "$cfg"
        ADDED_TO_PROFILE=1
    fi
done

if [ "$ADDED_TO_PROFILE" -eq 1 ]; then
    printf "${GREEN}  [OK] Added ~/.nolthira/bin to shell profile (PATH)\n${NC}"
fi

echo ""
BAR=""
for _i in $(seq 1 60); do BAR="${BAR}━"; done
printf "${CYAN}  %s${NC} 100%%\n" "$BAR"
rm -f "$INSTALL_LOG" 2>/dev/null || true
printf "  ────────────────────────────────────────────────────────────\n"
printf "${GREEN}  ✨ Nolthira Agent Orchestrator has been successfully installed!\n${NC}"
echo ""
printf "${WHITE}  🚀 Getting Started:\n${NC}"
printf "${GRAY}     1. Configure your API key:\n${NC}"
printf "${CYAN}        nano ${GLOBAL_ENV}\n${NC}"
printf "${GRAY}     2. Launch Nolthira from any folder:\n${NC}"
printf "${YELLOW}        nolthira\n${NC}"
echo ""
