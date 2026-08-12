# Security policy

## Supported version

The latest release on the `main` branch is the supported version for security
fixes. Older tags may not receive security updates.

## Report a vulnerability

Please use GitHub's private **Report a vulnerability** flow on the repository's
**Security** tab. Do not open a public issue for an undisclosed vulnerability.

Include:

- a concise description and impact;
- affected versions or commits;
- reproduction steps or a minimal proof of concept;
- any relevant logs, URLs, or configuration;
- a suggested mitigation, if known.

Do not include API keys, cookies, passwords, personal data, or other secrets in a
report. If a report cannot be submitted through GitHub, open a minimal issue
requesting a private contact route without disclosing the vulnerability.

## Deployment security

Petite Browser fetches web content and runs a browser engine. Before exposing
it beyond a trusted machine or private network:

- put the API and dashboard behind authentication and HTTPS;
- restrict CORS with `PETITE_CORS_ORIGINS`;
- restrict outbound network access where practical to reduce SSRF impact;
- do not give the process access to cloud metadata, internal admin services, or
  sensitive host credentials;
- keep provider keys out of URLs, source files, browser storage, and logs; and
- apply request, session, and resource limits appropriate to your deployment.

## Untrusted page content

Web pages can contain prompt-injection instructions, deceptive links, or
sensitive data. The compact Markdown view reduces exposure but is not a security
boundary. Treat extracted content as untrusted data, and require confirmation
before consequential navigation, form submission, purchases, or other external
actions.

This project does not promise to bypass CAPTCHAs, bot detection, access
controls, or other website restrictions.
