# AIFactory Backend

Autonomous coding framework powered by Claude AI. Builds software features through coordinated multi-agent sessions.

## Getting Started

### 1. Install

```bash
cd apps/backend
python -m pip install -r requirements.txt
```

### 2. Configure

```bash
cp .env.example .env
```

Set your Claude API token in `.env`:
```
CLAUDE_CODE_OAUTH_TOKEN=your-token-here
```

Get your token by running: `claude setup-token`

### 3. Run

```bash
# List available specs
python run.py --list

# Run a spec
python run.py --spec 001
```

## Requirements

- Python 3.10+
- Git 2.38+ (merging a build checks it first with `git merge-tree --write-tree`)
- Claude API token

## Commands

| Command | Description |
|---------|-------------|
| `--list` | List all specs |
| `--spec 001` | Run spec 001 |
| `--spec 001 --isolated` | Run in isolated workspace |
| `--spec 001 --direct` | Run directly in repo |
| `--spec 001 --merge` | Merge completed build |
| `--spec 001 --review` | Review build changes |
| `--spec 001 --discard` | Discard build |
| `--spec 001 --qa` | Run QA validation |
| `--list-worktrees` | List all worktrees |
| `--help` | Show all options |

`--merge` does not choose between a delete and a change. A file that one side
(the task or the base branch) deleted and the other changed or moved is listed
as a remaining conflict, the base branch keeps its version, and the merge is
not reported as a success. A file the task renamed is applied as a delete
plus an add, so the same rule covers its old name. If both sides renamed it to
the same name, the two are merged from the old file. The old name is also kept
when the new one could not be written. On a disk that ignores letter case, the
whole merge is refused, and nothing is changed, when a new file or folder name
of the task differs only in case from another path.

When a merge has conflicts, a submodule that only the task moved is staged at
the new commit, and its folder is not touched: run `git submodule update` before
you commit. If your submodule does not have the new commit (the task made it and
never pushed it), or is not set up, the merge is not reported as a success and
prints how to fetch it from the task worktree. A submodule with local changes
stops the merge and is named. A file that the task made a folder is merged when
the base branch neither changed nor renamed it.

## Configuration

Optional `.env` settings:

| Variable | Description |
|----------|-------------|
| `AUTO_BUILD_MODEL` | Override Claude model |
| `DEBUG=true` | Enable debug logging |
| `LINEAR_API_KEY` | Enable Linear integration |
| `GRAPHITI_ENABLED=true` | Enable memory system |

## Troubleshooting

**"tree-sitter not available"** - Safe to ignore, uses regex fallback.

**Missing module errors** - Run `python -m pip install -r requirements.txt`

**Debug mode** - Set `DEBUG=true DEBUG_LEVEL=2` before running.

---

## For Developers

### Project Structure

```
backend/
├── agents/          # AI agent execution
├── analysis/        # Code analysis
├── cli/             # Command-line interface
├── core/            # Core utilities
├── integrations/    # External services (Linear, Graphiti)
├── merge/           # Git merge handling
├── project/         # Project detection
├── prompts/         # Prompt templates
├── qa/              # QA validation
├── spec/            # Spec management
└── ui/              # Terminal UI
```

### Design Principles

- **SOLID** - Single responsibility, clean interfaces
- **DRY** - Shared utilities in `core/`
- **KISS** - Simple flat imports via facade modules

### Import Convention

```python
# Use facade modules for clean imports
from debug import debug, debug_error
from progress import count_subtasks
from workspace import setup_workspace
```

### Adding Features

1. Create module in appropriate folder
2. Export API in `__init__.py`
3. Add facade module at root if commonly imported

## License

Dual-licensed: MIT OR GPL-3.0 — see [LICENSE](../../LICENSE).
