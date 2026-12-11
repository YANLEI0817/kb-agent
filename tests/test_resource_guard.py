"""资源健壮性验收（PRD D2-01 / D2-02 / E9 / E10 / E11 / E12）。

除了共享 8001 进程的常规观测，本模块为需要**进程级配置**的断言拉起独立端口
+ 独立 sqlite 的子进程（见 ``tests/iso_agent.py``），既验证真实行为，
又完全不污染既有 42 例的内存向量库与令牌桶。

覆盖矩阵：

| 维度 | 用例 |
| --- | --- |
| 内存监控 | psutil 正常(T01) / 阈值超限(T04：503 + health DOWN + 存活) / psutil 缺失(T06：不误报) |
| 并发闸门 | 默认 2 的上下界(T02) / MAX_CONCURRENT_EMBED=1 串行峰值==1(T03) / 3 并发无死锁(T02/T03) |
| 诚实标记 | 空向量库问答 -> ``citationIds=[]`` + ``degraded=true`` + ``noHits=true``(T05) |
"""
from __future__ import annotations

import concurrent.futures
import shutil
import subprocess
import unittest
from typing import Any, Dict, List, Sequence

import yaml

from tests import harness, iso_agent

#: 独立端口（与 8001/8080 隔离）
PORT_MEMORY_LIMIT = 8023
PORT_SERIAL_EMBED = 8024
PORT_NO_PSUTIL = 8027

#: 并发入库用文本（>512 字符 -> 多 chunk，让向量化耗时非零）
BULK_TEXT = (
    "第九条 并发控制规范：向量化调用必须经信号量限流，排队超过阈值时返回 503。"
    "每次入库的段落均需记录页码范围与段落序号，以保证引用可回溯。"
) * 20


def _bulk_ingest(agent: iso_agent.IsolatedAgent, doc_ids: Sequence[str]) -> List[int]:
    """并发提交多个入库请求，返回各请求状态码（每线程独立 client）。"""
    def _one(doc_id: str) -> int:
        client = agent.client(timeout=60.0)
        try:
            response = iso_agent.ingest_text(client, doc_id, BULK_TEXT, doc_id)
            return response.status_code
        finally:
            client.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(doc_ids)) as pool:
        futures = [pool.submit(_one, doc_id) for doc_id in doc_ids]
        return [future.result(timeout=60) for future in futures]


class TestResourceGuard(unittest.TestCase):
    """D2 资源健壮性：内存监控 / 并发闸门 / 超限拒绝但进程存活 / 空库诚实标记。"""

    @classmethod
    def setUpClass(cls) -> None:
        harness.ensure_services()
        cls.client = iso_agent.internal_client(harness.PY, timeout=120.0)
        # 阈值 1MB：任何进程 RSS 都必然超限 -> 内存守卫必触发
        cls.mem_agent = iso_agent.IsolatedAgent(
            PORT_MEMORY_LIMIT, env={"MEMORY_LIMIT_MB": "1"}, name="memlimit"
        ).start()
        # 并发度 1：峰值只可能为 1（串行证据）
        cls.serial_agent = iso_agent.IsolatedAgent(
            PORT_SERIAL_EMBED, env={"MAX_CONCURRENT_EMBED": "1"}, name="serial"
        ).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()
        cls.mem_agent.stop()
        cls.serial_agent.stop()

    # ------------------------------------------------------------------ T01 健康字段
    def test_01_health_exposes_psutil_memory_and_embed(self) -> None:
        """D2-02①/D2-01①：``/health`` 含 ``details.memory{monitor:psutil}`` 与 ``details.embed``。"""
        data = iso_agent.health(self.client)
        self.assertEqual(data.get("status"), "UP", data)
        memory = (data.get("details") or {}).get("memory") or {}
        embed = (data.get("details") or {}).get("embed") or {}
        parser = (data.get("details") or {}).get("parser") or {}

        self.assertEqual(memory.get("monitor"), "psutil", memory)
        for key in ("mB", "limitMb", "status", "percent"):
            self.assertIn(key, memory, f"details.memory 缺少 {key}: {memory}")
        self.assertEqual(int(memory.get("limitMb") or 0), 1024, memory)
        self.assertEqual(memory.get("status"), "UP",
                         f"默认 1024MB 阈值下进程应未超限: {memory}")
        self.assertGreater(float(memory.get("mB") or 0), 0.0, "psutil 可用时必须能读到真实 RSS")

        self.assertEqual(int(embed.get("maxConcurrent") or 0), 2, embed)
        self.assertLessEqual(int(embed.get("peak") or 0), int(embed.get("maxConcurrent") or 0),
                             f"peak 不得超过 maxConcurrent: {embed}")
        self.assertEqual(int(embed.get("current") or 0), 0, f"空闲时 current 应为 0: {embed}")

        self.assertEqual(parser.get("pdfEngine"), "pdfplumber", parser)
        self.assertIn("ocr", parser, parser)
        print(f"[EVIDENCE][D2-02①/D2-01①] memory={iso_agent.dump(memory)} "
              f"embed={iso_agent.dump(embed)} parser={iso_agent.dump(parser)}")

    # ------------------------------------------------------------------ T02 默认并发
    def test_02_embed_peak_bounded_with_default_limit(self) -> None:
        """D2-01①③：3 个并发入库全部 200（无死锁），``peak <= maxConcurrent==2``。"""
        doc_ids = [harness.random_doc_id("doc_conc") for _ in range(3)]
        statuses = _bulk_ingest_by_shared(self.client, doc_ids)
        self.assertEqual(statuses, [200, 200, 200], f"并发入库应全部成功: {statuses}")

        data = iso_agent.health(self.client)
        embed = (data.get("details") or {}).get("embed") or {}
        limit = int(embed.get("maxConcurrent") or 0)
        peak = int(embed.get("peak") or 0)
        self.assertEqual(limit, 2, embed)
        self.assertLessEqual(peak, limit, f"peak({peak}) 必须 <= maxConcurrent({limit}): {embed}")
        self.assertGreaterEqual(peak, 1, f"发生过入库则 peak 至少为 1: {embed}")
        self.assertEqual(int(embed.get("current") or 0), 0, f"请求结束后 current 应归零: {embed}")
        self.assertEqual(int(embed.get("queueTimeouts") or 0), 0,
                         f"未超时不应有排队超时计数: {embed}")
        print(f"[EVIDENCE][D2-01①③] 3 并发入库 statuses={statuses} embed={iso_agent.dump(embed)}")

    # ------------------------------------------------------------------ T03 串行证据
    def test_03_max_concurrent_1_serializes_peak_to_one(self) -> None:
        """D2-01②：``MAX_CONCURRENT_EMBED=1`` 进程下 3 并发入库 -> ``peak == 1``。"""
        doc_ids = [harness.random_doc_id("doc_serial") for _ in range(3)]
        statuses = _bulk_ingest(self.serial_agent, doc_ids)
        self.assertEqual(statuses, [200, 200, 200], f"并发入库应全部成功: {statuses}")

        client = self.serial_agent.client()
        try:
            data = iso_agent.health(client)
        finally:
            client.close()
        embed = (data.get("details") or {}).get("embed") or {}
        self.assertEqual(int(embed.get("maxConcurrent") or 0), 1, embed)
        self.assertEqual(int(embed.get("peak") or 0), 1,
                         f"并发度 1 时峰值必须为 1（串行证据）: {embed}")
        self.assertEqual(int(embed.get("current") or 0), 0, embed)
        self.assertEqual(int(embed.get("queueTimeouts") or 0), 0,
                         f"排队未超时不应计入超时: {embed}")
        print(f"[EVIDENCE][D2-01②] MAX_CONCURRENT_EMBED=1 3 并发 statuses={statuses} "
              f"embed={iso_agent.dump(embed)}")

    # ------------------------------------------------------------------ T04 内存超限
    def test_04_memory_limit_rejects_ingest_but_keeps_process_alive(self) -> None:
        """D2-02②/E10：``MEMORY_LIMIT_MB=1`` -> 入库 503、health 200 且 ``memory.status=DOWN``。"""
        client = self.mem_agent.client()
        try:
            response = iso_agent.ingest_text(client, harness.random_doc_id("doc_mem"), BULK_TEXT)
            self.assertEqual(response.status_code, 503,
                             f"内存超限时入库应 503: {response.text}")
            body = response.json()
            self.assertEqual(body.get("code"), "DEP_UNAVAILABLE", body)
            payload = body.get("data") or {}
            self.assertIn("memoryMb", payload, payload)
            self.assertIn("limitMb", payload, payload)
            self.assertIn("retryAfterMs", payload, payload)
            self.assertGreater(float(payload.get("memoryMb") or 0),
                               float(payload.get("limitMb") or 0),
                               f"memoryMb 应大于 limitMb: {payload}")

            # 进程存活：health 仍 200，顶层 UP，但 memory 子状态 DOWN
            health = iso_agent.health(client)
            self.assertEqual(health.get("status"), "UP",
                             f"内存超限不得把顶层状态打成 DOWN（决策 D）: {health}")
            memory = (health.get("details") or {}).get("memory") or {}
            self.assertEqual(memory.get("status"), "DOWN", memory)
            self.assertEqual(memory.get("monitor"), "psutil", memory)

            # 再打一次入库：仍是 503 而非进程崩溃（可重复判定）
            again = iso_agent.ingest_text(client, harness.random_doc_id("doc_mem2"), BULK_TEXT)
            self.assertEqual(again.status_code, 503, again.text)
            health_again = iso_agent.health(client)
            self.assertEqual(health_again.get("status"), "UP", health_again)
            print(f"[EVIDENCE][D2-02②/E10] 入库 Status=503 Body={response.text[:260]} ｜ "
                  f"health Status=200 status={health.get('status')} memory={iso_agent.dump(memory)} "
                  f"｜ 二次入库 Status={again.status_code} ｜ 进程仍存活 health=200")
        finally:
            client.close()

    # ------------------------------------------------------------------ T05 空库诚实标记
    def test_05_empty_vector_store_chat_is_degraded_not_silent(self) -> None:
        """D2-04/E12：空向量库问答 -> 200 + ``citationIds=[]`` + ``degraded=true`` + ``noHits=true``。"""
        client = self.mem_agent.client()
        try:
            health = iso_agent.health(client)
            self.assertEqual(int(health.get("vectorCount") or 0), 0,
                             f"该进程入库均被拒绝，向量库应为空: {health.get('vectorCount')}")
            status, events = iso_agent.chat(client, "年假制度是什么？", top_k=3)
            self.assertEqual(status, 200, f"空库问答不得报 500: events={events}")
            result = harness.event_data(events, "result") or {}
            self.assertEqual(result.get("citationIds"), [], result)
            self.assertTrue(result.get("degraded"),
                            f"空引用时必须显式标记 degraded=true（不得静默冒充正常）: "
                            f"{iso_agent.dump(result)}")
            self.assertTrue(result.get("noHits"), f"空引用时必须标记 noHits=true: "
                                                 f"{iso_agent.dump(result)}")
            self.assertTrue(result.get("answer"), "降级答案不应为空")
            print(f"[EVIDENCE][D2-04/E12] Status=200 vectorCount=0 "
                  f"result={iso_agent.dump(result)}")
        finally:
            client.close()

    # ------------------------------------------------------------------ T06 psutil 缺失
    def test_06_psutil_missing_degrades_monitor_without_false_down(self) -> None:
        """D2-02③/E11：``psutil`` 缺失 -> ``monitor=unavailable`` / ``status=DISABLED``，不误报、不阻断。"""
        with iso_agent.IsolatedAgent(
            PORT_NO_PSUTIL, block_modules=["psutil"], name="no_psutil"
        ) as agent:
            client = agent.client()
            try:
                health = iso_agent.health(client)
                memory = (health.get("details") or {}).get("memory") or {}
                self.assertEqual(memory.get("monitor"), "unavailable", memory)
                self.assertEqual(memory.get("status"), "DISABLED", memory)
                self.assertEqual(health.get("status"), "UP", health)

                response = iso_agent.ingest_text(
                    client, harness.random_doc_id("doc_nopsutil"), BULK_TEXT
                )
                self.assertEqual(response.status_code, 200,
                                 f"psutil 缺失不得阻断入库: {response.text}")
                print(f"[EVIDENCE][D2-02③/E11] memory={iso_agent.dump(memory)} "
                      f"入库 Status=200 chunkCount="
                      f"{(response.json().get('data') or {}).get('chunkCount')}")
            finally:
                client.close()

    # ------------------------------------------------------------------ T07 编排层自愈配置
    def test_07_compose_restart_and_healthcheck_static(self) -> None:
        """D2-03①②（静态断言）：``docker compose config`` 含 restart 且网关探 ``/health``。

        本机 Docker daemon 不可用，故按 PRD D2-03 的约定只做 ``config`` 静态校验，
        不做容器级运行时自愈演练（已在报告"已知限制"中披露）。
        """
        if shutil.which("docker") is None:
            self.skipTest("docker CLI 不可用，跳过 compose 静态断言")
        proc = subprocess.run(
            ["docker", "compose", "config"],
            cwd=str(iso_agent.ROOT),
            env=iso_agent.clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0,
                         f"docker compose config 应退出码 0（无需 daemon）: {proc.stderr[-800:]}")
        services = (yaml.safe_load(proc.stdout) or {}).get("services") or {}
        for name in ("kb-agent", "kb-gateway"):
            service = services.get(name) or {}
            self.assertTrue(str(service.get("restart") or "").strip(),
                            f"{name} 必须声明非空 restart: {service}")
            self.assertTrue(service.get("healthcheck"),
                            f"{name} 必须声明 healthcheck: {service}")
        gateway_check = services["kb-gateway"]["healthcheck"].get("test")
        joined = " ".join(gateway_check) if isinstance(gateway_check, list) else str(gateway_check)
        self.assertIn("/health", joined, f"网关健康检查应以 /health 为探针: {joined}")
        print(f"[EVIDENCE][D2-03①②] docker compose config exit=0 ｜ kb-agent.restart="
              f"{services['kb-agent'].get('restart')} ｜ kb-gateway.restart="
              f"{services['kb-gateway'].get('restart')} ｜ gateway healthcheck 探针含 /health")


def _bulk_ingest_by_shared(client_proto: Any, doc_ids: Sequence[str]) -> List[int]:
    """在共享 8001 进程上并发入库（每线程独立 client，避免连接复用竞争）。"""
    def _one(doc_id: str) -> int:
        client = iso_agent.internal_client(harness.PY, timeout=60.0)
        try:
            return iso_agent.ingest_text(client, doc_id, BULK_TEXT, doc_id).status_code
        finally:
            client.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(doc_ids)) as pool:
        futures = [pool.submit(_one, doc_id) for doc_id in doc_ids]
        return [future.result(timeout=60) for future in futures]


if __name__ == "__main__":
    unittest.main(verbosity=2)
