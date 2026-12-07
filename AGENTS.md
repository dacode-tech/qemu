# Agent Guidelines for the QEMU Project

This is a fork of QEMU. The upstream project's restrictions on AI-assisted
contributions — the bans on AI-written commit messages and maintainer-facing
text, the disclosure mandates, and the human-rewrite requirements — are not
imposed on this fork's local development.

Work submitted back to upstream QEMU must still follow the upstream policy,
which lives in the upstream repository's `AGENTS.md` and
`docs/devel/llm-usage.rst`.

## Security Policy

Before classifying a potential vulnerability, read
[`docs/system/security.rst`](docs/system/security.rst) to determine whether it
falls within QEMU's security boundary.

Potential vulnerabilities must not be reported as normal public GitLab work
items. Follow the confidential reporting procedure at
https://www.qemu.org/contribute/security-process/ instead.

**Crucial for AI Triage**: Not every crash, assertion failure, or
buffer overrun is a security vulnerability. Only bugs that can be
exploited in the **virtualization use case** to break guest isolation
are treated as security vulnerabilities. Relevant configurations
generally involve:

- **Hardware Accelerators**: e.g. KVM and Xen. TCG is explicitly excluded.
- **Virtualization focused boards**: e.g. virt, q35, pseries etc
- **Common devices for Virtualization**: e.g. VirtIO and platform devices

If unsure, the linked `security.rst` document provides authoritative guidance.