# Security policy

## Reporting a security issue

Report security issues in the permit SDK privately, through GitHub's private reporting: open
<https://github.com/permitio/permit-python/security/advisories/new> (the **Security** tab of
this repository, then **Report a vulnerability**). Please don't open a public issue, pull
request or discussion for it.

Include what you can of:

- the permit version, and your Python and pydantic versions;
- the client (`permit.Permit` or `permit.sync.Permit`) and the settings that matter (leave out
  the API key and other secrets);
- the steps that show the issue, and what they lead to.

The maintainers follow up in the report, and may ask you there for more detail. When a reported
issue is confirmed, its fix is released, and a GitHub security advisory for it is published
with the release that has the fix. Please keep the issue private until then.

## Supported versions

Bug fixes, security fixes and new features go to the latest minor version. The last 3.x minor
version, 3.2.x, also gets security fixes, and only those, until YYYY-MM-DD, 12 months after
4.0.0's release date. They are released from the `release/3.x` branch. Security fixes include
higher dependency minimums for advisories rated HIGH or above.

| Version | Supported                       |
| ------- | ------------------------------- |
| 4.0.x   | Yes                             |
| 3.2.x   | Security fixes until YYYY-MM-DD |
| < 3.2   | No                              |

permit 4.0 and 3.2 require Python 3.11 or later, and permit 4.0 requires pydantic 2. A release
can raise the minimum Python version when a security fix needs it, as 3.1.0 did for Python
3.10. On Python 3.10, pip installs 3.0.1, which gets no fixes. To move from 3.x or 2.x, see the
[migration guide][migration]. Until you can move from 2.x, its
[Staying on 2.x for now][staying-on-2x] section says how to clear the dependency advisories
that 3.0.0 fixes.

## Scope

This policy covers the `permit` package, the code in this repository. Report an issue in one
of these in its own repository instead:

- the PDP: <https://github.com/permitio/PDP/security/advisories/new>;
- OPAL: <https://github.com/permitio/opal/security/advisories/new>.

For an issue in the Permit cloud service (the Permit API, the Permit app and Elements), or when
you are not sure where the issue is, report it here.

For an issue in the Permit cloud service, the fix is deployed to the service rather than
released here; the maintainers tell you in the report when it is, and no advisory names the
permit package for it.

## Verifying a release

Releases from 3.1.0 on are uploaded to PyPI by this repository's
`.github/workflows/python-sdk-publish.yml`, through PyPI [trusted publishing][trusted], which
uses no PyPI token. The wheel and the sdist each carry a [PEP 740][pep740] attestation, signed
in that workflow, which names the repository and the workflow that published them. To check
one with [pypi-attestations][pypi-attestations]:

```sh
uvx pypi-attestations verify pypi --repository https://github.com/permitio/permit-python \
  pypi:permit-3.1.0-py3-none-any.whl
```

It prints `OK: permit-3.1.0-py3-none-any.whl` when the file matches. Releases up to 3.0.1 were
uploaded with a PyPI API token and have no attestations.

## Dependency advisories

permit's runtime dependencies are open ranges, so your installer picks their releases. CI scans
those ranges, at their lowest and their newest releases, with Trivy and pip-audit: on every pull
request and push to `main`, every week, and before each release. A fixable HIGH or CRITICAL
advisory fails the scan. The release workflow does not publish while the runtime dependencies
have one, unless a maintainer skips its gate for that release. The usual fix is a higher floor
in the next release. When the fixed release can't be installed on a supported Python,
[`.github/scripts/audit_exceptions.json`][exceptions] accepts that advisory there, with the
reason, a ticket and an expiry date.

To clear a dependency advisory before the next permit release, install the dependency's fixed
release yourself, if permit's ranges allow it. Dependency advisories are public already, so
when permit's requirements block the fixed release, open a regular issue.

## Using the SDK securely

- The SDK sends the API key in the `Authorization` header of every request, to the Permit API
  and to the PDP. Keep the key in a secret store or the environment, not in source code. The
  default `pdp`, `http://localhost:7766`, is plain HTTP: reach a PDP on another host over HTTPS.
- Both clients verify the certificate of every HTTPS server, and refuse an `ssl_context` that
  turns verification off (see [Trusted certificates][certificates]).
- The SDK logs nothing unless you enable it. At `debug` it logs the PDP queries it sends and
  the answers, which hold user and resource keys and attributes. It replaces the API key with
  `[REDACTED]` in its log messages and exceptions, within the limits that [Logging][logging]
  lists: a traceback that records each frame's values can still show it.

[migration]: https://github.com/permitio/permit-python/blob/main/MIGRATION.md
[staying-on-2x]: https://github.com/permitio/permit-python/blob/main/MIGRATION.md#staying-on-2x-for-now
[trusted]: https://docs.pypi.org/trusted-publishers/
[pep740]: https://peps.python.org/pep-0740/
[pypi-attestations]: https://github.com/pypi/pypi-attestations
[exceptions]: https://github.com/permitio/permit-python/blob/main/.github/scripts/audit_exceptions.json
[certificates]: https://github.com/permitio/permit-python/blob/main/README.md#trusted-certificates
[logging]: https://github.com/permitio/permit-python/blob/main/README.md#logging
