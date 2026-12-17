"""同步器：把本地待推送订单推到 ERP；失败落死信；重发前先对账。"""

from __future__ import annotations

from dataclasses import dataclass

from .client import ErpClient, ErpError
from .store import Store


@dataclass
class SyncReport:
    synced: int = 0
    failed: int = 0
    reconciled: int = 0  # 其中通过"先查单"直接确认成功的数量


class OrderSyncer:
    def __init__(self, store: Store, client: ErpClient):
        self.store = store
        self.client = client

    @staticmethod
    def _payload(order: dict) -> dict:
        return {
            "order_no": order["order_no"],
            "customer": order["customer"],
            "amount": order["amount"],
        }

    def sync_all(self) -> SyncReport:
        """推送所有 pending 订单。成功→synced；失败→dead（之后可 retry_dead 重发）。"""
        report = SyncReport()
        for order in self.store.list_orders("pending"):
            order_no = order["order_no"]
            try:
                result = self.client.create_order(self._payload(order), order["idempotency_key"])
            except ErpError as exc:
                self.store.mark_dead(order_no, str(exc))
                self.store.record_event(order_no, "dead", str(exc))
                report.failed += 1
                continue
            self.store.mark_synced(order_no, result.erp_id, result.replayed)
            self.store.record_event(order_no, "synced", "replayed" if result.replayed else None)
            report.synced += 1
        return report

    def retry_dead(self) -> SyncReport:
        """重发死信。关键：先查 ERP 是否已有这单（对账），有就直接确认，不盲目重下。

        - 查到已有 → 直接 synced（防止"响应丢了但其实下单成功"的场景重复下单）
        - 确认没有 → 用**原幂等键**重推（即使对账请求本身失败，幂等键也能兜底）
        """
        report = SyncReport()
        for order in self.store.list_orders("dead"):
            order_no = order["order_no"]
            existing = None
            try:
                existing = self.client.get_order(order_no)
            except ErpError:
                existing = None  # 查不到就按"不存在"处理，靠幂等键兜底
            if existing is not None:
                self.store.mark_synced(order_no, existing["erp_id"], replayed=True)
                self.store.record_event(order_no, "reconciled")
                report.synced += 1
                report.reconciled += 1
                continue

            try:
                result = self.client.create_order(self._payload(order), order["idempotency_key"])
            except ErpError as exc:
                self.store.mark_dead(order_no, str(exc))
                self.store.record_event(order_no, "failed", str(exc))
                report.failed += 1
                continue
            self.store.mark_synced(order_no, result.erp_id, result.replayed)
            self.store.record_event(order_no, "synced", "replayed" if result.replayed else None)
            report.synced += 1
        return report
