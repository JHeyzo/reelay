"""备用 AI：主源 402/429 自动切换、冷却切回、备用限推理与预算。密钥均为测试占位符。"""
from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from reelay.core import ai, runtime
from reelay.core.config import normalize_config


class _StatusError(Exception):
    def __init__(self, status: int):
        super().__init__(f"http {status}")
        self.status_code = status


class _FakeClient:
    def __init__(self, *, error: int | None = None, reply: str = '{"ok": true}'):
        self.error, self.reply, self.calls = error, reply, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **params):
        self.calls.append(params)
        if self.error:
            raise _StatusError(self.error)
        message = SimpleNamespace(content=self.reply, refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


def _cfg():
    return normalize_config({"llm": {
        "base_url": "https://primary.example/v1", "model": "primary-model",
        "fallback": {"base_url": "https://fallback.example/v1", "model": "fallback-model",
                     "reasoning_effort": "minimal", "cooldown_hours": 6}}})


class FallbackTests(unittest.TestCase):
    def setUp(self):
        ai._PRIMARY_COOLDOWN_UNTIL = 0.0

    def tearDown(self):
        ai._PRIMARY_COOLDOWN_UNTIL = 0.0

    def _run(self, primary, fallback):
        with runtime.scope(_cfg()), \
                mock.patch.object(ai, "make_fallback_client", return_value=(fallback, "fallback-model")):
            return asyncio.run(ai.complete_json(
                primary, model="primary-model", purpose="identify",
                messages=[{"role": "user", "content": "x"}], schema=_SCHEMA, name="t",
                validate=lambda v: v, invalid_retries=0, retries=0))

    def test_402_switches_to_fallback_with_limits(self):
        primary, fallback = _FakeClient(error=402), _FakeClient()
        result, _ = self._run(primary, fallback)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(fallback.calls[0]["model"], "fallback-model")
        self.assertEqual(fallback.calls[0]["reasoning_effort"], "minimal")
        self.assertLessEqual(fallback.calls[0]["max_tokens"], ai.FALLBACK_MAX_TOKENS)
        self.assertTrue(ai._primary_cooling())

    def test_429_switches_and_cooldown_returns_to_primary(self):
        primary, fallback = _FakeClient(error=429), _FakeClient()
        self._run(primary, fallback)
        self.assertTrue(ai._primary_cooling())
        ai._PRIMARY_COOLDOWN_UNTIL = 0.0  # 冷却到期
        self.assertFalse(ai._primary_cooling())

    def test_no_fallback_reraises(self):
        primary = _FakeClient(error=402)
        with runtime.scope(_cfg()), \
                mock.patch.object(ai, "make_fallback_client", return_value=(None, "")):
            with self.assertRaises(ai.AIError) as ctx:
                asyncio.run(ai.complete_json(
                    primary, model="primary-model", purpose="identify",
                    messages=[{"role": "user", "content": "x"}], schema=_SCHEMA, name="t",
                    validate=lambda v: v, invalid_retries=0, retries=0))
        self.assertEqual(ctx.exception.status_code, 402)

    def test_config_requires_pair(self):
        with self.assertRaises(ValueError):
            normalize_config({"llm": {"fallback": {"base_url": "https://x.example/v1"}}})


if __name__ == "__main__":
    unittest.main()
