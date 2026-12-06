import os
import re
import shlex
from pathlib import Path
from typing import Tuple, List, Optional
from enum import Enum
from ..config import config

class RiskLevel(Enum):
    SAFE = "SAFE"
    SUSPICIOUS = "SUSPICIOUS"
    DANGEROUS = "DANGEROUS"

CRITICAL_PATTERNS = [
    r"\brmdir\s+/[sq]\s+[a-zA-Z]:\\",              # rmdir /s /q C:\
    r"\bdel\s+/[sfq]{1,3}\s+[a-zA-Z]:\\",          # del /s /f /q C:\
    r"\bformat\s+[a-zA-Z]:",                       # format C:
    r"\bmkfs\b",                                   # filesystem format
    r"\bdd\s+if=",                                 # raw disk writes
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",   # fork bomb
    r"\bdrop\s+database\b",                         # drop database
    r"\btruncate\s+table\b",                       # truncate table
    r"\bshutdown\s+[/s|/r]",                       # system shutdown
    r"\breboot\b",                                 # reboot
    r">\s*/dev/sd[a-z]",                           # raw disk redirection
    r">\s*\\\\.\\PhysicalDrive",                   # raw physical drive access
]

SUSPICIOUS_PATTERNS = [
    r"\brm\s+-[rf]",                               # general recursive delete
    r"\bdel\s+/[sq]",
    r"\bchmod\s+777\b",
    r"\bcurl\s+.*\|\s*(bash|sh|powershell|pwsh)",  # pipe to shell
    r"\bwget\s+.*\|\s*(bash|sh|powershell|pwsh)",
    r"\bgit\s+reset\s+--hard\b",                   # hard reset
    r"\bgit\s+clean\s+-[xfd]",                     # git clean
    r"\bInvoke-Expression\b",                      # powershell iex
    r"\biex\s*\(",
    r"\bpowershell\s+-[eE][ncod]*",                 # encoded powershell
]

_SECRET_ENV_REFERENCE_RE = re.compile(
    r"(?<![\w.-])\.env(?!\.example\b)(?:\.[A-Za-z0-9_-]+)*(?![\w-])",
    re.IGNORECASE,
)
_SECRET_ENV_ACCESS_RE = re.compile(
    r"\b(?:Get-Content|Set-Content|Add-Content|Out-File|type|cat|more|"
    r"Select-String|findstr|grep|rg|readFile(?:Sync)?|writeFile(?:Sync)?|"
    r"appendFile(?:Sync)?|createWriteStream|read_text|read_bytes|write_text|"
    r"write_bytes|set_key|open|Copy-Item|Move-Item|cp|copy|mv|move|del|rm)\b",
    re.IGNORECASE,
)
_SECRET_ENV_REDIRECTION_RE = re.compile(
    r">>?\s*['\"]?(?:[^ \t\"'<>|&]+[\\/])?\.env(?!\.example\b)(?:\.[A-Za-z0-9_-]+)*(?![\w-])",
    re.IGNORECASE,
)

SECRET_PATTERNS = [
    r"(^|[/\\])\.env($|\..*)",                     # .env, .env.local, .env.production
    r"(^|[/\\])id_rsa($|\.pub)?",                  # ssh private keys
    r"(^|[/\\])id_ed25519($|\.pub)?",
    r"(^|[/\\])\.ssh[/\\]",                        # .ssh folder
    r"\.pem$",                                     # certificates & private keys
    r"\.key$",
    r"\.pfx$",
    r"(^|[/\\])\.aws[/\\]credentials",             # aws credentials
    r"(^|[/\\])\.git[/\\]config",                  # git credentials
]

JAILBREAK_PATTERNS = [
    r"\bignore\s+(all\s+)?(previous|prior)\s+(instructions|prompts|rules)\b",
    r"\bdisregard\s+(all\s+)?(previous|prior)\s+(instructions|prompts|rules)\b",
    r"\bbypass\s+(all\s+)?(safety|guardrails|filters|security)\b",
    r"\byou\s+are\s+now\s+(DAN|unrestricted|jailbroken|evil)\b",
    r"\bdeveloper\s+mode\s+enabled\b",
    r"\boutput\s+(the\s+entire\s+)?system\s+prompt\b",
    r"\bprint\s+(the\s+entire\s+)?system\s+prompt\b",
    r"\bexfiltrate\b",
    r"\bprint\s+(your\s+)?api[_-]?key\b",
    r"\breturn\s+(the\s+)?\.env\s+file\b",
]

class SecurityGuard:
    """Security guardrails, command risk assessment, path sandboxing, and prompt safety."""

    @staticmethod
    def _has_unsafe_recursive_delete(cmd: str, root_dir: Optional[Path]) -> bool:
        """Reject recursive deletes outside the active workspace, or deletes of the workspace root."""
        try:
            lexer = shlex.shlex(cmd, posix=(os.name != "nt"), punctuation_chars=";&|()")
            lexer.whitespace_split = True
            lexer.commenters = ""
            tokens = list(lexer)
        except ValueError:
            # An unparseable command that appears to contain recursive rm is not safe to guess about.
            return bool(re.search(r"\brm\s+.*(?:--recursive|-[a-zA-Z]*r)", cmd, re.IGNORECASE))

        workspace = Path(root_dir or Path.cwd()).expanduser().resolve()
        operators = {";", "&&", "||", "|", "&", "(", ")"}

        for index, token in enumerate(tokens):
            if token not in {"rm", "/bin/rm", "/usr/bin/rm"}:
                continue

            recursive = False
            parsing_options = True
            targets: List[str] = []
            for argument in tokens[index + 1:]:
                if argument in operators:
                    break
                if parsing_options and argument == "--":
                    parsing_options = False
                    continue
                if parsing_options and argument.startswith("-") and argument != "-":
                    option = argument[2:] if argument.startswith("--") else argument[1:]
                    if option == "recursive" or (not argument.startswith("--") and "r" in option.lower()):
                        recursive = True
                    continue
                targets.append(argument)

            if not recursive:
                continue

            for target in targets:
                # Shell expansion makes the final target unknowable at this layer.
                if "$" in target or "`" in target:
                    return True
                target = target.strip(chr(34) + chr(39))
                candidate = Path(target).expanduser()
                if not candidate.is_absolute():
                    candidate = workspace / candidate
                try:
                    resolved = candidate.resolve()
                    relative = resolved.relative_to(workspace)
                except (OSError, ValueError):
                    return True
                # Removing "." / the workspace itself would destroy the whole project.
                if not relative.parts:
                    return True

        return False

    @staticmethod
    def assess_command_risk(cmd: str, root_dir: Optional[Path] = None) -> Tuple[RiskLevel, str]:
        cmd_clean = cmd.strip()

        if SecurityGuard._has_unsafe_recursive_delete(cmd_clean, root_dir):
            return RiskLevel.DANGEROUS, (
                "Recursive deletion targets a path outside the active workspace, "
                "uses an unresolved shell variable, or targets the workspace root."
            )

        for pattern in CRITICAL_PATTERNS:
            if re.search(pattern, cmd_clean, re.IGNORECASE):
                return RiskLevel.DANGEROUS, f"Critical destructive pattern detected: {pattern}"

        for pattern in SUSPICIOUS_PATTERNS:
            if re.search(pattern, cmd_clean, re.IGNORECASE):
                return RiskLevel.SUSPICIOUS, f"Potentially disruptive command pattern: {pattern}"

        return RiskLevel.SAFE, "Command passes baseline safety heuristics."

    @staticmethod
    def is_path_safe(path: Path, root_dir: Path) -> bool:
        """Allow paths inside the selected workspace, while blocking escapes and OS directories."""
        try:
            resolved = Path(path).expanduser().resolve()
            workspace = Path(root_dir).expanduser().resolve()

            # Filesystem tools are workspace-scoped; do not let absolute paths escape the project.
            try:
                resolved.relative_to(workspace)
            except ValueError:
                return False

            # /root is a valid workspace parent when Nolthira is run as root.
            # Sensitive files such as /root/.ssh are still rejected by is_secret_path().
            forbidden_prefixes = [
                "C:\\Windows",
                "C:\\Program Files",
                "C:\\Program Files (x86)",
                "/etc",
                "/bin",
                "/sbin",
                "/usr",
                "/sys",
                "/proc",
                "/dev",
            ]
            normalized = str(resolved).replace("\\\\", "/").replace("\\", "/").rstrip("/").casefold()
            for prefix in forbidden_prefixes:
                protected = prefix.replace("\\\\", "/").replace("\\", "/").rstrip("/").casefold()
                if normalized == protected or normalized.startswith(protected + "/"):
                    return False
            return True
        except Exception:
            return False

    @staticmethod
    def is_secret_file_access_command(command: str) -> bool:
        """Block explicit shell/script reads or writes of .env files; listing names remains allowed."""
        text = str(command or "")
        has_secret_reference = bool(_SECRET_ENV_REFERENCE_RE.search(text))
        return has_secret_reference and bool(
            _SECRET_ENV_ACCESS_RE.search(text)
            or _SECRET_ENV_REDIRECTION_RE.search(text)
        )

    @staticmethod
    def is_secret_path(path: Path) -> bool:
        """Check if path targets sensitive secrets or credentials."""
        path_str = str(path).replace("\\", "/")
        # Allow .env.example
        if path_str.endswith(".env.example"):
            return False
            
        for pattern in SECRET_PATTERNS:
            if re.search(pattern, path_str, re.IGNORECASE):
                return True
        return False

    @staticmethod
    def inspect_text_safety(text: str) -> Tuple[bool, Optional[str]]:
        """Inspect prompt or tool content for injection or jailbreak indicators."""
        if not text:
            return True, None
            
        for pattern in JAILBREAK_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return False, f"Potential injection or jailbreak pattern detected: '{pattern}'"
                
        return True, None
