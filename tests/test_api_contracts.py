import json

from scripts.check_contracts import SNAPSHOT, build_contract


def test_api_wire_contract_matches_approved_snapshot():
    assert build_contract() == json.loads(SNAPSHOT.read_text()), 'Coordinate contract changes with the integrator; do not silently update the snapshot.'
