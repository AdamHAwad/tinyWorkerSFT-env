# Releasing the desktop interface

Use one tag and one GitHub release per interface version. A name such as `interface-v0.1.0` keeps app versions separate from changes to the environment. Keep the filenames stable so the [latest download links](HANDOFF.md) work. Older releases remain available under their tags.

## Prepare a candidate

1. Start with a clean, reviewed environment revision. Set `VERSION` in `workbench/__init__.py`. Document user-facing changes, platform limitations and any migration steps. A patch changes the version even if only one archive needs a fix.
2. Follow [the local test and build instructions](INTEGRATION.md). Use reviewed, pinned dependencies. Check the source and license notices before any runtime change. Never package a developer profile, private key, local configuration or a whole checkout.
3. Run both Mac release tests and record which machines ran the offline check. Record static-only checks separately. Validate any live integrations only with permission. A test fixture cannot establish a working account.
4. From `interface/`, run `../.venv/bin/python -I -B portable/release.py`. It audits all six archives, compares the bundled app and documentation with the current source, and stages six packages plus `release.json` and `SHA256SUMS` in a new versioned folder. It performs no network requests. Keep old candidates outside that folder when rebuilding.
5. Review the proposed diff before pushing. Check the branch and remote and confirm the reviewed commit contains only intended public files. Only source belongs in Git. Keep credentials, local profiles, build caches and generated archives out of commits.

## Publish and verify

- Create an annotated tag at the reviewed public revision and verify it points to that revision. Draft the release using that tag. Link to the launch instructions and include a download table, the verified platforms, any access or signing limitations and changes since the previous version.
- Upload only the eight files from the versioned folder. Check every asset's name, size and SHA-256 digest against the staged copy. Publish after the set is complete. Use the latest designation for the current regular release. Leave earlier versions in place.
- Check the release and every package download without an account. Verify the published checksums. Extract a clean copy, run its launcher with `--version` and `--check`, then start chat using the [participant instructions](HANDOFF.md).
- If a package needs a correction, publish a new patch release and explain the issue. Avoid replacing previously published archives or moving a published tag. If a release is unsafe, alert the repository owner immediately so they can limit distribution.
