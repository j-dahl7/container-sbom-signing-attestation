<p align="center">
  <a href="https://nineliveszerotrust.com/"><img src="https://raw.githubusercontent.com/j-dahl7/j-dahl7/7f740e91fb563554111dc37f13e59f8d0e969581/assets/nine-lives-banner.png" width="100%" alt="Nine Lives, Zero Trust — Curiosity Verified." /></a>
</p>

# Container SBOM, Signing, and Attestation Lab

This is the companion lab for [Secure Your Container Supply Chain: SBOM,
Signing & Attestation with GitHub Actions](https://nineliveszerotrust.com/blog/container-sbom-signing-attestation/).
It builds a small non-root, distroless Go image and demonstrates a consumer
policy that requires three independently checkable artifacts:

1. a keyless Cosign image signature;
2. a signed SPDX SBOM attestation; and
3. signed SLSA build provenance.

All GitHub Actions and Docker base images are pinned to immutable digests or
commit SHAs. Dependabot opens reviewed update proposals instead of silently
following mutable tags.

## Trust and publication boundaries

- The workflow defaults to `contents: read`.
- Pull requests can test, build, and scan, but receive no package, OIDC, or
  attestation write permission.
- Publication is allowed only from `refs/heads/main` or a `v*` tag. A manual
  dispatch from any other ref is intentionally validation-only. Only the
  first attempt can publish. Use a fresh run for a reviewed retry.
- The publication job alone receives `packages: write`, `id-token: write`, and
  `attestations: write`. It does not receive `artifact-metadata: write`, so the
  provenance step sets `create-storage-record: false` and requests no artifact
  metadata storage record.
- Verification is bound to this repository's exact
  `.github/workflows/supply-chain.yml` identity and to `main` or `v*` tags.
  A signature from some other GitHub workflow is not accepted.
- Missing signature, SBOM, or provenance is a failure, not a warning.

The local build and CI target Linux amd64. Other hosts need compatible
emulation. Both image scans block fixable critical findings. The first checks
a separate local build. The second checks the exact registry digest. Failed
validation, signing or verification leaves release tags untouched, though an
untagged candidate can remain available by digest. Updating several tags is
not atomic and consumers should verify the selected digest themselves.
Publication jobs queue together. The workflow compares the checked-out
commit to the exact remote ref immediately before promotion, then reads
back every promoted digest. A mismatch requires operator review. These
checks cannot prevent concurrent external writes, enforce ordering across
different version tags, or undo a partial promotion.

## Repository layout

```text
app/                         Demo Go service and tests
Dockerfile                   Digest-pinned multi-stage build
scripts/check-pinned-refs.sh Immutable-reference policy
scripts/local-build.sh       Optional local build helper
scripts/verify-image.sh      Fail-closed consumer verification
tests/                       Offline security contract tests
.github/workflows/           Read-only validation and ref-gated publication
```

## Validate locally

Python 3, Bash, Go 1.26.12+, and Docker are required. Trivy 0.74.0+ and Syft 1.52.0+ are required
for the full local supply-chain exercise.

```bash
bash scripts/check-pinned-refs.sh
python3 -m unittest discover -s tests -v
(cd app && go test ./...)
bash scripts/local-build.sh
```

The Docker build also runs the Go tests, so a failing application test cannot
produce a release image.

The runtime now uses a digest-pinned Debian 13 distroless image. Debian 12's
distribution LTS does not mean its distroless image keeps receiving rebuilds.
Scanner versions are pinned independently of action SHAs; an immutable action
can otherwise keep installing an old scanner. With Git Bash on Windows, set
`PYTHON_BIN` to the actual Python executable if `python3` is only a Store alias.

## Verify a published image

Install Cosign **v3.1.7**, the version that the workflow selects, then pass both
the immutable image reference and the expected GitHub repository. This pin was
set on December 22, 2026 and checked only offline; the recorded publications up
to then used v3.0.6. Compatibility with other Cosign versions is not claimed.
Do not use a v3 release before v3.1.6: its `cosign verify` can accept an
attestation as the image signature ([advisory](https://github.com/sigstore/cosign/security/advisories/GHSA-8984-84r5-8mvx)). A legacy-format flag
alone is not evidence that every signature and attestation format will verify.

```bash
bash scripts/verify-image.sh \
  ghcr.io/OWNER/REPOSITORY@sha256:FULL_64_CHARACTER_DIGEST \
  OWNER/REPOSITORY
```

The repository argument is security policy, not display metadata. Use the
repository that owns this workflow; do not replace it with a wildcard. The
script exits nonzero unless the signature, SPDX SBOM, and one accepted SLSA
provenance predicate each match the expected repository and workflow path
on an allowed ref. The verifier checks the ref pattern independently for each
artifact. It does not compare their exact refs, commits or run IDs.
Because registry evidence can appear moments after its image manifest, each
read-only verification is retried up to five times with bounded exponential
backoff. Persistently missing or invalid evidence still fails closed.

Validation status, November 13, 2026: offline checks only for the current
action pins. GitHub removed Node 20 from its Actions runners on September 23,
2026, so the Docker build and metadata actions and
`actions/attest-build-provenance` were moved to releases that declare Node 24,
together with minor updates of the login and Buildx actions. The
immutable-reference guard and the contract tests pass with these pins.
Pull-request CI builds and scans the image with the new Buildx and build
actions, but publication, signing, attestation, and this verification run only
on `main` or a `v*` tag, so they had not run with the new pins when the change
was prepared. The Cosign v3.0.6 baseline in use at that time was recorded with the
earlier pins. The latest `Supply Chain Security` run on `main` shows the
current result.

## Pipeline

```text
pull request / main / v* tag
            |
            v
  immutable-ref guard + tests
            |
            v
  local build + config/image scans
            |
            +---- PR or untrusted manual ref: stop
            |
            v
  main or v* only: publish by digest
            |
            v
  sign + attach SPDX SBOM + attach provenance
            |
            v
  verify all three against the workflow policy
            |
            v
  promote the verified digest to release tags
```

The example is intentionally opinionated: a successful build alone is not
evidence that an image is trusted. Consumers should deploy by digest only after
the verification policy passes.

## Rotation and updates

Review Dependabot proposals for Action SHAs, Docker digests, and Go modules.
The `check-pinned-refs.sh` guard blocks mutable replacements such as
`actions/checkout@v4` or `FROM image:tag`. Digest pinning preserves reviewable
inputs; it does not remove the need to apply security updates promptly.
The `go` directive records the oldest supported toolchain. The digest-pinned
Docker builder may be newer, allowing an independent Docker Dependabot security
update as long as it remains at or above both that module minimum and the
reviewed Go 1.26.12 security baseline. This keeps the existing supported 1.26
series while incorporating its security and maintenance updates, rather than
requiring a new major toolchain for this fix.

The Cosign binary that signs is checked twice. `cosign-installer` v4.1.4
verifies the signature of the selected release with its bootstrap Cosign
v3.1.5. The next step then requires the SHA-256 of `cosign-linux-amd64` from
the `cosign_checksums.txt` of that release. Installer v4.1.2, used before, ran
bootstrap Cosign v3.0.6, whose `verify-blob` can accept a legacy bundle that
carries its own public key
([advisory](https://github.com/sigstore/cosign/security/advisories/GHSA-fx35-mq7g-6g98)).
Dependabot updates neither `cosign-release` nor the checksum. Change both, and
the name of the checksum step, in one commit. The installer pin and the
checksum step were added on December 24, 2026 and checked offline only,
because publication runs only on `main` or a `v*` tag.

## License

MIT. Use the lab for demos and education. See [LICENSE](LICENSE).
