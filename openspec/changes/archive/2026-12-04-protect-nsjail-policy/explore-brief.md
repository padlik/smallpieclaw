SEC-01 is about policy integrity, not shell availability (SEC-02/03). Keep
the reusable policy in host memory and pass each invocation a disposable
host-only config. Reject relying on file permissions inside a jail mount:
the requirement is that policy is not exposed at all.

The host executor asks the config builder for an invocation config, passes
it to nsjail, and cleans it up. nsjail exposes scratch and the existing
approved mounts to commands, never the active config storage. Keep scratch
writable and persistent across calls. Verify policy isolation and scratch
behavior on Linux using the real jail; deployment ownership was not tested
by the audit.
