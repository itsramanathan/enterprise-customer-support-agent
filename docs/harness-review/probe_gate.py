"""Probe gate.py's _recorded_head_is_fresh exemption boundary in a temp git repo.

Scenarios:
  1. verdict at A; commit touching .harness/tasks/TASK-0001.yaml       -> fresh (intended)
  2. verdict at A; commit touching .harness/tasks/SCHEMA.yaml          -> fresh?  (schema edit exempt = HOLE?)
  3. verdict at A; commit touching .harness/tasks/TASK-0003.risk.yaml  -> fresh?  (risk evidence edit exempt?)
  4. verdict at A; commit touching src/code.py                          -> stale (intended)
  5. verdict at A; commit touching tools/harness/gate.py                -> stale (intended)
  6. verdict at A; MERGE of side branch with code change (clean merge)  -> stale? (rev-list should include side commits)
  7. verdict at A; empty commit                                          -> fresh (harmless)
"""
import subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, "/Users/Ramanathan_1/Projects/AI-Career/Antern/enterprise-customer-support-agent")
from tools.harness.gate import _recorded_head_is_fresh, _current_head_sha


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)

def head(cwd):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True).stdout.strip()

def new_repo():
    d = Path(tempfile.mkdtemp())
    sh(d, "git", "init", "-q", "-b", "main")
    sh(d, "git", "config", "user.email", "t@t")
    sh(d, "git", "config", "user.name", "t")
    (d / ".harness/tasks").mkdir(parents=True)
    (d / "src").mkdir()
    (d / "tools/harness").mkdir(parents=True)
    (d / "src/code.py").write_text("x = 1\n")
    (d / ".harness/tasks/SCHEMA.yaml").write_text("vocabularies: {}\n")
    (d / "tools/harness/gate.py").write_text("# gate\n")
    sh(d, "git", "add", "-A")
    sh(d, "git", "commit", "-qm", "A")
    return d, head(d)

def commit_file(d, rel, content, msg):
    p = d / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    sh(d, "git", "add", "-A")
    sh(d, "git", "commit", "-qm", msg)

results = {}

# 1 task ledger edit
d, a = new_repo(); commit_file(d, ".harness/tasks/TASK-0001.yaml", "status: gated\n", "ledger")
results["1 task-yaml edit        "] = _recorded_head_is_fresh(a, head(d), d)

# 2 SCHEMA.yaml edit
d, a = new_repo(); commit_file(d, ".harness/tasks/SCHEMA.yaml", "vocabularies: {status: [anything-goes]}\n", "schema weakened")
results["2 SCHEMA.yaml edit      "] = _recorded_head_is_fresh(a, head(d), d)

# 3 risk sidecar edit
d, a = new_repo(); commit_file(d, ".harness/tasks/TASK-0003.risk.yaml", "surfaces: []\n", "risk evidence rewritten")
results["3 risk sidecar edit     "] = _recorded_head_is_fresh(a, head(d), d)

# 4 code edit
d, a = new_repo(); commit_file(d, "src/code.py", "x = 2\n", "code")
results["4 src code edit         "] = _recorded_head_is_fresh(a, head(d), d)

# 5 tool edit
d, a = new_repo(); commit_file(d, "tools/harness/gate.py", "# changed\n", "tool")
results["5 tools/harness edit    "] = _recorded_head_is_fresh(a, head(d), d)

# 6 merge with code change on side branch
d, a = new_repo()
sh(d, "git", "checkout", "-qb", "side")
commit_file(d, "src/code.py", "x = 99\n", "side code")
sh(d, "git", "checkout", "-q", "main")
commit_file(d, ".harness/tasks/TASK-0001.yaml", "status: gated\n", "ledger on main")
sh(d, "git", "merge", "-q", "--no-ff", "-m", "merge side", "side")
results["6 merge w/ side code    "] = _recorded_head_is_fresh(a, head(d), d)

# 7 empty commit
d, a = new_repo(); sh(d, "git", "commit", "-q", "--allow-empty", "-m", "empty")
results["7 empty commit          "] = _recorded_head_is_fresh(a, head(d), d)

for k, v in results.items():
    print(f"{k} fresh={v}")
