# LoopX CLI compatibility

The split LoopX metapackage installs this distribution at the same release
version. It supplies the existing complete parser and canary implementation for
commands still using the full CLI. It pins the matching Core, Workspace, and
capability distributions.

The console script remains owned by Core. Core uses the split installation
checks for Node and optional capabilities, then loads the complete parser when
an invocation needs it and the compatibility distribution is ready.
