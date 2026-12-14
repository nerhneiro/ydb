import argparse
import concurrent.futures
import logging
import time

import ydb


def write_source(driver, path, source_id, duration, message_size):
    deadline = time.monotonic() + duration
    sessions = 0
    messages = 0
    # Reopen at least twice, exercising both creation and lookup of the mapping.
    while time.monotonic() < deadline or sessions < 2:
        writer = driver.topic_client.writer(path, producer_id=source_id, codec=ydb.TopicCodec.RAW)
        try:
            batch = [
                ydb.TopicWriterMessage(f"{source_id}:{messages + index}".encode().ljust(message_size, b"x"))
                for index in range(32)
            ]
            results = writer.write_with_ack(batch, timeout=30)
            if len(results) != len(batch) or any(not hasattr(result, "offset") for result in results):
                raise AssertionError(f"Expected new writes for {source_id}, got {results}")
            messages += len(batch)
        finally:
            writer.close(flush=False, timeout=10)
        sessions += 1
    logging.info("source_id=%s sessions=%s acknowledged_messages=%s", source_id, sessions, messages)


def main():
    parser = argparse.ArgumentParser(description="Repeated topic writes with stable SourceIds")
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--path", default="topic")
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--producers", type=int, default=4)
    parser.add_argument("--message-size", type=int, default=64)
    args = parser.parse_args()
    if args.duration <= 0 or args.producers <= 0 or args.message_size <= 0:
        parser.error("duration, producers and message-size must be positive")

    logging.basicConfig(level=logging.INFO)
    with ydb.Driver(endpoint=args.endpoint, database=args.database) as driver:
        driver.wait(timeout=30, fail_fast=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.producers) as executor:
            futures = [
                executor.submit(
                    write_source, driver, args.path, f"migration-source-{index}", args.duration, args.message_size
                )
                for index in range(args.producers)
            ]
            for future in futures:
                future.result()


if __name__ == "__main__":
    main()
