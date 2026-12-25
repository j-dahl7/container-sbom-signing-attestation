from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "scripts" / "verify-image.sh"
IMAGE = "ghcr.io/example/supply-chain@sha256:" + "a" * 64
REPOSITORY = "example/supply-chain"
BASH = os.environ.get("BASH_BIN") or shutil.which("bash") or "bash"
WSL_BASH = os.name == "nt" and subprocess.run(
    [BASH, "-lc", "test -d /mnt/c"], check=False
).returncode == 0


def bash_path(path: Path) -> str:
    value = path.resolve().as_posix()
    if len(value) >= 3 and value[1:3] == ":/":
        prefix = "/mnt/" if WSL_BASH else "/"
        return f"{prefix}{value[0].lower()}{value[2:]}"
    return value


class SupplyChainContractTests(unittest.TestCase):
    def run_verifier(self, failure: str = "") -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            log = temporary / "cosign.log"
            cosign = temporary / "cosign"
            cosign.write_bytes(
                textwrap.dedent(
                    r"""#!/usr/bin/env bash
                    set -eu
                    printf '%s\\n' "$*" >> "$COSIGN_LOG"
                    evidence=none
                    case "$*" in
                      verify\ *) evidence=signature ;;
                      verify-attestation\ *--type\ spdxjson*) evidence=sbom ;;
                      verify-attestation\ *--type\ https://sigstore.dev/cosign/sign/v1*) evidence=signature_type ;;
                      verify-attestation\ *--type\ slsaprovenance*|verify-attestation\ *--type\ https://slsa.dev/provenance/v1*) evidence=provenance ;;
                    esac
                    if [[ "$COSIGN_FAILURE" == "$evidence" ]]; then
                      exit 1
                    fi
                    if [[ "$COSIGN_FAILURE" == "${evidence}_once" ]]; then
                      marker="${COSIGN_LOG}.${evidence}.failed"
                      if [[ ! -f "$marker" ]]; then
                        : > "$marker"
                        exit 1
                      fi
                    fi
                    exit 0
                    """
                ).encode("utf-8"),
            )
            cosign.chmod(0o755)
            command = " ".join(
                [
                    f"COSIGN_BIN={shlex.quote(bash_path(cosign))}",
                    f"COSIGN_LOG={shlex.quote(bash_path(log))}",
                    f"COSIGN_FAILURE={shlex.quote(failure)}",
                    "VERIFY_RETRY_DELAY_SECONDS=0",
                    shlex.quote(bash_path(VERIFY)),
                    shlex.quote(IMAGE),
                    shlex.quote(REPOSITORY),
                ]
            )
            result = subprocess.run(
                [BASH, "-lc", command],
                text=True,
                capture_output=True,
                check=False,
            )
            result.cosign_log = log.read_text(encoding="utf-8") if log.exists() else ""  # type: ignore[attr-defined]
            return result

    def test_verification_requires_exact_repository_workflow_identity(self) -> None:
        result = self.run_verifier()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = result.cosign_log  # type: ignore[attr-defined]
        self.assertIn(r"example/supply-chain/\.github/workflows/supply-chain", log)
        self.assertIn("heads/main|tags/v", log)
        self.assertNotIn("github.com/.*", log)
        self.assertIn("--type spdxjson", log)
        self.assertRegex(log, r"--type (slsaprovenance|https://slsa.dev/provenance/v1)")

    def test_missing_signature_fails_closed(self) -> None:
        result = self.run_verifier("signature")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.cosign_log.count("verify "), 5)  # type: ignore[attr-defined]

    def test_attestation_alone_is_not_accepted_as_the_signature(self) -> None:
        # Cosign before v3.1.6 answers `verify` with success for an image that
        # carries only an attestation from the same signer (GHSA-8984-84r5-8mvx).
        result = self.run_verifier("signature_type")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.cosign_log.count("--type https://sigstore.dev/cosign/sign/v1"), 5)  # type: ignore[attr-defined]

    #: First release whose `cosign verify` rejects attestations (GHSA-8984-84r5-8mvx).
    MINIMUM_COSIGN_VERSION = (3, 1, 6)

    def test_workflow_cosign_release_checks_the_signature_type(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "supply-chain.yml").read_text(encoding="utf-8")
        release = re.search(r"(?m)^ +cosign-release: v(\d+)\.(\d+)\.(\d+)$", workflow)
        self.assertIsNotNone(release, "the workflow must select an exact Cosign release")
        self.assertGreaterEqual(tuple(map(int, release.groups())), self.MINIMUM_COSIGN_VERSION)

    #: First installer release whose bootstrap Cosign (v3.1.4) rejects a public
    #: key in place of the certificate in a legacy bundle (GHSA-fx35-mq7g-6g98).
    MINIMUM_COSIGN_INSTALLER_VERSION = (4, 1, 3)

    def test_cosign_installer_bootstrap_checks_the_release_signature(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "supply-chain.yml").read_text(encoding="utf-8")
        installer = re.search(
            r"(?m)^ +uses: sigstore/cosign-installer@[0-9a-f]{40} # v(\d+)\.(\d+)\.(\d+)$", workflow
        )
        self.assertIsNotNone(installer, "the installer pin must name its exact release")
        self.assertGreaterEqual(
            tuple(map(int, installer.groups())), self.MINIMUM_COSIGN_INSTALLER_VERSION
        )

    def test_workflow_pins_the_installed_cosign_binary_by_checksum(self) -> None:
        # The installer pins only its own bootstrap Cosign by checksum. It
        # accepts any other release on a signature check, so the workflow pins
        # the binary that signs.
        workflow = (ROOT / ".github" / "workflows" / "supply-chain.yml").read_text(encoding="utf-8")
        publish = workflow.split("\n  publish:\n", 1)[1]
        release = re.search(r"(?m)^ +cosign-release: (v\d+\.\d+\.\d+)$", publish)
        self.assertIsNotNone(release, "the workflow must select an exact Cosign release")

        # The step names its release, so a new cosign-release cannot keep the
        # old checksum unnoticed. Nothing runs between the install and the check.
        pin = f"Require the pinned Cosign {release.group(1)} binary"
        names = re.findall(r"(?m)^      - name: (.+)$", publish)
        self.assertIn(pin, names, "no checksum step for the selected Cosign release")
        self.assertEqual(names.index(pin), names.index("Install Cosign") + 1)

        step = publish.split(f"      - name: {pin}\n", 1)[1].split("\n      - name: ", 1)[0]
        block = textwrap.dedent(step.split("        run: |\n", 1)[1])
        digests = re.findall(r"\b[0-9a-f]{64}\b", block)
        self.assertEqual(len(digests), 1, "the step must pin exactly one SHA-256")

        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            other = b"#!/bin/sh\n# Not the pinned release.\n"
            cosign = temporary / "cosign"
            cosign.write_bytes(other)
            cosign.chmod(0o755)
            on_path = f'PATH={shlex.quote(bash_path(temporary))}:"$PATH"\n'
            cases = {
                "pinned binary": (on_path + block.replace(digests[0], hashlib.sha256(other).hexdigest()), True),
                "other binary": (on_path + block, False),
                "no binary": ("command() { return 1; }\n" + block, False),
            }
            for case, (script, accepted) in cases.items():
                with self.subTest(case=case):
                    result = subprocess.run(
                        [BASH, "-c", script], text=True, capture_output=True, check=False, timeout=10,
                    )
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)

    def test_missing_sbom_fails_closed(self) -> None:
        result = self.run_verifier("sbom")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.cosign_log.count("--type spdxjson"), 5)  # type: ignore[attr-defined]

    def test_missing_provenance_fails_closed(self) -> None:
        result = self.run_verifier("provenance")
        self.assertEqual(result.returncode, 1)
        # Each bounded attempt checks both accepted provenance predicate types.
        self.assertEqual(result.cosign_log.count("--type slsaprovenance"), 5)  # type: ignore[attr-defined]
        self.assertEqual(result.cosign_log.count("--type https://slsa.dev/provenance/v1"), 5)  # type: ignore[attr-defined]

    def test_transient_registry_visibility_is_retried(self) -> None:
        result = self.run_verifier("signature_once")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.cosign_log.count("verify "), 2)  # type: ignore[attr-defined]
        self.assertIn("attempt 1/5 failed", result.stderr)

    def test_registry_retry_policy_is_bounded(self) -> None:
        verifier = VERIFY.read_text(encoding="utf-8")
        self.assertIn("readonly MAX_VERIFY_ATTEMPTS=5", verifier)
        self.assertIn("readonly MAX_RETRY_DELAY_SECONDS=30", verifier)
        self.assertIn("delay_seconds > MAX_RETRY_DELAY_SECONDS", verifier)

    def test_incomplete_digest_is_rejected_before_cosign(self) -> None:
        result = subprocess.run(
            [BASH, bash_path(VERIFY), "ghcr.io/example/image@sha256:abc", REPOSITORY],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)

    def test_workflow_has_read_only_default_and_ref_gated_publish(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "supply-chain.yml").read_text(encoding="utf-8")
        self.assertRegex(workflow, r"(?m)^permissions:\n  contents: read$")
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn("startsWith(github.ref, 'refs/tags/v')", workflow)
        self.assertNotIn("github.event_name != 'pull_request'", workflow)

    def test_release_tags_follow_all_digest_checks(self) -> None:
        workflow = (ROOT / ".github/workflows/supply-chain.yml").read_text(encoding="utf-8")
        publish = workflow.split("\n  publish:\n", 1)[1]
        before, promote = publish.split("      - name: Promote verified digest", 1)
        self.assertIn("push-by-digest=true", before)
        self.assertNotIn("steps.meta.outputs.tags", before)
        self.assertNotIn("imagetools create", before)
        self.assertNotIn("continue-on-error: true", publish)
        self.assertNotIn("if: always()", promote)
        self.assertIn("steps.meta.outputs.tags", promote)
        self.assertIn("imagetools create", promote)
        self.assertIn("steps.build.outputs.digest", promote)
        stages = ["push-by-digest=true", "Fail on critical published-image", "cosign sign",
                  "cosign attest", "actions/attest-build-provenance", "scripts/verify-image.sh"]
        self.assertEqual([before.index(x) for x in stages], sorted(before.index(x) for x in stages))
        self.assertIn("--platform linux/amd64", (ROOT / "scripts/local-build.sh").read_text())

    def test_promotion_rejects_stale_ref_and_wrong_digest_offline(self) -> None:
        workflow = (ROOT / ".github/workflows/supply-chain.yml").read_text(encoding="utf-8")
        self.assertIn("github.run_attempt == 1", workflow)
        self.assertIn("group: supply-chain-publish", workflow)
        block = textwrap.dedent(workflow.split("      - name: Promote verified digest", 1)[1]
                                .split("        run: |\n", 1)[1])
        # All transport commands are local functions, including the tag write.
        script = r"""
python3() { "$PYTHON_BIN" "$@"; }
REGISTRY=ghcr.io
IMAGE_NAME=example/synthetic
RELEASE_TAGS=$'ghcr.io/example/synthetic:v1\nghcr.io/example/synthetic:main'
DIGEST=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
GITHUB_REF=refs/tags/v1
git() {
  case "$1" in
    ls-remote)
      [[ "$CASE" != missing ]] || return 2
      printf 'tag\t%s\ncommit\t%s^{}\n' "$GITHUB_REF" "$GITHUB_REF" ;;
    rev-parse) if [[ "$CASE" == stale ]]; then echo older; else echo commit; fi ;;
    *) return 2 ;;
  esac
}
docker() {
  case "$3" in
    create) echo promoted ;;
    inspect)
      echo checked >&2
      if [[ "$4" == *:main && "$CASE" == wrong ]]; then
        echo '{"digest":"wrong"}'
      else
        printf '{"digest":"%s"}\n' "$DIGEST"
      fi ;;
    *) return 2 ;;
  esac
}
"""
        for case in ("ok", "stale", "missing", "wrong"):
            with self.subTest(case=case):
                result = subprocess.run(
                    [BASH, "-c", script + block], env=dict(
                        os.environ, CASE=case,
                        PYTHON_BIN="python3" if WSL_BASH else bash_path(Path(sys.executable)),
                    ),
                    text=True, capture_output=True, check=False, timeout=10,
                )
                self.assertEqual(result.returncode == 0, case == "ok", result.stderr)
                self.assertEqual("promoted" in result.stdout, case in ("ok", "wrong"))
                self.assertEqual(result.stderr.count("checked"), 2 if case in ("ok", "wrong") else 0)

    def test_provenance_step_stays_within_documented_write_permissions(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "supply-chain.yml").read_text(encoding="utf-8")
        publish = re.search(r"(?ms)^  publish:\n(.*?)(?=^  \S|\Z)", workflow)
        self.assertIsNotNone(publish, "publish job not found")

        # The README promises that the publication job alone holds write
        # permissions, and names exactly these three.
        write_permission = r"(?m)^ +([a-z-]+): write$"
        self.assertEqual(
            sorted(re.findall(write_permission, publish.group(1))),
            ["attestations", "id-token", "packages"],
        )
        self.assertEqual(
            len(re.findall(write_permission, workflow)),
            3,
            "a write permission exists outside the publish job",
        )

        # actions/attest-build-provenance 3.1 and later also create an artifact
        # metadata storage record after a registry push when the repository
        # owner is an organization. That call needs artifact-metadata: write,
        # which is not in the list above, so the record must stay off until
        # both are changed together.
        provenance = re.search(
            r"(?ms)^      - name: Attach signed SLSA provenance\n(.*?)(?=^      - name: |\Z)",
            publish.group(1),
        )
        self.assertIsNotNone(provenance, "provenance step not found")
        self.assertRegex(provenance.group(1), r"(?m)^ +push-to-registry: true$")
        self.assertRegex(provenance.group(1), r"(?m)^ +create-storage-record: false$")

    def test_all_action_and_base_image_refs_are_immutable(self) -> None:
        result = subprocess.run(
            [BASH, bash_path(ROOT / "scripts" / "check-pinned-refs.sh")],
            env=dict(os.environ, PYTHON_BIN="python3" if WSL_BASH else bash_path(Path(sys.executable))),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"(?m)^FROM .*@sha256:[0-9a-f]{64}", dockerfile)), 2)

    #: This is the most recent reviewed security baseline. A Docker-only
    #: Dependabot patch may move the builder above it, but neither the module's
    #: minimum nor the builder may move below it in a coordinated downgrade.
    MINIMUM_GO_VERSION = (1, 26, 12)

    def test_builder_uses_reviewed_fixed_go_toolchain(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        go_mod = (ROOT / "app" / "go.mod").read_text(encoding="utf-8")

        image = re.search(
            r"(?m)^FROM golang:(\d+\.\d+\.\d+)-alpine@sha256:[0-9a-f]{64}", dockerfile
        )
        self.assertIsNotNone(
            image, "builder image must pin an exact golang patch release by digest"
        )
        declared = re.search(r"(?m)^go (\d+\.\d+\.\d+)$", go_mod)
        self.assertIsNotNone(declared, "go.mod must declare an exact patch release")

        image_version = tuple(int(part) for part in image.group(1).split("."))
        module_version = tuple(int(part) for part in declared.group(1).split("."))

        # The go directive is a minimum required Go version, not a request for
        # byte-for-byte equality with the build image. Allowing a newer builder
        # lets Docker Dependabot land a security patch without requiring an
        # unrelated gomod-ecosystem update in the same pull request.
        self.assertGreaterEqual(
            image_version,
            module_version,
            "builder toolchain must satisfy the minimum version in go.mod",
        )
        self.assertGreaterEqual(
            image_version,
            self.MINIMUM_GO_VERSION,
            "Go toolchain is below the reviewed security floor",
        )
        self.assertGreaterEqual(
            module_version,
            self.MINIMUM_GO_VERSION,
            "go.mod minimum is below the reviewed security floor",
        )

    def test_shell_scripts_are_lf_normalized_for_windows_checkouts(self) -> None:
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertRegex(attributes, r"(?m)^\*\.sh text eol=lf$")
        for script in sorted(ROOT.rglob("*.sh")):
            with self.subTest(script=script.relative_to(ROOT)):
                self.assertNotIn(b"\r\n", script.read_bytes())

    def test_local_build_fails_closed_on_scanning_and_health(self) -> None:
        local_build = (ROOT / "scripts" / "local-build.sh").read_text(encoding="utf-8")
        self.assertIn("trivy image", local_build)
        self.assertIn("--exit-code 1", local_build)
        self.assertIn("curl --fail", local_build)
        self.assertIn("--connect-timeout 1 --max-time 3", local_build)
        self.assertNotIn("Trivy not installed", local_build)


if __name__ == "__main__":
    unittest.main()
