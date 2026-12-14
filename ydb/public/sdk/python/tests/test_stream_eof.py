import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from ydb._grpc.grpcwrapper.common_utils import SyncToAsyncIterator
from ydb._topic_writer import topic_writer_asyncio
from ydb._topic_writer.topic_writer import PublicWriterSettings, WriterSettings


class TestStreamEof(IsolatedAsyncioTestCase):
    async def test_sync_iterator_exhaustion(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            iterator = SyncToAsyncIterator(iter([None, 42]), executor)
            self.assertIsNone(await iterator.__anext__())
            self.assertEqual(await iterator.__anext__(), 42)
            for _ in range(2):
                with self.assertRaises(StopAsyncIteration):
                    await asyncio.wait_for(iterator.__anext__(), timeout=5)

    async def test_sync_iterator_preserves_errors(self):
        def broken():
            yield 1
            raise ValueError("stream failure")

        with ThreadPoolExecutor(max_workers=1) as executor:
            iterator = SyncToAsyncIterator(broken(), executor)
            self.assertEqual(await iterator.__anext__(), 1)
            with self.assertRaisesRegex(ValueError, "stream failure"):
                await iterator.__anext__()

    async def test_writer_reconnects_after_eof_during_init(self):
        reconnected = asyncio.Event()

        async def open_stream(*args, **kwargs):
            if create.await_count == 1:
                raise StopAsyncIteration()
            reconnected.set()
            await asyncio.Future()

        with patch.object(topic_writer_asyncio.WriterAsyncIOStream, "create", side_effect=open_stream) as create:
            with patch.object(topic_writer_asyncio.asyncio, "sleep", new_callable=AsyncMock) as sleep:
                writer = topic_writer_asyncio.WriterAsyncIOReconnector(
                    Mock(_credentials=None), WriterSettings(PublicWriterSettings(topic="topic", producer_id="source"))
                )
                try:
                    await asyncio.wait_for(reconnected.wait(), timeout=5)
                    self.assertEqual(create.await_count, 2)
                    sleep.assert_awaited_once()
                    self.assertFalse(writer._stop_reason.done())
                finally:
                    await writer.close(flush=False)
