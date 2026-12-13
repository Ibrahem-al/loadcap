# Security policy

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x | yes |

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately through GitHub private
vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**.

Include what you found, how to reproduce it (a minimal script or request is ideal), the loadcap version
(`loadcap --version`), your OS, and the impact you expect. Reports are handled on a best-effort basis by
the maintainer; you will get a reply in the advisory thread, and a fix and advisory will be published
once a fix is available. Please give a reasonable amount of time before disclosing publicly.

## Scope and security model

Useful context before you report:

- **The coordinator API binds `127.0.0.1` only and has no authentication by design.** Any program running
  as a user on the same machine can call it. That alone is not a vulnerability.
- It must not be possible for a **web page or a remote host** to drive the API. The coordinator checks
  the `Host` header (against DNS rebinding), the `Origin` header and `Sec-Fetch-Site`, and refuses
  framing. A way around these checks is in scope.
- loadcap sends signals only to processes it launched itself or that the training client reported as its
  own, bound to pid and creation time. A way to make it **signal, stop or slow a process it should not**
  (pid reuse, a forged report, a race) is in scope.
- Nothing leaves the machine unless you deploy the optional relay and set `public_site_url`. A way to get
  **private data into the public snapshot** (records marked private, paths, tokens, local-only settings),
  or to make the coordinator **send the relay token** anywhere other than the configured `https://`
  relay, is in scope.
- The code in `relay/` is in scope: token handling, authorization of its routes, and anything that lets
  one cloud job read or write another job's data.
- Out of scope: attacks that require already running code as your user, denial of service by a local
  process, and problems that exist only in a deployment you modified.

How the code was reviewed before release, and which classes of issues were fixed, is described in
[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).
