# Secret scanning

This repository uses Gitleaks (v8.28.0, pinned with a SHA-256 checksum) in
`.github/workflows/secret-scan.yml`. The workflow runs on every pull request and
on pushes to `main`. It needs no application, database or production secrets.

Findings are always redacted (`--redact`), so secret values never appear in the
workflow log. If the scan finds a leak it exits non-zero and the job fails.

## Run locally

Install Gitleaks v8.28.0 from the official release page, or verify the download
with the checksum published in the release:

- Linux: `gitleaks_8.28.0_linux_x64.tar.gz`
  SHA-256 `a65b5253807a68ac0cafa4414031fd740aeb55f54fb7e55f386acb52e6a840eb`
- Windows: `gitleaks_8.28.0_windows_x64.zip`
  SHA-256 `da6458e8864af553807de1c46a7a8eac0880bd6b99ba56288e87e86a45af884f`

Then scan Git history and the working tree from the repository root:

```bash
# Full Git history, redacted output, non-zero exit on findings
gitleaks git --redact --no-banner --exit-code 1 --log-opts="--all" .

# Current working tree (tracked and unignored files), redacted
gitleaks dir --redact --no-banner --exit-code 1 .
```

Notes:

- Do not remove `--redact` when you copy a command into an issue, ticket or chat.
- The scan is read-only: it does not modify files or rewrite Git history.
- If a secret was ever committed, rotate it first. Removing it from the working
  tree is not enough; treat the old value as compromised.
- `.env.example` files are allowed and contain placeholders only.
