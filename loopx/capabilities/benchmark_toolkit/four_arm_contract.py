"""Compatibility exports for the Core-owned Benchmark catalog."""

from ..benchmark_catalog.four_arm_contract import (
    BENCHMARK_FOUR_ARM_SPEC_SCHEMA_VERSION as BENCHMARK_FOUR_ARM_SPEC_SCHEMA_VERSION,
    BENCHMARK_FOUR_ARM_CONTRACT_SCHEMA_VERSION as BENCHMARK_FOUR_ARM_CONTRACT_SCHEMA_VERSION,
    BENCHMARK_FOUR_ARM_QUALIFICATION_SCOPE as BENCHMARK_FOUR_ARM_QUALIFICATION_SCOPE,
    BENCHMARK_FOUR_ARM_ATTESTATIONS as BENCHMARK_FOUR_ARM_ATTESTATIONS,
    BENCHMARK_FOUR_ARM_RUNNER_OBLIGATIONS as BENCHMARK_FOUR_ARM_RUNNER_OBLIGATIONS,
    build_benchmark_four_arm_contract as build_benchmark_four_arm_contract,
    build_benchmark_four_arm_contract_from_spec as build_benchmark_four_arm_contract_from_spec,
    compact_benchmark_four_arm_contract as compact_benchmark_four_arm_contract,
)
