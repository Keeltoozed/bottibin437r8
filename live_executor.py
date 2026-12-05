"""
live_executor.py
================
Единый роутер исполнения ордеров (Bitget / Binance) на основе config.LIVE_EXCHANGE:
  - При LIVE_EXCHANGE="bitget" делегирует всё в bitget_executor (Binance выключен, но его код и env-настройки сохранены).
  - При LIVE_EXCHANGE="binance" делегирует всё в binance_executor.
  - При LIVE_EXCHANGE="off" или PAPER_TRADING=true реальное/демо-исполнение безопасно отключено.
"""
from __future__ import annotations

from typing import Any

import config
from binance_executor import binance_executor
from bitget_executor import bitget_executor


class LiveExecutorRouter:
    """Прокси-адаптер к активной бирже исполнения (bitget / binance)."""

    @staticmethod
    def selected_exchange() -> str:
        ex = (getattr(config, "LIVE_EXCHANGE", "bitget") or "bitget").strip().lower()
        return ex if ex in ("bitget", "binance", "off") else "bitget"

    def active(self):
        return binance_executor if self.selected_exchange() == "binance" else bitget_executor

    def is_live_mode(self) -> bool:
        ex = self.selected_exchange()
        if ex == "off":
            return False
        if ex == "binance":
            return binance_executor.is_live_mode()
        return bitget_executor.is_live_mode()

    def exchange_name(self) -> str:
        ex = self.selected_exchange()
        if ex == "binance":
            return "BINANCE DEMO" if getattr(config, "USE_TESTNET", True) else "BINANCE LIVE"
        if ex == "bitget":
            return "BITGET DEMO" if getattr(config, "BITGET_DEMO", False) else "BITGET LIVE"
        return "PAPER"

    def missing_config_hint(self) -> str:
        ex = self.selected_exchange()
        if ex == "binance":
            return "нужны BINANCE_API_KEY + BINANCE_SECRET и SM_ALLOW_LIVE=true"
        if ex == "bitget":
            return "нужны BITGET_API_KEY + BITGET_SECRET + BITGET_PASSPHRASE и SM_ALLOW_LIVE=true"
        return "LIVE_EXCHANGE=off"

    def __getattr__(self, item: str) -> Any:
        return getattr(self.active(), item)


live_executor = LiveExecutorRouter()
