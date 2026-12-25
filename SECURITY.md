# Reporting a vulnerability

Please report authentication or tenant isolation failures, token exposure or mishandling, and other API vulnerabilities privately. In the repository's **Security** tab, choose **Report a vulnerability**. [Open a private report](https://github.com/will-hamlin/baskr-code/security/advisories/new).

Include the affected version or commit, the impact, and steps to reproduce using test data. Remove live tokens and tenant information.

A solo maintainer reviews reports and aims to acknowledge them within two weeks. Investigation and fix timelines depend on severity and availability. Please use the private thread for follow-up.

Metadata PDF downloads enforce public-only egress at connection time, including redirects. This guard is always enabled and applies independently of operator-configured Ollama, Postgres, and Redis connections.

Metadata PDF downloads pin connections to validated public addresses. Authenticated writes coordinate with workspace erasure through a five-second lock deadline. The service limits request bodies and verification sends. Configure proxy logs to omit token-bearing digest query strings as described in the [operator guide](docs/operating-server.md).
