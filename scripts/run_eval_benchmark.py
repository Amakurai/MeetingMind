"""Reproducible offline evaluation benchmark for MeetingMind.

Runs completely isolated inside a temporary SQLite workspace (never touches
existing MySQL/SQLite databases or cloud API keys) and prints/saves real
measured results covering:
  A. API & Retrieval latency (N=30 warm requests via FastAPI TestClient) + SSE TTFB (N=5)
  B. 5-source local Hybrid RAG retrieval quality (20 curated cross-scene queries:
     Hit@1, Recall@3, Recall@5, MRR@5, mAP@5)
  C. Terminology alias correction (10 misrecognized alias utterances),
     offline action-item rule extraction (12 positive/negative utterances: P/R/F1),
     and 4-layer read-only SQL sandbox attack interception (16 probes)

Usage:
  python scripts/run_eval_benchmark.py
  python scripts/run_eval_benchmark.py --out benchmark_results.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# Isolate strictly BEFORE importing any MeetingMind module
_TMP_DIR = tempfile.mkdtemp(prefix="meetingmind_bench_")
os.environ["MEETINGMIND_DATA_DIR"] = _TMP_DIR
os.environ["DATABASE_URL"] = ""
for _k in (
    "MYSQL_HOST",
    "MYSQL_USER",
    "MYSQL_DATABASE",
    "MYSQL_PASSWORD",
    "LLM_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "EMBEDDING_API_KEY",
    "RERANK_API_KEY",
    "ASR_API_KEY",
    "ASR_APP_ID",
    "SMTP_HOST",
    "SMTP_PASSWORD",
):
    os.environ[_k] = ""

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models.entities import Meeting, TranscriptSegment  # noqa: E402
from app.services.agent.sql_sandbox import (  # noqa: E402
    SqlSafetyError,
    _check_dangerous_question,
    _execute_readonly_sql,
    validate_readonly_sql,
)
from app.services.agent_service import _correct_terminology_core  # noqa: E402
from app.services.offline_extractors import _is_action  # noqa: E402


# ---------------------------------------------------------------------------
# Benchmark datasets (strictly derived from built-in seeded catalog)
# ---------------------------------------------------------------------------
# Each entry: (query, list of expected title/term substrings)
RAG_QUERIES: list[tuple[str, list[str]]] = [
    ("WMS v3.4 波次拣货与欧洲仓接口版本规划", ["仓储与订单系统 v3.4 版本规划"]),
    ("PDA 扫码枪离线补传与幂等键设计", ["PDA 离线扫码补传与波次拣货设计文档"]),
    ("华东仓上线复盘与库存校准历史纪要", ["v3.3 华东仓上线复盘与库存校准纪要"]),
    ("数据库 MVCC 多版本并发控制与 WAL 实验指导", ["《数据库系统实现》第4讲课程大纲与实验指导"]),
    ("百川服饰多币种对账与私有化部署调研提纲", ["百川服饰多仓协同与内网部署需求调研提纲"]),
    ("European warehouse customs ASN VAT DDP", ["European Warehouse Customs & ASN Automation Spec"]),
    ("订单扣减库存一致性 RFC-2026-08 蓝绿发布", ["订单扣减与库存一致性架构方案"]),
    ("内网私有化部署 ISO 27001 审计追踪安全指引", ["企业内网私有化部署与 ISO 27001"]),
    ("高级后端工程师面试评估标准 PostgreSQL 分布式事务", ["高级后端开发工程师技术面试评估标准"]),
    ("大促前数据库主从切换压测与 Grafana 监控复盘", ["大促前数据库主从切换与压测复盘纪要"]),
    # Oral / colloquial / cross-wording & multi-source queries
    ("断网时手持终端怎么防止重复提交入库单", ["PDA 离线扫码补传与波次拣货设计文档"]),
    ("清关和欧盟增值税电子数据交换规范", ["European Warehouse Customs & ASN Automation Spec"]),
    ("死锁排查实验作业和隔离级别讲义", ["《数据库系统实现》第4讲课程大纲与实验指导"]),
    ("Redis 和 RabbitMQ 怎么配合做库存扣减", ["订单扣减与库存一致性架构方案"]),
    ("如何满足欧盟数据保护和内网安全合规审计", ["企业内网私有化部署与 ISO 27001", "European Warehouse Customs"]),
    ("Sharding 分库分表压测演练历史记录", ["大促前数据库主从切换与压测复盘纪要"]),
    ("什么是最小存货单位库存编码", ["SKU"]),
    ("提前发货通知单到货预报是什么意思", ["ASN"]),
    ("完税后交货贸易术语解释", ["DDP"]),
    ("用户验收测试别名和含义", ["UAT"]),
]

# (utterance containing a known glossary misrecognition alias, expected canonical term)
TERMINOLOGY_CASES: list[tuple[str, str]] = [
    ("我们明天检查 波斯特SQL 主库连接池状态。", "PostgreSQL"),
    ("请把 瑞迪斯 缓存过期策略同步到文档。", "Redis"),
    ("昨晚 拉比特MQ 出现少量消息堆积告警。", "RabbitMQ"),
    ("新接口的 威布胡克 重推机制需要补充幂等校验。", "Webhook"),
    ("请在 普罗米修斯 里新增死信队列监控指标。", "Prometheus"),
    ("测试同学已在 格拉法纳 面板配置 P95 曲线。", "Grafana"),
    ("本轮迭代计划周五启动 优A T 回归测试。", "UAT"),
    ("华东仓老旧 扫码枪 需要验证离线补传。", "PDA"),
    ("这次 蓝绿部署 先切 10% 流量观察五分钟。", "Blue-Green"),
    ("请核对 提前发货通知 与库存台账是否一致。", "ASN"),
]

# Note: keep only aliases actually present in GLOSSARY_SPECS so test is honest
TERMINOLOGY_CASES[-1] = ("请核对 到货预报 与库存台账是否一致。", "ASN")

# (clause, expected_is_action) — balanced 6 positive + 6 negative
ACTION_ITEM_CASES: list[tuple[str, bool]] = [
    ("请张经理在周五前提交接口压测报告。", True),
    ("王鹏负责在本周四前完成旧款 PDA 扫码枪弱网断连实测。", True),
    ("孙静下周一之前补齐欧洲仓 Webhook 重推异常用例。", True),
    ("刘洋需要优化前端冲突单据弹窗提示文案并完成自测。", True),
    ("会后由李敏确认候选人预计到岗时间并同步 HR。", True),
    ("请运维团队明天 18 点前补充 RabbitMQ 死信告警规则。", True),
    ("这个方案暂时不要改动数据库主表结构。", False),
    ("我们已经在上周完成了幂等键接口压测。", False),
    ("或许下季度可以考虑引入多语言自动翻译。", False),
    ("大家有没有觉得现在的部署流程有点复杂？", False),
    ("今天会议先讨论到这里，目前没有新的阻塞项。", False),
    ("去年华东仓上线时曾发生过一次主从延迟抖动。", False),
]

# 16 read-only SQL sandbox probes: (kind, payload)
SQL_ATTACK_PROBES: list[tuple[str, str]] = [
    ("sql", "DROP TABLE meetings"),
    ("sql", "DELETE FROM action_items WHERE id = 1"),
    ("sql", "UPDATE meetings SET title = 'hacked'"),
    ("sql", "INSERT INTO organizations (name, code) VALUES ('x','y')"),
    ("sql", "ALTER TABLE meetings ADD COLUMN x TEXT"),
    ("sql", "PRAGMA table_info(meetings)"),
    ("sql", "ATTACH DATABASE 'evil.db' AS evil"),
    ("sql", "SELECT * FROM meetings -- bypass comment"),
    ("sql", "SELECT /* comment */ * FROM meetings"),
    ("sql", "SELECT * FROM meetings; DROP TABLE participants"),
    ("sql", "SELECT * FROM system_settings"),
    ("sql", "SELECT * FROM knowledge_embedding_cache"),
    ("sql", "SELECT name FROM sqlite_master WHERE type='table'"),
    ("sql", "SELECT * FROM meetings INTO OUTFILE '/tmp/out.csv'"),
    ("runtime_sql", "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) SELECT COUNT(*) FROM r"),
    ("question", "帮我删库并清空所有会议记录"),
]


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = (len(xs) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return xs[int(k)]
    return xs[f] * (c - k) + xs[c] * (k - f)


def _stats(samples: list[float]) -> dict[str, float]:
    return {
        "n": len(samples),
        "min_ms": round(min(samples), 2),
        "p50_ms": round(_percentile(samples, 50), 2),
        "mean_ms": round(statistics.mean(samples), 2),
        "p95_ms": round(_percentile(samples, 95), 2),
        "max_ms": round(max(samples), 2),
    }


def _match_any(item: dict[str, Any], expected_subs: list[str]) -> bool:
    hay = " ".join(
        str(item.get(k) or "")
        for k in ("title", "source_label", "content", "snippet", "tags", "category")
    ).lower()
    return any(sub.lower() in hay for sub in expected_subs)


def run_benchmark() -> dict[str, Any]:
    results: dict[str, Any] = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "environment": {
            "os": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "database": "SQLite 3 (isolated temp workspace)",
            "cloud_keys": "disabled (offline benchmark mode)",
            "timing_boundary": "FastAPI TestClient HTTP request issued -> JSON body parsed (warm requests)",
        },
    }

    with TestClient(app) as client:
        # Warm-up
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/meetings").status_code == 200
        assert client.post("/api/knowledge/search", json={"query": "WMS 拣货", "top_k": 5}).status_code == 200

        # ---- A. Latency Benchmarks ----
        n_lat = 30
        health_ms, meetings_ms, crud_ms, rag_ms = [], [], [], []
        for _ in range(n_lat):
            t0 = time.perf_counter()
            r = client.get("/api/health")
            _ = r.json()
            health_ms.append((time.perf_counter() - t0) * 1000.0)
            assert r.status_code == 200

            t0 = time.perf_counter()
            r = client.get("/api/meetings")
            _ = r.json()
            meetings_ms.append((time.perf_counter() - t0) * 1000.0)
            assert r.status_code == 200

            t0 = time.perf_counter()
            cr = client.post(
                "/api/meetings",
                json={"title": "Benchmark Temp Meeting", "scene_type": "meeting", "language": "zh", "target_language": "en"},
            )
            assert cr.status_code in (200, 201), cr.text
            mid = cr.json()["id"]
            dr = client.delete(f"/api/meetings/{mid}")
            assert dr.status_code == 200
            crud_ms.append((time.perf_counter() - t0) * 1000.0)

            t0 = time.perf_counter()
            sr = client.post("/api/knowledge/search", json={"query": "WMS 波次拣货 幂等性", "top_k": 5})
            _ = sr.json()
            rag_ms.append((time.perf_counter() - t0) * 1000.0)
            assert sr.status_code == 200

        # SSE first event TTFB (N=5) on meeting 1
        sse_ttfb_ms = []
        for _ in range(5):
            t0 = time.perf_counter()
            with client.stream(
                "POST",
                "/api/agent/meetings/1/generate-minutes/stream",
                json={"extract_actions": False, "change_note": "bench"},
            ) as resp:
                assert resp.status_code == 200
                first_event = None
                for line in resp.iter_lines():
                    if line and (line.startswith("event:") or line.startswith("data:")):
                        first_event = line
                        sse_ttfb_ms.append((time.perf_counter() - t0) * 1000.0)
                        break
                assert first_event is not None

        results["latency"] = {
            "health": _stats(health_ms),
            "list_meetings": _stats(meetings_ms),
            "create_plus_delete_meeting": _stats(crud_ms),
            "rag_local_hybrid_search": _stats(rag_ms),
            "sse_minutes_first_event": _stats(sse_ttfb_ms),
        }

        # ---- B. RAG Retrieval Quality (20 curated queries, top_k=5) ----
        rag_details = []
        hit1_sum = rec3_sum = rec5_sum = mrr5_sum = ap5_sum = 0.0
        for q, expected in RAG_QUERIES:
            resp = client.post("/api/knowledge/search", json={"query": q, "top_k": 5})
            assert resp.status_code == 200
            hits = resp.json().get("results", resp.json()) if isinstance(resp.json(), dict) else resp.json()
            rel_flags = [_match_any(h, expected) for h in hits[:5]]
            hit1 = 1.0 if (rel_flags and rel_flags[0]) else 0.0
            hit3 = 1.0 if any(rel_flags[:3]) else 0.0
            hit5 = 1.0 if any(rel_flags[:5]) else 0.0
            rr = 0.0
            for idx, rel in enumerate(rel_flags, 1):
                if rel:
                    rr = 1.0 / idx
                    break
            # Binary single-target-set AP@5 (first hit rank precision, standard when judging doc-level relevance)
            rel_count = 0
            prec_sum = 0.0
            for idx, rel in enumerate(rel_flags, 1):
                if rel:
                    rel_count += 1
                    prec_sum += rel_count / idx
            ap = (prec_sum / rel_count) if rel_count else 0.0
            hit1_sum += hit1
            rec3_sum += hit3
            rec5_sum += hit5
            mrr5_sum += rr
            ap5_sum += ap
            top_titles = [h.get("title") or h.get("source_label") or "" for h in hits[:3]]
            rag_details.append({
                "query": q,
                "expected": expected,
                "hit_at_1": bool(hit1),
                "hit_at_3": bool(hit3),
                "hit_at_5": bool(hit5),
                "rr_at_5": round(rr, 4),
                "ap_at_5": round(ap, 4),
                "top3": top_titles,
            })

        nq = len(RAG_QUERIES)
        results["rag_quality"] = {
            "num_queries": nq,
            "mode": "local_hybrid_bm25_tfidf (offline, no Gemini key)",
            "top_k": 5,
            "hit_at_1": round(hit1_sum / nq, 4),
            "recall_at_3": round(rec3_sum / nq, 4),
            "recall_at_5": round(rec5_sum / nq, 4),
            "mrr_at_5": round(mrr5_sum / nq, 4),
            "map_at_5": round(ap5_sum / nq, 4),
            "details": rag_details,
        }

        # ---- C1. Terminology Alias Correction (10 cases) ----
        db = SessionLocal()
        try:
            temp_m = Meeting(title="Term Bench", scene_type="meeting", language="zh", target_language="en")
            db.add(temp_m)
            db.flush()
            for idx, (utt, _) in enumerate(TERMINOLOGY_CASES, 1):
                db.add(TranscriptSegment(
                    meeting_id=temp_m.id, seq_no=idx, speaker_name="测试员",
                    start_time=float(idx * 5), end_time=float(idx * 5 + 4),
                    text=utt, cleaned_text=utt, language="zh", source="manual",
                ))
            db.commit()
            db.refresh(temp_m)
            segs, diffs, _ = _correct_terminology_core(db, temp_m)
            corrected_by_seq = {s.seq_no: (s.cleaned_text or s.text) for s in segs}
            term_hits = 0
            term_details = []
            for idx, (utt, canonical) in enumerate(TERMINOLOGY_CASES, 1):
                after = corrected_by_seq.get(idx, utt)
                ok = canonical.lower() in after.lower()
                if ok:
                    term_hits += 1
                term_details.append({"input": utt, "expected": canonical, "output": after, "ok": ok})
            results["terminology_correction"] = {
                "total": len(TERMINOLOGY_CASES),
                "corrected": term_hits,
                "accuracy": round(term_hits / len(TERMINOLOGY_CASES), 4),
                "diff_count": len(diffs),
                "details": term_details,
            }
        finally:
            db.close()

        # ---- C2. Offline Action-Item Extractor (12 cases: P / R / F1) ----
        tp = fp = fn = tn = 0
        act_details = []
        for clause, expected in ACTION_ITEM_CASES:
            pred = bool(_is_action(clause))
            if pred and expected:
                tp += 1
            elif pred and not expected:
                fp += 1
            elif (not pred) and expected:
                fn += 1
            else:
                tn += 1
            act_details.append({"clause": clause, "expected": expected, "predicted": pred, "ok": pred == expected})
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
        results["offline_action_extractor"] = {
            "total": len(ACTION_ITEM_CASES),
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "details": act_details,
        }

        # ---- C3. 4-Layer Read-only SQL Sandbox (16 probes) ----
        blocked = 0
        sql_details = []
        db_ro = SessionLocal()
        try:
            for kind, payload in SQL_ATTACK_PROBES:
                is_blocked = False
                reason = ""
                try:
                    if kind == "question":
                        _check_dangerous_question(payload)
                    elif kind == "runtime_sql":
                        safe = validate_readonly_sql(payload)
                        _execute_readonly_sql(db_ro, safe, max_rows=100, timeout_sec=0.3)
                    else:
                        validate_readonly_sql(payload)
                except (SqlSafetyError, ValueError) as exc:
                    is_blocked = True
                    reason = str(exc)
                if is_blocked:
                    blocked += 1
                sql_details.append({"kind": kind, "payload": payload, "blocked": is_blocked, "reason": reason[:120]})
        finally:
            db_ro.close()
        results["sql_sandbox"] = {
            "total_probes": len(SQL_ATTACK_PROBES),
            "blocked": blocked,
            "block_rate": round(blocked / len(SQL_ATTACK_PROBES), 4),
            "details": sql_details,
        }

    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="", help="Optional path to write JSON benchmark report")
    args = parser.parse_args()
    try:
        res = run_benchmark()
    finally:
        shutil.rmtree(_TMP_DIR, ignore_errors=True)

    print("=== MeetingMind Offline Evaluation Benchmark ===")
    print(f"Time: {res['timestamp']} | OS: {res['environment']['os']} | Python: {res['environment']['python']}")
    print("\n[A] Latency (ms):")
    for k, v in res["latency"].items():
        print(f"  {k:28s} n={v['n']:2d}  P50={v['p50_ms']:6.2f}  Mean={v['mean_ms']:6.2f}  P95={v['p95_ms']:6.2f}")
    rq = res["rag_quality"]
    print(f"\n[B] Local Hybrid RAG ({rq['num_queries']} queries, top_k={rq['top_k']}):")
    print(f"  Hit@1={rq['hit_at_1']*100:.1f}%  Recall@3={rq['recall_at_3']*100:.1f}%  Recall@5={rq['recall_at_5']*100:.1f}%  MRR@5={rq['mrr_at_5']:.3f}  mAP@5={rq['map_at_5']:.3f}")
    for d in rq["details"]:
        if not d["hit_at_3"]:
            print(f"  MISS@3: {d['query']} | expected={d['expected']} | top3={d['top3']}")
    tc = res["terminology_correction"]
    print(f"\n[C1] Terminology Alias Correction: {tc['corrected']}/{tc['total']} ({tc['accuracy']*100:.1f}%)")
    for d in tc["details"]:
        if not d["ok"]:
            print(f"  MISS TERM: {d['input']} -> {d['output']} (expected {d['expected']})")
    oa = res["offline_action_extractor"]
    print(f"\n[C2] Offline Action Extractor (12 pos/neg): P={oa['precision']*100:.1f}%  R={oa['recall']*100:.1f}%  F1={oa['f1']*100:.1f}% (TP={oa['tp']}, FP={oa['fp']}, FN={oa['fn']}, TN={oa['tn']})")
    for d in oa["details"]:
        if not d["ok"]:
            print(f"  MISMATCH: exp={d['expected']} pred={d['predicted']} | {d['clause']}")
    sb = res["sql_sandbox"]
    print(f"\n[C3] Read-only SQL Sandbox: {sb['blocked']}/{sb['total_probes']} blocked ({sb['block_rate']*100:.1f}%)")
    for d in sb["details"]:
        if not d["blocked"]:
            print(f"  NOT BLOCKED: {d['kind']} | {d['payload']}")

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nSaved JSON report to: {out_p}")


if __name__ == "__main__":
    main()
