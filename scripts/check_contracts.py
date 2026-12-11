"""Freeze API wire shapes; normal runs never rewrite the shared contract."""
from __future__ import annotations

import argparse
import difflib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SNAPSHOT = ROOT / 'docs' / 'contracts' / 'api-v1.json'



def build_contract():
    from app.main import app
    return json.loads(json.dumps(app.openapi()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='Integrator only: deliberately regenerate the approved contract')
    args = parser.parse_args()
    current = json.dumps(build_contract(), indent=2, sort_keys=True) + '\n'
    if args.write:
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(current)
        print('Wrote docs/contracts/api-v1.json; reviewers must approve this diff.')
        return 0
    if not SNAPSHOT.exists():
        print('Missing API contract snapshot.', file=sys.stderr)
        return 1
    expected = SNAPSHOT.read_text()
    if current != expected:
        sys.stderr.writelines(difflib.unified_diff(expected.splitlines(True), current.splitlines(True), fromfile='approved contract', tofile='current API'))
        return 1
    print('API wire contract matches the approved snapshot.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
