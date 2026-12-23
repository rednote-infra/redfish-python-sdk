# Contributing

[English](CONTRIBUTING.md) | [中文](CONTRIBUTING_zh.md)

Contributions to redfish-python-sdk are welcome, including bug fixes, tests,
documentation, standard Redfish APIs, and vendor support.

## Report a bug or propose a change

Issue titles and bodies must be written in English.

Search the [existing issues](https://github.com/rednote-infra/redfish-python-sdk/issues)
and pull requests before opening a new issue. Use the issue templates to describe
the problem, expected behavior, and a minimal reproduction. For device-related
issues, include the SDK and Python versions, BMC vendor and firmware version, and
sanitized responses that demonstrate the problem.

Never include credentials, tokens, private endpoints, device identifiers, or
unredacted local logs in issues, pull requests, fixtures, or commits.

## Set up the development environment

Fork the repository to your GitHub account, then clone your fork. Replace
`YOUR_GITHUB_USERNAME` with your account name:

```bash
git clone https://github.com/YOUR_GITHUB_USERNAME/redfish-python-sdk.git
cd redfish-python-sdk
git remote add upstream https://github.com/rednote-infra/redfish-python-sdk.git

python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]" build
```

Python 3.9 is the minimum supported version and the CI target. Keep new code
compatible with Python 3.9.

## Work on an issue branch

Create or reuse an issue in the official repository. Keep `origin` pointing to
your fork and `upstream` pointing to `rednote-infra/redfish-python-sdk`.
Replace `ISSUE_NUMBER` below with the issue number:

```bash
git switch main
git fetch upstream
git merge --ff-only upstream/main
git switch -c issue/ISSUE_NUMBER
```

Keep each change focused on the issue. Reuse the existing issue, branch, and open
pull request for follow-up changes. Leave unrelated cleanup, formatting,
refactoring, and dependency changes for separate work.

## Follow the existing implementation

- Keep public method signatures, return types, exceptions, and import paths
  backward compatible. Discuss necessary breaking changes before implementing them.
- Add or update offline regression tests before implementing behavior changes.
- Use explicit response models for known API contracts and preserve Redfish field
  aliases. Handle genuinely dynamic OEM payloads at the appropriate boundary.
- Keep Client methods as entry points, shared execution in Managers, and vendor
  differences in `redfish_sdk/managers/oem_extractors/`.
- Reuse named constants or enums for domain and protocol values.
- Preserve usable downstream error messages. Apply existing credential redaction
  at diagnostic display boundaries without changing raw response data.
- Write identifiers, comments, docstrings, log messages, error messages, and
  commit messages in English.

## Validate the change

Run the tests relevant to your change while developing. Before submitting, run
the checks used by [CI](.github/workflows/ci.yml):

```bash
python -m ruff check redfish_sdk
python -m compileall -q redfish_sdk
python -m pytest --ignore=tests/test_real_bmc.py --strict-markers -ra
python -m build
git diff --check
```

All offline tests must pass; CI also rejects skipped offline tests. Include any
required offline fixtures in the change. Report the commands actually run and
distinguish offline results from real-device validation.

`tests/test_real_bmc.py` is a separate integration suite. Run it only with an
authorized, reachable BMC, using `BMC_IP`, `BMC_USER`, and `BMC_PASSWORD` from your
environment. Never print these values together or commit them, and redact secrets
before sharing diagnostics.

## Submit a pull request

Pull request titles and bodies must be written in English.

Commit the scoped change and push your issue branch to your fork:

```bash
git push -u origin issue/ISSUE_NUMBER
```

Open a pull request from your fork into `rednote-infra/redfish-python-sdk:main`.
Describe the problem, resulting behavior, compatibility considerations, and
validation results. Link the issue, using `Closes #ISSUE_NUMBER` when appropriate.
Maintainers review and merge pull requests.

Keep README and changelog edits limited to work that explicitly requests changes
to those files. The project uses the [BSD 3-Clause License](LICENSE).
