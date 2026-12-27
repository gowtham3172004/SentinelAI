from __future__ import annotations

from pydantic import SecretStr

from sentinelai.adapters.sandbox.docker import DockerSandbox
from sentinelai.apps.worker import make_email, sandbox_settings
from sentinelai.config.settings import Settings
from sentinelai.config.target import TargetConfig


def test_sandbox_is_off_unless_enabled() -> None:
    assert sandbox_settings(Settings(), TargetConfig()) == (None, "")


def test_sandbox_uses_language_defaults_and_scope_policy() -> None:
    target = TargetConfig.model_validate(
        {
            "language": "python",
            "sandbox": {"enabled": True, "regression_command": "pytest -q"},
            "tests_root": "test/",
            "sensitive_modules": ["app/payments.py"],
            "scope_policy": {"max_files_changed": 2, "max_changed_lines": 30},
        }
    )
    settings, note = sandbox_settings(Settings(sandbox_runtime="runsc"), target)
    assert note == ""
    assert settings is not None
    assert isinstance(settings.sandbox, DockerSandbox)
    assert settings.test_command.startswith("python -m pytest")
    assert "{test}" in settings.test_command
    assert settings.regression_command == "pytest -q"
    assert settings.tests_root == "test/"
    assert (settings.scope.max_files, settings.scope.max_changed_lines) == (2, 30)
    assert settings.scope.protected == ("app/payments.py",)


def test_unknown_language_needs_explicit_commands() -> None:
    target = TargetConfig.model_validate({"language": "elixir", "sandbox": {"enabled": True}})
    settings, note = sandbox_settings(Settings(), target)
    assert settings is None
    assert "set sandbox.image" in note
    explicit = TargetConfig.model_validate(
        {
            "language": "elixir",
            "sandbox": {
                "enabled": True,
                "image": "elixir:1.17",
                "setup": "mix deps.get",
                "test_command": "mix test {test}",
            },
        }
    )
    configured, _ = sandbox_settings(Settings(), explicit)
    assert configured is not None
    assert configured.test_command == "mix test {test}"


def test_email_needs_host_and_recipients() -> None:
    assert make_email(Settings()) is None
    assert make_email(Settings(smtp_host="smtp.example.com")) is None
    email = make_email(
        Settings(
            smtp_host="smtp.example.com",
            smtp_to="a@x.org",
            smtp_username="me@x.org",
            smtp_password=SecretStr("p"),
        )
    )
    assert email is not None
    assert email.recipients == ["a@x.org"]
