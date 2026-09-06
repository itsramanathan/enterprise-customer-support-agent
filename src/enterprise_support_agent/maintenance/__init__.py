"""Operator maintenance entrypoints (harness batch unit [P-E2E]). Each
module here is a `python -m enterprise_support_agent.maintenance.<name>`
CLI that goes through the repository Protocol and the ports — never raw
SQL or a hand-rolled volume layout — so accounting and objects stay
consistent with what the API itself does. Nothing in this package is
imported by the API, the worker, or the scheduler."""
