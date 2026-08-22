# Makes `tools` a regular package so `tools.harness.*` is the only module path
# mypy can resolve. Without it the harness modules resolve twice, as both
# `harness.*` and `tools.harness.*`, and type checking aborts.
