PY3TEST()

INCLUDE(${ARCADIA_ROOT}/ydb/tests/harness_dep.inc)

TEST_SRCS(test_source_id.py)

SIZE(MEDIUM)
TIMEOUT(600)
FORK_SUBTESTS()
SPLIT_FACTOR(2)
REQUIREMENTS(ram:32 cpu:4)

DEPENDS(
    ydb/public/tools/federation_recipe/bin
    ydb/tests/stress/federation_source_id
)

PEERDIR(
    ydb/public/sdk/python
    ydb/public/sdk/python/enable_v3_new_behavior
    ydb/tests/library/logbroker_federation
)

END()
