"""Exercise concurrent reads without spawning workers or accessing an account."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from bilibili_mcp_pro import bili_channel as wire


QUERY = dict(op="search", keyword="咖啡", page=1)


class ReadDeduplication(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = wire.ReadPool(None)
        self.addAsyncCleanup(self.pool.close)
        self.exchange = AsyncMock(side_effect=lambda args: dict(result=args))
        for channel in self.pool.channels:
            channel.exchange = self.exchange

    async def test_identical_burst_shares_one_read_and_no_completed_results(self):
        reverse = dict(reversed(list(QUERY.items())))
        replies = await asyncio.gather(*(self.pool.request(query) for query in [QUERY, reverse] * 50))
        self.exchange.assert_awaited_once_with(QUERY)
        replies[0]["result"]["page"] = 9
        self.assertEqual(replies[1]["result"], QUERY)
        self.assertFalse(self.pool.waiters)
        self.assertFalse(self.pool.pending)
        await self.pool.request(QUERY)
        self.assertEqual(self.exchange.await_count, 2)

    async def test_distinct_parameters_and_live_state_do_not_merge(self):
        calls = [QUERY, dict(QUERY, page=2), dict(QUERY, keyword="茶"),
                 dict(op="subtitles", mode="text"), dict(op="subtitles", mode="list")]
        for op in ("login", "account", "protection", "status", "recent"):
            calls.extend([dict(op=op)] * 2)
        results = await asyncio.gather(*(self.pool.request(q) for q in calls))
        self.assertEqual(self.exchange.await_count, len(calls))
        self.assertEqual([data["result"] for data in results], calls)
        with self.assertRaises(ValueError):
            await self.pool.request(dict(op="subtitles", mode="srt"))
        self.assertEqual(self.exchange.await_count, len(calls))

    async def test_account_change_after_dispatch_requires_another_read(self):
        sent = asyncio.Event()
        release = asyncio.Event()

        async def exchange(args):
            if sent.is_set():
                return dict(login="new")
            sent.set()
            await release.wait()
            return dict(login="first")

        self.exchange.side_effect = exchange
        first = asyncio.create_task(self.pool.request(QUERY))
        await asyncio.wait_for(sent.wait(), 2)
        second = await asyncio.wait_for(self.pool.request(QUERY), 2)
        self.assertEqual(second["login"], "new")
        release.set()
        self.assertEqual((await first)["login"], "first")

    async def test_cancelling_one_listener_keeps_the_other_read_alive(self):
        sent = asyncio.Event()
        release = asyncio.Event()

        async def exchange(args):
            sent.set()
            await release.wait()
            return args

        self.exchange.side_effect = exchange
        first, second = [asyncio.create_task(self.pool.request(QUERY)) for _ in range(2)]
        await asyncio.wait_for(sent.wait(), 2)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        self.assertEqual(await asyncio.wait_for(second, 2), QUERY)
        self.exchange.assert_awaited_once()

    async def test_cancel_all_before_send(self):
        with patch.object(wire, "MERGE_WINDOW", 30):
            tasks = [asyncio.create_task(self.pool.request(QUERY)) for _ in range(2)]
            await asyncio.sleep(0)
            self.assertTrue(self.pool.pending)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.exchange.assert_not_awaited()
        self.assertFalse(self.pool.waiters)
        self.assertFalse(self.pool.pending)
        self.assertEqual((await self.pool.request(QUERY))["result"], QUERY)

    async def test_shared_transport_retry_and_exception_do_not_poison_next_call(self):
        self.exchange.side_effect = [EOFError(), EOFError(), dict(ok=True)]
        outcomes = await asyncio.gather(self.pool.request(QUERY), self.pool.request(QUERY),
                                        return_exceptions=True)
        self.assertTrue(all(isinstance(e, EOFError) for e in outcomes))
        self.assertEqual(self.exchange.await_count, 2)
        self.assertEqual(await self.pool.request(QUERY), dict(ok=True))
        self.assertEqual(self.pool.free.qsize(), 2)

    async def test_close_cancels_pending_batches_and_unblocks_capacity(self):
        self.pool.capacity = asyncio.Semaphore(1)
        with patch.object(wire, "MERGE_WINDOW", 30):
            tasks = [asyncio.create_task(self.pool.request(dict(QUERY, page=i))) for i in (1, 2)]
            await asyncio.sleep(0)
            self.assertEqual(len(self.pool.pending), 1)
            await self.pool.close()
            outcomes = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
        self.assertIsInstance(outcomes[0], asyncio.CancelledError)
        self.assertIsInstance(outcomes[1], OSError)
        self.exchange.assert_not_awaited()
        self.assertFalse(self.pool.waiters)
        self.assertFalse(self.pool.pending)
