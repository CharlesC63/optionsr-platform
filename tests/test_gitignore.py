"""Test that the .gitignore patterns added in the Step 0 foundation fix
actually cause git to ignore the intended secret/credential/artifact files.

Strategy: use ``git check-ignore --quiet <path>`` in a subprocess call
from the repo root. Exit code 0 = ignored, 1 = not ignored.
For diagnostics we also have a verbose helper.

Note on negation patterns (e.g. ``!test_fixtures/.gitkeep``):
  - ``git check-ignore --quiet`` returns exit 1 for negated paths (correctly
    reports "not ignored").
  - ``git check-ignore --verbose`` returns exit 0 even for negation matches
    (it reports ANY matching rule). Always use ``--quiet`` for the boolean.

All tests are offline — no network access required.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _is_ignored(path: str) -> bool:
    """Return True if git considers *path* (relative to repo root) ignored.

    Uses ``git check-ignore --quiet`` — exit 0 means ignored, exit 1 means
    not ignored. This correctly handles negation rules (negated paths get
    exit 1, i.e. NOT ignored, which is the desired behaviour).
    """
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", path],
        cwd=REPO_ROOT,
        capture_output=True,
    )
    return result.returncode == 0


def _ignored_by(path: str) -> str:
    """Return the rule string that matches *path* (for diagnostics only).

    Note: ``--verbose`` returns exit 0 for ANY matching rule including
    negations. Do NOT use this for the boolean check.
    """
    result = subprocess.run(
        ["git", "check-ignore", "--verbose", path],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


# ---------------------------------------------------------------------------
# Secrets and credentials section (new in Step 0 working-tree change)
# ---------------------------------------------------------------------------


class TestSecretsPatterns:
    """Verify that *.pem and related credential globs are ignored."""

    def test_pem_extension(self):
        assert _is_ignored("some_cert.pem"), f"*.pem not ignored — {_ignored_by('some_cert.pem')!r}"

    def test_OptionsUltra_pem_literal(self):
        """Explicit literal entry for the IB gateway cert."""
        assert _is_ignored("OptionsUltra.pem"), (
            f"OptionsUltra.pem not ignored — {_ignored_by('OptionsUltra.pem')!r}"
        )

    def test_key_extension(self):
        assert _is_ignored("private.key"), f"*.key not ignored — {_ignored_by('private.key')!r}"

    def test_crt_extension(self):
        assert _is_ignored("server.crt"), f"*.crt not ignored — {_ignored_by('server.crt')!r}"

    def test_p12_extension(self):
        assert _is_ignored("keystore.p12"), f"*.p12 not ignored — {_ignored_by('keystore.p12')!r}"

    def test_pfx_extension(self):
        assert _is_ignored("cert.pfx"), f"*.pfx not ignored — {_ignored_by('cert.pfx')!r}"

    def test_secrets_yaml(self):
        assert _is_ignored("secrets.yaml"), (
            f"secrets.yaml not ignored — {_ignored_by('secrets.yaml')!r}"
        )

    def test_secrets_yml(self):
        assert _is_ignored("secrets.yml"), (
            f"secrets.yml not ignored — {_ignored_by('secrets.yml')!r}"
        )

    def test_secrets_json(self):
        assert _is_ignored("secrets.json"), (
            f"secrets.json not ignored — {_ignored_by('secrets.json')!r}"
        )

    def test_envrc_local(self):
        assert _is_ignored(".envrc.local"), (
            f".envrc.local not ignored — {_ignored_by('.envrc.local')!r}"
        )

    def test_credentials_json(self):
        assert _is_ignored("credentials.json"), (
            f"credentials.json not ignored — {_ignored_by('credentials.json')!r}"
        )

    def test_aws_credentials_literal(self):
        assert _is_ignored("aws-credentials"), (
            f"aws-credentials not ignored — {_ignored_by('aws-credentials')!r}"
        )

    def test_aws_directory(self):
        """The .aws/ directory glob must cover files inside it."""
        assert _is_ignored(".aws/credentials"), (
            f".aws/credentials not ignored — {_ignored_by('.aws/credentials')!r}"
        )

    def test_pem_in_subdirectory(self):
        """Glob must match *.pem in subdirectories too."""
        assert _is_ignored("infra/certs/server.pem"), (
            f"*.pem in subdir not ignored — {_ignored_by('infra/certs/server.pem')!r}"
        )

    def test_key_in_subdirectory(self):
        assert _is_ignored("configs/tls/ca.key"), (
            f"*.key in subdir not ignored — {_ignored_by('configs/tls/ca.key')!r}"
        )


# ---------------------------------------------------------------------------
# OptionsR additions — Terraform section
# ---------------------------------------------------------------------------


class TestTerraformPatterns:
    """Verify Terraform state files and lock files are ignored."""

    def test_tfstate(self):
        assert _is_ignored("terraform.tfstate"), (
            f"*.tfstate not ignored — {_ignored_by('terraform.tfstate')!r}"
        )

    def test_tfstate_backup(self):
        assert _is_ignored("terraform.tfstate.backup"), (
            f"*.tfstate.* not ignored — {_ignored_by('terraform.tfstate.backup')!r}"
        )

    def test_terraform_dir(self):
        assert _is_ignored(".terraform/plugins/something"), (
            f".terraform/ not ignored — {_ignored_by('.terraform/plugins/something')!r}"
        )

    def test_terraform_lock_hcl(self):
        assert _is_ignored(".terraform.lock.hcl"), (
            f".terraform.lock.hcl not ignored — {_ignored_by('.terraform.lock.hcl')!r}"
        )

    def test_crash_log(self):
        assert _is_ignored("crash.log"), f"crash.log not ignored — {_ignored_by('crash.log')!r}"

    def test_crash_timestamped_log(self):
        assert _is_ignored("crash.2024-01-01.log"), (
            f"crash.*.log not ignored — {_ignored_by('crash.2024-01-01.log')!r}"
        )

    def test_override_tf(self):
        assert _is_ignored("override.tf"), (
            f"override.tf not ignored — {_ignored_by('override.tf')!r}"
        )

    def test_suffix_override_tf(self):
        assert _is_ignored("prod_override.tf"), (
            f"*_override.tf not ignored — {_ignored_by('prod_override.tf')!r}"
        )

    def test_terraformrc(self):
        assert _is_ignored(".terraformrc"), (
            f".terraformrc not ignored — {_ignored_by('.terraformrc')!r}"
        )

    def test_terraform_rc(self):
        assert _is_ignored("terraform.rc"), (
            f"terraform.rc not ignored — {_ignored_by('terraform.rc')!r}"
        )


# ---------------------------------------------------------------------------
# OptionsR local state section
# ---------------------------------------------------------------------------


class TestOptionsRLocalPatterns:
    """Verify local state directories and runtime artifacts are ignored."""

    def test_optionsr_local_dir(self):
        assert _is_ignored(".optionsr_local/something"), (
            f".optionsr_local/ not ignored — {_ignored_by('.optionsr_local/something')!r}"
        )

    def test_test_fixtures_csv(self):
        assert _is_ignored("test_fixtures/foo.csv"), (
            f"test_fixtures/*.csv not ignored — {_ignored_by('test_fixtures/foo.csv')!r}"
        )

    def test_test_fixtures_gitkeep_not_ignored(self):
        """The ``!test_fixtures/.gitkeep`` negation must keep .gitkeep tracked.

        Uses ``--quiet`` which returns exit 1 for negated paths (not ignored),
        not ``--verbose`` (which exits 0 for any matching rule including negations).
        """
        assert not _is_ignored("test_fixtures/.gitkeep"), (
            "test_fixtures/.gitkeep should NOT be ignored (negation rule !test_fixtures/.gitkeep), "
            f"but git check-ignore --quiet says it IS ignored. "
            f"Verbose rule: {_ignored_by('test_fixtures/.gitkeep')!r}"
        )

    def test_parity_status_json(self):
        assert _is_ignored(".parity_status.json"), (
            f".parity_status.json not ignored — {_ignored_by('.parity_status.json')!r}"
        )


# ---------------------------------------------------------------------------
# macOS and editor patterns
# ---------------------------------------------------------------------------


class TestMacOsEditorPatterns:
    """Verify macOS and editor artifacts are ignored."""

    def test_ds_store(self):
        assert _is_ignored(".DS_Store"), f".DS_Store not ignored — {_ignored_by('.DS_Store')!r}"

    def test_apple_double(self):
        assert _is_ignored(".AppleDouble"), (
            f".AppleDouble not ignored — {_ignored_by('.AppleDouble')!r}"
        )

    def test_ls_override(self):
        assert _is_ignored(".LSOverride"), (
            f".LSOverride not ignored — {_ignored_by('.LSOverride')!r}"
        )

    def test_vscode_dir(self):
        assert _is_ignored(".vscode/settings.json"), (
            f".vscode/ not ignored — {_ignored_by('.vscode/settings.json')!r}"
        )

    def test_idea_dir(self):
        assert _is_ignored(".idea/workspace.xml"), (
            f".idea/ not ignored — {_ignored_by('.idea/workspace.xml')!r}"
        )


# ---------------------------------------------------------------------------
# Next.js patterns
# ---------------------------------------------------------------------------


class TestNextjsPatterns:
    """Verify cockpit UI Next.js build artifacts are ignored."""

    def test_next_build_dir(self):
        assert _is_ignored("services/cockpit_ui/.next/server.js"), (
            f"services/cockpit_ui/.next/ not ignored — "
            f"{_ignored_by('services/cockpit_ui/.next/server.js')!r}"
        )

    def test_node_modules(self):
        assert _is_ignored("services/cockpit_ui/node_modules/react/index.js"), (
            f"services/cockpit_ui/node_modules/ not ignored — "
            f"{_ignored_by('services/cockpit_ui/node_modules/react/index.js')!r}"
        )


# ---------------------------------------------------------------------------
# Regression: /lib/ anchoring fix
# ---------------------------------------------------------------------------


class TestLibAnchoringFix:
    """The diff changed ``lib/`` to ``/lib/`` to anchor to repo root only.

    The root-level lib/ should be ignored.
    A nested ``some/lib/foo`` should NOT be ignored by the /lib/ pattern
    (anchoring prevents the old bare ``lib/`` from matching deeply nested paths).
    """

    def test_root_lib_dir_still_ignored(self):
        """Root-level lib/ is still ignored (anchored pattern)."""
        assert _is_ignored("lib/something"), (
            f"/lib/ (root) not ignored — {_ignored_by('lib/something')!r}"
        )

    def test_nested_lib_not_over_ignored(self):
        """A nested lib/ path (e.g. some/lib/foo) should NOT be ignored by
        the /lib/ anchor — anchoring prevents the old ``lib/`` from matching
        deeply nested paths."""
        assert not _is_ignored("some/lib/foo"), (
            "some/lib/foo unexpectedly ignored — /lib/ anchor regression. "
            f"Rule: {_ignored_by('some/lib/foo')!r}"
        )


# ---------------------------------------------------------------------------
# Integration: create real temp files and verify end-to-end
# ---------------------------------------------------------------------------


class TestGitCheckIgnoreWithRealFiles:
    """Create real temp files in the repo tree and call git check-ignore,
    ensuring the end-to-end flow works (not just hypothetical paths)."""

    def test_pem_real_file(self):
        """Write a real .pem file inside the repo and confirm it's ignored."""
        test_dir = REPO_ROOT / ".tmp_gitignore_test"
        test_dir.mkdir(exist_ok=True)
        pem_file = test_dir / "test.pem"
        pem_file.write_text("-----BEGIN CERTIFICATE-----\nfake\n-----END CERTIFICATE-----\n")
        try:
            rel = str(pem_file.relative_to(REPO_ROOT))
            assert _is_ignored(rel), f"Real .pem file not ignored — {_ignored_by(rel)!r}"
        finally:
            pem_file.unlink(missing_ok=True)
            test_dir.rmdir()

    def test_secrets_yaml_real_file(self):
        """Write a real secrets.yaml and confirm it's ignored."""
        test_dir = REPO_ROOT / ".tmp_gitignore_test"
        test_dir.mkdir(exist_ok=True)
        secret_file = test_dir / "secrets.yaml"
        secret_file.write_text("api_key: super_secret\n")
        try:
            rel = str(secret_file.relative_to(REPO_ROOT))
            assert _is_ignored(rel), f"Real secrets.yaml not ignored — {_ignored_by(rel)!r}"
        finally:
            secret_file.unlink(missing_ok=True)
            test_dir.rmdir()
