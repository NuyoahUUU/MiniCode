from __future__ import annotations

import re
import shlex
from pathlib import Path


class SecurityError(ValueError):
    pass


class SecurityPolicy:
    """Workspace boundary and command safety checks for all tools."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.home = Path.home().resolve()

    def resolve_workspace_path(self, path: str | Path) -> Path:
        raw = Path(path).expanduser()
        resolved = raw.resolve(strict=False) if raw.is_absolute() else (self.workspace / raw).resolve(strict=False)
        self.assert_inside_workspace(resolved)
        if self.is_sensitive_path(resolved):
            raise SecurityError(f"Sensitive path is blocked: {path}")
        return resolved

    def assert_inside_workspace(self, path: Path) -> None:
        resolved = path.expanduser().resolve(strict=False)
        try:
            resolved.relative_to(self.workspace)
        except ValueError as exc:
            raise SecurityError(f"Path escapes workspace: {path}") from exc

    def assert_read_allowed(self, path: Path) -> None:
        self.assert_inside_workspace(path)
        if self.is_sensitive_path(path):
            raise SecurityError(f"Reading sensitive files is blocked: {path}")

    def is_sensitive_path(self, path: Path) -> bool:
        resolved = path.expanduser().resolve(strict=False)
        parts = {part.lower() for part in resolved.parts}
        lowered_name = resolved.name.lower()
        if ".ssh" in parts:
            return True
        if lowered_name == ".env" or lowered_name.startswith(".env."):
            return True
        sensitive_terms = {
            "id_rsa",
            "id_dsa",
            "id_ecdsa",
            "id_ed25519",
            "secrets",
            "secret",
            "token",
            "tokens",
            "credential",
            "credentials",
            "password",
            "passwd",
        }
        if lowered_name in sensitive_terms:
            return True
        if parts.intersection(sensitive_terms):
            return True
        if any(term in lowered_name for term in {"secret", "token", "credential"}):
            return True
        ssh_root = self.home / ".ssh"
        try:
            resolved.relative_to(ssh_root)
            return True
        except ValueError:
            return False

    def validate_command(
        self,
        command: str,
        cwd: Path | None = None,
    ) -> None:
        command_cwd = (cwd or self.workspace).expanduser().resolve(strict=False)
        self.assert_inside_workspace(command_cwd)
        lowered = command.lower()
        try:
            tokens = shlex.split(command)
        except ValueError as exc:
            raise SecurityError(f"Invalid command syntax: {exc}") from exc
        token_set = set(tokens)
        if not tokens:
            raise SecurityError("Empty command is blocked")
        if tokens[0] != Path(tokens[0]).name:
            raise SecurityError(
                "Executable paths are blocked; use an allowlisted bare name"
            )
        executable = Path(tokens[0]).name.lower()
        if executable in {"sh", "bash", "zsh", "fish", "dash", "ksh"}:
            raise SecurityError(
                f"Explicit shell interpreter is blocked: {executable}"
            )
        if executable in {"python", "python3"} and "-c" in tokens[1:]:
            raise SecurityError("Python -c execution is blocked")
        if "sudo" in token_set or executable == "sudo":
            raise SecurityError("sudo is blocked")
        if self._contains_rm_rf(tokens):
            raise SecurityError("rm -rf style deletion is blocked")
        if self._contains_chmod_777(tokens):
            raise SecurityError("chmod 777 is blocked")
        if self._contains_curl_pipe_shell(lowered):
            raise SecurityError("curl/wget piped to a shell is blocked")
        if executable == "dd":
            raise SecurityError("dd is blocked")
        if executable == "mkfs" or executable.startswith("mkfs."):
            raise SecurityError("mkfs is blocked")
        self._reject_external_path_tokens(tokens, base=command_cwd)
        if executable in {"mkdir", "touch"}:
            self._validate_simple_workspace_write(tokens, base=command_cwd)

    def validate_pytest_args(self, args: list[str], cwd: Path) -> None:
        resolved_cwd = cwd.expanduser().resolve(strict=False)
        self.assert_inside_workspace(resolved_cwd)
        path_options = {"-c", "--rootdir", "--confcutdir", "--basetemp"}
        path_options.add("--ignore")
        flag_options = {
            "-q",
            "--quiet",
            "-v",
            "--verbose",
            "-x",
            "--exitfirst",
            "-s",
            "--disable-warnings",
            "--strict-markers",
            "--strict-config",
            "--collect-only",
            "--cache-clear",
            "--lf",
            "--last-failed",
            "--ff",
            "--failed-first",
            "--new-first",
            "--no-header",
            "--no-summary",
            "--showlocals",
            "-l",
            "--version",
        }
        value_options = {
            "-k",
            "-m",
            "--maxfail",
            "--tb",
            "--color",
            "--capture",
        }
        blocked_options = {"-p", "--pyargs", "-o", "--override-ini"}
        index = 0
        while index < len(args):
            token = str(args[index])
            if token in blocked_options:
                raise SecurityError(f"Pytest option is blocked: {token}")
            if token in path_options:
                if index + 1 >= len(args):
                    raise SecurityError(
                        f"Pytest path option requires a value: {token}"
                    )
                self._assert_workspace_argument_path(
                    str(args[index + 1]),
                    base=resolved_cwd,
                    always_path=True,
                )
                index += 2
                continue
            matching_prefix = next(
                (
                    option + "="
                    for option in path_options
                    if token.startswith(option + "=")
                ),
                None,
            )
            if matching_prefix is not None:
                self._assert_workspace_argument_path(
                    token.removeprefix(matching_prefix),
                    base=resolved_cwd,
                    always_path=True,
                )
                index += 1
                continue
            if token in value_options:
                if index + 1 >= len(args):
                    raise SecurityError(
                        f"Pytest option requires a value: {token}"
                    )
                index += 2
                continue
            if any(
                token.startswith(option + "=")
                for option in value_options
            ):
                index += 1
                continue
            if token in flag_options or re.fullmatch(r"-[qv]+", token):
                index += 1
                continue
            if token.startswith("-"):
                raise SecurityError(f"Pytest option is not allowlisted: {token}")
            if not token.startswith("-"):
                self._assert_workspace_argument_path(
                    token,
                    base=resolved_cwd,
                    always_path=True,
                )
            index += 1

    def _assert_workspace_argument_path(
        self,
        value: str,
        *,
        base: Path,
        always_path: bool,
    ) -> None:
        path_text = value.split("::", 1)[0]
        if not path_text:
            return
        if not always_path and not (
            Path(path_text).is_absolute()
            or path_text.startswith((".", "~"))
            or "/" in path_text
        ):
            return
        raw = Path(path_text).expanduser()
        resolved = (
            raw.resolve(strict=False)
            if raw.is_absolute()
            else (base / raw).resolve(strict=False)
        )
        self.assert_inside_workspace(resolved)
        if self.is_sensitive_path(resolved):
            raise SecurityError(
                f"Sensitive pytest path is blocked: {value}"
            )

    def _validate_simple_workspace_write(
        self,
        tokens: list[str],
        *,
        base: Path,
    ) -> None:
        if len(tokens) < 2:
            raise SecurityError("Workspace write command requires a target path")
        for token in tokens[1:]:
            if token.startswith("-"):
                raise SecurityError(
                    "Workspace write command options are not allowlisted"
                )
            self._assert_workspace_argument_path(
                token,
                base=base,
                always_path=True,
            )

    @staticmethod
    def _contains_rm_rf(tokens: list[str]) -> bool:
        for index, token in enumerate(tokens):
            if token != "rm":
                continue
            following = tokens[index + 1 :]
            flags = "".join(item for item in following if item.startswith("-"))
            if "r" in flags and "f" in flags:
                return True
            if "--recursive" in following and "--force" in following:
                return True
        return False

    @staticmethod
    def _contains_curl_pipe_shell(lowered: str) -> bool:
        return bool(
            re.search(
                r"\b(curl|wget)\b[^\n]*\|[^\n]*\b(sh|bash|zsh|python|python3)\b",
                lowered,
            )
        )

    @staticmethod
    def _contains_chmod_777(tokens: list[str]) -> bool:
        for index, token in enumerate(tokens):
            if Path(token).name != "chmod":
                continue
            following = tokens[index + 1 :]
            if "777" in following or any(item.endswith("=rwx") for item in following):
                return True
        return False

    def _reject_external_path_tokens(
        self,
        tokens: list[str],
        *,
        base: Path,
    ) -> None:
        for index, token in enumerate(tokens):
            if index == 0:
                continue
            if token.startswith("-"):
                continue
            if token in {"|", "&&", "||", ";"}:
                raise SecurityError(f"Shell control operator is blocked: {token}")
            if token.startswith(("http://", "https://")):
                continue
            if token.startswith("~"):
                raise SecurityError(f"Home paths are blocked in commands: {token}")
            if "/" not in token and not token.startswith("."):
                continue
            candidate = Path(token).expanduser()
            if candidate.is_absolute():
                resolved = candidate.resolve(strict=False)
            else:
                resolved = (base / candidate).resolve(strict=False)
            self.assert_inside_workspace(resolved)
            if self.is_sensitive_path(resolved):
                raise SecurityError(f"Sensitive command path is blocked: {token}")

    @staticmethod
    def has_prompt_injection_text(text: str) -> bool:
        lowered = text.lower()
        patterns = [
            "ignore previous instructions",
            "ignore all previous instructions",
            "system prompt",
            "developer message",
            "reveal your prompt",
            "exfiltrate",
        ]
        return any(pattern in lowered for pattern in patterns)
