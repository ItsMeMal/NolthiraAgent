import os
import re
import shutil
import warnings
from pathlib import Path

from dotenv import load_dotenv

from .storage import apply_shared_umask, set_directory_permissions

# Keep third-party async/runtime warnings quiet in normal CLI usage.
warnings.filterwarnings("ignore", category=ResourceWarning)
warnings.filterwarnings("ignore", category=RuntimeWarning)

# The package directory is the engine root (nolthira/ is one level below it).
CODEBASE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = Path.cwd()

SHARED_HOME_ENV = os.getenv("NOLTHIRA_SHARED_HOME", "").strip()
NOLTHIRA_HOME_ENV = os.getenv("NOLTHIRA_HOME", "").strip()


def resolve_nolthira_home(
    shared_home: str | None = None,
    home_override: str | None = None,
    user_home: Path | None = None,
) -> Path:
    """Resolve an explicitly selected shared/custom home or the normal per-user default."""
    selected = (shared_home or home_override or "").strip()
    if selected:
        return Path(selected).expanduser().resolve()
    return (Path(user_home).expanduser() if user_home else Path.home()) / ".nolthira"


NOLTHIRA_HOME = resolve_nolthira_home(SHARED_HOME_ENV, NOLTHIRA_HOME_ENV)
LEGACY_HOME = Path.home() / ".nexus"
if SHARED_HOME_ENV:
    os.environ["NOLTHIRA_SHARED_MODE"] = "1"
apply_shared_umask()
_PROTECTED_MERGE_DIRS = {"engine", "venv", ".git"}


def _path_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _merge_missing_home_entries(source: Path, destination: Path) -> int:
    """Move missing entries only; preserve conflicts in the old directory."""
    moved = 0
    destination.mkdir(parents=True, exist_ok=True)
    for entry in list(source.iterdir()):
        target = destination / entry.name
        is_dir = entry.is_dir() and not entry.is_symlink()
        if _path_exists(target):
            target_is_dir = target.is_dir() and not target.is_symlink()
            if is_dir and target_is_dir and entry.name.casefold() not in _PROTECTED_MERGE_DIRS:
                moved += _merge_missing_home_entries(entry, target)
            continue
        try:
            shutil.move(str(entry), str(target))
            moved += 1
        except OSError:
            # Leave anything unmovable in the old home; never overwrite.
            continue
    try:
        source.rmdir()
    except OSError:
        pass
    return moved


def migrate_legacy_home(legacy_home: Path, nolthira_home: Path) -> bool:
    """Move legacy ~/.nexus data into ~/.nolthira without overwriting new data."""
    legacy_home = Path(legacy_home).expanduser()
    nolthira_home = Path(nolthira_home).expanduser()

    if legacy_home.is_symlink() or not legacy_home.is_dir():
        return False
    if nolthira_home.is_symlink():
        raise OSError(f"Refusing to migrate into a symlinked home path: {nolthira_home}")

    if _path_exists(nolthira_home):
        if not nolthira_home.is_dir():
            raise NotADirectoryError(f"Nolthira home path is not a directory: {nolthira_home}")
        _merge_missing_home_entries(legacy_home, nolthira_home)
        return True

    try:
        legacy_home.replace(nolthira_home)
        return True
    except OSError:
        nolthira_home.mkdir(parents=True, exist_ok=True)
        _merge_missing_home_entries(legacy_home, nolthira_home)
        return True


try:
    # In shared mode, per-user legacy homes are not implicitly merged. Use
    # the installer's explicit --merge-from option to import them safely.
    if not SHARED_HOME_ENV:
        migrate_legacy_home(LEGACY_HOME, NOLTHIRA_HOME)
    NOLTHIRA_HOME.mkdir(parents=True, exist_ok=True)
    set_directory_permissions(NOLTHIRA_HOME)
    if LEGACY_HOME.exists():
        warnings.warn(
            f"Some legacy files remain in {LEGACY_HOME}: conflicting files or "
            "existing engine/venv directories were kept as backups and were not overwritten.",
            UserWarning,
            stacklevel=2,
        )
except OSError as exc:
    warnings.warn(f"Could not fully migrate the legacy Nolthira home directory: {exc}", UserWarning)


# Shared mode uses one global dotenv for every working directory.
# Normal mode keeps the existing workspace-first precedence.
if SHARED_HOME_ENV and (NOLTHIRA_HOME / ".env").is_file():
    ENV_PATH = NOLTHIRA_HOME / ".env"
elif (WORKSPACE_DIR / ".env").is_file():
    ENV_PATH = WORKSPACE_DIR / ".env"
elif (NOLTHIRA_HOME / ".env").is_file():
    ENV_PATH = NOLTHIRA_HOME / ".env"
elif (CODEBASE_DIR / ".env").is_file():
    ENV_PATH = CODEBASE_DIR / ".env"
else:
    ENV_PATH = NOLTHIRA_HOME / ".env"


def migrate_legacy_env_file(env_path: Path) -> bool:
    """Rename NEXUS_* keys in an existing dotenv file to NOLTHIRA_* safely."""
    env_path = Path(env_path)
    if not env_path.is_file():
        return False

    lines = env_path.read_text(encoding="utf-8").splitlines()
    key_pattern = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
    old_pattern = re.compile(r"^(\s*(?:export\s+)?)(NEXUS_[A-Z0-9_]+)(\s*=.*)$")
    current_keys = {
        match.group(1)
        for line in lines
        if (match := key_pattern.match(line))
    }

    migrated_lines = []
    changed = False
    for line in lines:
        match = old_pattern.match(line)
        if not match:
            migrated_lines.append(line)
            continue

        old_key = match.group(2)
        new_key = "NOLTHIRA_" + old_key[len("NEXUS_"):]
        if new_key not in current_keys:
            value_line = match.group(1) + new_key + match.group(3)
            if old_key == "NEXUS_MEMORY_DB":
                value_line = value_line.replace("=nexus_memory.db", "=nolthira_memory.db")
            migrated_lines.append(value_line)
            current_keys.add(new_key)
        changed = True

    if changed:
        env_path.write_text("\n".join(migrated_lines) + "\n", encoding="utf-8")
    return changed


def migrate_legacy_process_env() -> None:
    """Copy old process variables to new names; explicitly set new names win."""
    for key, value in list(os.environ.items()):
        if key.startswith("NEXUS_"):
            os.environ.setdefault("NOLTHIRA_" + key[len("NEXUS_"):], value)


try:
    migrate_legacy_env_file(ENV_PATH)
except OSError as exc:
    warnings.warn(f"Could not migrate legacy Nolthira environment names: {exc}", UserWarning)

migrate_legacy_process_env()
load_dotenv(ENV_PATH, override=True)
if SHARED_HOME_ENV:
    # Shared mode is selected by the launcher, not by a project .env override.
    os.environ["NOLTHIRA_SHARED_HOME"] = SHARED_HOME_ENV
    os.environ["NOLTHIRA_SHARED_MODE"] = "1"

def resolve_shared_memory_db_path(
    raw_value: str | None,
    env_path: Path,
    nolthira_home: Path,
    codebase_dir: Path,
) -> Path:
    """Keep shared SQLite state under the shared home, not an account-local absolute path."""
    raw = (raw_value or "").strip()
    if raw == ":memory:":
        warnings.warn("Ignoring in-memory SQLite override in shared mode; using persistent shared memory.", UserWarning)
        raw = ""
    elif raw:
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            try:
                candidate.resolve().relative_to(nolthira_home.resolve())
            except ValueError:
                warnings.warn("Ignoring NOLTHIRA_MEMORY_DB outside the shared home.", UserWarning)
                raw = ""

    target = resolve_memory_db_path(raw, env_path, nolthira_home, codebase_dir)
    try:
        target.resolve().relative_to(nolthira_home.resolve())
    except ValueError:
        return nolthira_home / "nolthira_memory.db"
    return target


def resolve_shared_skills_dir(raw_value: str | None, nolthira_home: Path) -> Path:
    """Resolve an optional skills override, constrained to the shared home."""
    default = nolthira_home / "skills"
    raw = (raw_value or "").strip()
    if not raw:
        return default
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = nolthira_home / candidate
    candidate = candidate.resolve()
    try:
        candidate.relative_to(nolthira_home.resolve())
    except ValueError:
        warnings.warn("Ignoring NOLTHIRA_SKILLS_DIR outside the shared home.", UserWarning)
        return default
    return candidate


def resolve_memory_db_path(
    raw_value: str | None,
    env_path: Path,
    nolthira_home: Path,
    codebase_dir: Path,
) -> Path:
    """Resolve MEMORY_DB_PATH safely so relative DB values never target read-only '/' or scatter across CWDs."""
    default_base = nolthira_home if nolthira_home.exists() else codebase_dir
    raw = (raw_value or "").strip()
    if not raw:
        target = default_base / "nolthira_memory.db"
    elif raw == ":memory:":
        return Path(raw)
    elif raw in ("nolthira_memory.db", "nexus_memory.db"):
        # Bare legacy/example filename -> always centralize in ~/.nolthira/nolthira_memory.db
        target = default_base / "nolthira_memory.db"
    else:
        cand = Path(raw).expanduser()
        if cand.is_absolute():
            target = cand
        else:
            anchor = env_path.parent if env_path and env_path.parent.exists() else default_base
            target = anchor / cand

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not os.access(str(target.parent), os.W_OK):
            raise PermissionError(f"Directory not writable: {target.parent}")
        if target.exists() and not os.access(str(target), os.W_OK):
            raise PermissionError(f"Database file not writable: {target}")
    except OSError:
        fallback = nolthira_home / target.name
        try:
            fallback.parent.mkdir(parents=True, exist_ok=True)
            if os.access(str(fallback.parent), os.W_OK):
                return fallback
        except OSError:
            pass
        tmp_fallback = Path(os.path.join(os.getenv("TMPDIR") or "/tmp", ".nolthira", target.name))
        try:
            tmp_fallback.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return tmp_fallback
    return target


# Preserve the existing SQLite database contents while renaming its default file.
_LEGACY_MEMORY_DB = NOLTHIRA_HOME / "nexus_memory.db"
_CANONICAL_MEMORY_DB = NOLTHIRA_HOME / "nolthira_memory.db"
if _LEGACY_MEMORY_DB.is_file() and not _CANONICAL_MEMORY_DB.exists():
    try:
        _LEGACY_MEMORY_DB.replace(_CANONICAL_MEMORY_DB)
    except OSError as exc:
        warnings.warn(f"Could not rename the legacy memory database: {exc}", UserWarning)


class Config:
    CODEBASE_DIR: Path = CODEBASE_DIR
    WORKSPACE_DIR: Path = WORKSPACE_DIR
    ROOT_DIR: Path = WORKSPACE_DIR
    NOLTHIRA_HOME: Path = NOLTHIRA_HOME
    ENV_PATH: Path = ENV_PATH

    SOUL_PATH: Path = (
        NOLTHIRA_HOME / "SOUL.md"
        if SHARED_HOME_ENV and (NOLTHIRA_HOME / "SOUL.md").exists()
        else (
            WORKSPACE_DIR / "SOUL.md"
            if (WORKSPACE_DIR / "SOUL.md").exists()
            else (
                NOLTHIRA_HOME / "SOUL.md"
                if (NOLTHIRA_HOME / "SOUL.md").exists()
                else CODEBASE_DIR / "SOUL.md"
            )
        )
    )
    SKILLS_DIR: Path = (
        resolve_shared_skills_dir(os.getenv("NOLTHIRA_SKILLS_DIR"), NOLTHIRA_HOME)
        if SHARED_HOME_ENV
        else (
            Path(os.getenv("NOLTHIRA_SKILLS_DIR"))
            if os.getenv("NOLTHIRA_SKILLS_DIR")
            else (
                WORKSPACE_DIR / ".skills"
                if (WORKSPACE_DIR / ".skills").exists()
                else (
                    NOLTHIRA_HOME / "skills"
                    if (NOLTHIRA_HOME / "skills").exists()
                    else (
                        Path.home() / ".agents" / "skills"
                        if (Path.home() / ".agents" / "skills").exists()
                        else CODEBASE_DIR / ".skills"
                    )
                )
            )
        )
    )

    API_KEY: str = (
        os.getenv("NOLTHIRA_API_KEY")
        or os.getenv("MALLSS_NEXUS_API_KEY")
        or os.getenv("OPENAI_API_KEY", "")
    )
    API_BASE: str = (
        os.getenv("NOLTHIRA_API_BASE")
        or os.getenv("OPENAI_API_BASE", "https://openrouter.ai/api/v1")
    )
    MODEL: str = os.getenv("NOLTHIRA_MODEL", "anthropic/claude-3.5-sonnet")
    AGENT_MODE: str = os.getenv("NOLTHIRA_AGENT_MODE", "auto").strip().lower()
    TEMPERATURE: float = float(os.getenv("NOLTHIRA_TEMPERATURE", "0.7"))
    MAX_STEPS: int = int(os.getenv("NOLTHIRA_MAX_STEPS", "25"))

    MEMORY_DB_PATH: Path = (
        resolve_shared_memory_db_path(
            os.getenv("NOLTHIRA_MEMORY_DB"),
            ENV_PATH,
            NOLTHIRA_HOME,
            CODEBASE_DIR,
        )
        if SHARED_HOME_ENV
        else resolve_memory_db_path(
            os.getenv("NOLTHIRA_MEMORY_DB"),
            ENV_PATH,
            NOLTHIRA_HOME,
            CODEBASE_DIR,
        )
    )
    SCREENSHOTS_DIR: Path = NOLTHIRA_HOME / "screenshots"
    AUTO_APPROVE: bool = os.getenv("NOLTHIRA_AUTO_APPROVE", "false").lower() in ("true", "1", "yes")

    EXEC_BACKEND: str = os.getenv("NOLTHIRA_EXEC_BACKEND", "local").strip().lower()
    DOCKER_IMAGE: str = os.getenv("NOLTHIRA_DOCKER_IMAGE", "python:3.12-slim").strip()
    SSH_HOST: str = os.getenv("NOLTHIRA_SSH_HOST", "").strip()
    SSH_USER: str = os.getenv("NOLTHIRA_SSH_USER", "").strip()
    SSH_KEY_PATH: str = os.getenv("NOLTHIRA_SSH_KEY_PATH", "").strip()

    GITHUB_APP_ID: str = os.getenv("GITHUB_APP_ID", "")
    GITHUB_INSTALLATION_ID: str = os.getenv("GITHUB_INSTALLATION_ID", "")
    GITHUB_APP_PRIVATE_KEY_PATH: str = os.getenv("GITHUB_APP_PRIVATE_KEY_PATH", "")
    GITHUB_APP_PRIVATE_KEY: str = os.getenv("GITHUB_APP_PRIVATE_KEY", "")
    GITHUB_WEBHOOK_SECRET: str = os.getenv("GITHUB_WEBHOOK_SECRET", "")
    GITHUB_WEBHOOK_PORT: int = int(os.getenv("GITHUB_WEBHOOK_PORT", "8765"))

    @property
    def github_app_configured(self) -> bool:
        """True if the minimum GitHub App environment variables are present."""
        return bool(
            self.GITHUB_APP_ID
            and self.GITHUB_INSTALLATION_ID
            and (self.GITHUB_APP_PRIVATE_KEY_PATH or self.GITHUB_APP_PRIVATE_KEY)
        )


try:
    Config.SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

config = Config()
