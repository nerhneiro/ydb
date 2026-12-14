import concurrent.futures
import datetime
import time
import unittest

import yatest.common
import ydb

from ydb.tests.library.logbroker_federation import LogbrokerFederation
from ydb.tests.library.harness.util import LogLevels


class TestFederationSourceId(unittest.TestCase):
    def test_write_with_source_id(self):
        self._run_scenario(auto_partitioning=False)

    def test_write_with_source_id_after_auto_split(self):
        self._run_scenario(auto_partitioning=True)

    def _wait_topic(self, endpoint, database, path, predicate, description):
        with ydb.Driver(endpoint=endpoint, database=database) as driver:
            driver.wait(timeout=30, fail_fast=True)
            deadline = time.monotonic() + 60
            last_state = None
            while time.monotonic() < deadline:
                try:
                    topic = driver.topic_client.describe_topic(path)
                    last_state = topic.partitions
                    if predicate(topic):
                        return topic
                except ydb.SchemeError as error:
                    # CM creates the topic asynchronously on each cluster.
                    last_state = str(error)
                time.sleep(1)
            self.fail(f"Timed out waiting for {description} on {endpoint}: {last_state}")

    def _run_scenario(self, auto_partitioning):
        federation = LogbrokerFederation(
            preinstalled_accounts=("test",),
            additional_log_configs={
                "PQ_PARTITION_CHOOSER": LogLevels.DEBUG,
                "PQ_WRITE_PROXY": LogLevels.DEBUG,
            },
            extra_feature_flags=(
                "enable_topic_source_id_mapping_by_id",
                "enable_partition_mapping_table_migration_phase1",
            ),
        )
        self.addCleanup(federation.stop)
        federation.start()
        database = "/Root/logbroker-federation/test"
        producers = 4
        duration = int(yatest.common.get_param("stress_default_duration", "60"))
        path = "topic-auto-split" if auto_partitioning else "topic"
        endpoints = federation.ydb_cluster_endpoints
        initial_partitions = {}
        if auto_partitioning:
            with ydb.Driver(
                endpoint=federation.cm_endpoint, database="/logbroker-federation/test"
            ) as driver:
                driver.wait(timeout=30, fail_fast=True)
                driver.topic_client.create_topic(
                    path,
                    min_active_partitions=1,
                    max_active_partitions=2,
                    partition_write_speed_bytes_per_second=128 * 1024,
                    auto_partitioning_settings=ydb.TopicAutoPartitioningSettings(
                        strategy=ydb.TopicAutoPartitioningStrategy.SCALE_UP,
                        stabilization_window=datetime.timedelta(seconds=5),
                        up_utilization_percent=1,
                        down_utilization_percent=0,
                    ),
                )
            for cluster_name, endpoint in endpoints.items():
                topic = self._wait_topic(
                    endpoint, database, path,
                    lambda topic: (
                        topic.auto_partitioning_settings is not None
                        and topic.auto_partitioning_settings.strategy == ydb.TopicAutoPartitioningStrategy.SCALE_UP
                    ),
                    "auto-partitioning configuration",
                )
                active = {partition.partition_id for partition in topic.partitions if partition.active}
                self.assertEqual(len(active), 1, f"Expected one initial partition on {cluster_name}")
                initial_partitions[cluster_name] = active

        def run_workload(endpoint, run_duration):
            yatest.common.execute([
                yatest.common.binary_path(
                    "ydb/tests/stress/federation_source_id/workload_federation_source_id"
                ),
                "--endpoint", endpoint,
                "--database", database,
                "--path", path,
                "--duration", str(run_duration),
                "--producers", str(producers),
                "--message-size", str(4096 if auto_partitioning else 64),
            ], timeout=run_duration + 120)

        def run_on_all_clusters(run_duration):
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(endpoints)) as executor:
                futures = [executor.submit(run_workload, endpoint, run_duration) for endpoint in endpoints.values()]
                for future in futures:
                    future.result()

        run_on_all_clusters(max(duration, 60) if auto_partitioning else duration)
        if auto_partitioning:
            for cluster_name, endpoint in endpoints.items():
                parents = initial_partitions[cluster_name]
                self._wait_topic(
                    endpoint, database, path,
                    lambda topic: (
                        sum(partition.active for partition in topic.partitions) == 2
                        and all(not partition.active for partition in topic.partitions
                                if partition.partition_id in parents)
                        and all(parents.intersection(partition.parent_partition_ids)
                                for partition in topic.partitions if partition.active)
                    ),
                    "split of the initial partition into two active children",
                )
            # The workload uses the same producer IDs on every invocation. Reopen
            # sessions after the confirmed split and require fresh write acks.
            run_on_all_clusters(10)

        # Both tables use the same keys in legacy PQ mode. Hash is Uint32 in
        # the local table and Uint64 in the shared one; both decode to Python int.
        columns = ("Hash", "SourceId", "Topic", "Partition", "SeqNo", "CreateTime", "AccessTime")
        for cluster_name, endpoint in endpoints.items():
            with self.subTest(cluster=cluster_name):
                tables = []
                for db, table in (
                    (database, database + "/.metadata/SourceIdMeta2"),
                    ("/Root", "/Root/PQ/SourceIdMeta2"),
                ):
                    with ydb.Driver(endpoint=endpoint, database=db) as driver:
                        driver.wait(timeout=30, fail_fast=True)
                        with ydb.QuerySessionPool(driver) as pool:
                            result = pool.execute_with_retries(
                                f"SELECT {', '.join(columns)} FROM `{table}` ORDER BY Hash, SourceId, Topic;"
                            )
                        self.assertFalse(result[0].truncated, f"Truncated mapping table: {table}")
                        rows = [tuple(row[column] for column in columns) for row in result[0].rows]
                        self.assertGreaterEqual(len(rows), producers, f"Missing bindings in {table}")
                        tables.append(rows)
                self.assertListEqual(
                    tables[0], tables[1],
                    f"Local and shared mappings differ on {cluster_name}; columns: {columns}",
                )
