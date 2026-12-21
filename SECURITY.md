# Security

Security fixes target the default branch. Use GitHub's **Report a vulnerability** option on the repository's Security page to contact the maintainers privately. Include the affected revision or image tag, the relevant component, and the observed impact. Keep credentials, private recordings, and sensitive logs out of the report. [Repository security page](https://github.com/steve8659/robot-black-box/security)

## Automated checks

GitHub secret scanning and push protection cover supported credential patterns. Dependabot tracks dependencies and proposes security updates. CodeQL checks Python, browser JavaScript, and GitHub Actions workflows. The security workflow audits resolved Python dependencies and scans both Docker image targets. Trivy reports high and critical findings and fails the job when a fix is available for a finding at these severities. Unfixed findings remain visible in the scan artifacts.

The local stack binds its services to loopback by default. In a public deployment, keep writes, worker ports, PostgreSQL, and metrics behind private access. [Deployment guide](infra/README.md)
