#!/usr/bin/env bash
# Foundation baselines attest to the pre-RC6 validator. Run the named historical
# cases against those bytes, and every other collected case against this checkout.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
# Foundation177 completion still contains the ac36bd95 validator attested by
# these records. Even the later public beta had already replaced its bytes.
baseline=dc935cea51d5e717c001fa5da2858724388bdba5
cases=(
    tests/test_foundation151_option_a_gate_closure.py::test_protocol_and_validator_hashes_match_the_foundation151_baseline
    tests/test_foundation152_runtime_network_decision_gate.py::test_protocol_and_validator_hashes_match_the_foundation152_baseline
    tests/test_foundation155_f154_reconnect_root_cause_review.py::test_protected_facts_and_validator_hashes_remain_exact
    tests/test_foundation156_corrected_reconnect_authorization_gate.py::test_protected_facts_validator_and_non_normative_option_a_are_exact
    tests/test_foundation158_corrected_one_shot_execution_preflight.py::test_dry_run_opens_no_socket_or_process_and_consumes_nothing
    tests/test_foundation158_corrected_one_shot_execution_preflight.py::test_dry_run_proves_identity_replay_option_a_and_unchanged_state
    tests/test_foundation158_corrected_one_shot_execution_preflight.py::test_exact_corrected_endpoint_and_session_scope_is_bound_to_f157
    tests/test_foundation158_corrected_one_shot_execution_preflight.py::test_outer_cleanup_exception_still_terminalizes_inactive_state
    tests/test_foundation158_corrected_one_shot_execution_preflight.py::test_terminalization_failure_is_explicit_and_not_hidden
    tests/test_foundation158_corrected_one_shot_execution_preflight.py::test_rejected_repeat_claim_starts_no_socket_or_process
    tests/test_foundation158_corrected_one_shot_execution_preflight.py::test_protocol_economics_validator_and_boundaries_remain_exact
    tests/test_foundation159_corrected_one_shot_execution_evidence.py::test_protocol_validator_and_protected_facts_are_unchanged
    tests/test_foundation160_spawn_bootstrap_lifetime_model.py::test_protocol_validator_and_protected_boundaries_remain_exact
    tests/test_foundation161_future_runtime_lifecycle_helper.py::test_future_authority_and_protected_boundaries_are_exact
    tests/test_foundation162_future_live_adapter_boundary.py::test_historical_source_bindings_and_protected_hashes_are_exact
    tests/test_foundation163_live_adapter_readiness_evaluator.py::test_all_source_bindings_and_historical_state_are_exact
    tests/test_foundation164_live_adapter_security.py::test_all_historical_source_bindings_and_candidate_hashes_are_exact
    tests/test_foundation165_runtime_authorization_evaluator.py::test_gate_has_no_duplicate_keys_and_all_source_hashes_are_exact
    tests/test_foundation166_runtime_authorization_decision.py::test_f166_gate_is_duplicate_free_hash_bound_and_pending
    tests/test_foundation167_bounded_execution_preflight.py::test_gate_json_is_duplicate_free_hash_bound_and_closed
    tests/test_foundation168_security.py::test_protected_hashes_and_exact_allowed_path_manifest
    tests/test_foundation169b_f168_post_run_review.py::test_authority_and_external_network_firewalls_are_preserved
    tests/test_foundation170_forward_path_decision.py::test_security_rules_protocol_validator_and_authority_remain_protected
    tests/test_foundation171_signer_economic_control_gate.py::test_gate_is_duplicate_free_hash_bound_and_records_option_b
    tests/test_foundation177_signer_gate_readiness.py::test_gate_json_is_duplicate_free_and_does_not_overclaim
)

current_args=()
for node in "${cases[@]}"; do
    current_args+=("--deselect=$node")
done
# pytest deselects by prefix. Requiring byte-identical historical test modules
# prevents new cases in those modules from silently entering that set. Preserve
# the recorded Foundation inputs on the live checkout as well. Later additions
# remain eligible for the current suite.
git diff --exit-code --no-renames --diff-filter=MDT "$baseline" -- PROTOCOL.md \
    'docs/*foundation*' 'coin/*foundation*.py' 'tests/*foundation*.py' \
    'coin/future_live_adapter*.py'
snapshot=$(mktemp -d)
trap 'rm -rf -- "$snapshot"' EXIT
git archive "$baseline" | tar -x -C "$snapshot"
(cd "$snapshot" && python -m pytest -q "${cases[@]}")
python -m pytest -q tests "${current_args[@]}"
