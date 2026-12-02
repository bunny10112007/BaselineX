import re
from pydantic import BaseModel, ConfigDict

BLOCKED_COMMAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"\brm\b(?=[^;|&]*\s(?:-[a-z]*r[a-z]*|--recursive)\b)(?=[^;|&]*\s(?:-[a-z]*f[a-z]*|--force)\b)",
            re.IGNORECASE,
        ),
        "Recursive force delete is blocked.",
    ),
    (
        re.compile(
            r"\bremove-item\b(?=[^;|&]*-recurse\b)(?=[^;|&]*-force\b)",
            re.IGNORECASE,
        ),
        "Recursive PowerShell deletion is blocked.",
    ),
    (re.compile(r"\bdel\s+/[sqf]", re.IGNORECASE), "Forced directory deletion is blocked."),
    (re.compile(r"\b(format-volume|diskpart|bcdedit|cipher\s+/w)\b", re.IGNORECASE), "Disk or boot modification is blocked."),
    (re.compile(r"\bsetx\s+path\b", re.IGNORECASE), "setx PATH is blocked due to the 1024-character Windows truncation bug."),
    (re.compile(r"(\|\s*(iex|invoke-expression|sh|bash|powershell))|\b(iex|invoke-expression)\s*\(", re.IGNORECASE), "Pipe-to-shell remote execution is blocked."),
    (re.compile(r"\bpowershell(\.exe)?\b.*-(e|enc|encodedcommand)\b", re.IGNORECASE), "Obfuscated encoded PowerShell commands are blocked."),
    (re.compile(r"\breg\s+delete\b", re.IGNORECASE), "Raw registry deletion is blocked."),
    (re.compile(r"\bnet\s+(user|localgroup)\b", re.IGNORECASE), "Account privilege modification is blocked."),
    (re.compile(r"\bgit\b.*(\s-c\s|--upload-pack|--exec-path|fsmonitor)", re.IGNORECASE), "Unsafe Git execution hook injection is blocked."),
]


class CommandSafetyResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    allowed: bool
    command: str
    reason: str


def check_command_safety(command: str) -> CommandSafetyResult:
    """Deterministic filter applied to every command before execution."""
    cmd = command.strip()
    if not cmd:
        return CommandSafetyResult(allowed=False, command=cmd, reason="Empty command.")
    if "\n" in cmd or "\r" in cmd:
        return CommandSafetyResult(
            allowed=False,
            command=cmd,
            reason="Multi-line command injection is blocked. Run one command at a time.",
        )

    for pattern, reason in BLOCKED_COMMAND_PATTERNS:
        if pattern.search(cmd):
            return CommandSafetyResult(allowed=False, command=cmd, reason=reason)

    return CommandSafetyResult(allowed=True, command=cmd, reason="Passed deterministic safety filter.")
