# Reporting issues

Target the latest 1.x release. Use GitHub private vulnerability reporting when available or request a private channel from the repository owner. Do not publish sensitive findings, plan files, state, keys, tokens or customer identifiers. A stripped-down local reproduction with terraform_data is preferable.

If compromise is suspected, freeze writers independently, halt the transfer, revoke the identity and reconcile all backends. The local service cannot revoke access to a Terraform backend. Consult the [recovery procedure](docs/operations.md#failure-and-recovery).
