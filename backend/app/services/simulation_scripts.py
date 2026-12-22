"""Example dialogue scripts for explicit simulation runs and lightweight phrase fallbacks."""

from __future__ import annotations

SIMULATE_SCRIPTS_ZH: dict[str, list[tuple[str, str]]] = {
    "meeting": [
        ("张经理", "先过一下仓储系统 v3.4 联调进度，本周重点是波次拣货和欧洲仓的到货预报接口。"),
        ("李敏", "后端接口和拉比特MQ异步回执已经联调完成，库存扣减加了幂等键，重复回调不会再多扣。"),
        ("王鹏", "旧款扫码枪在信号弱的时候偶尔断网，我们增加了本地缓存队列，恢复网络后按顺序补传。"),
        ("刘洋", "前端列表和筛选都已更新，我负责在周四下午前完成华东仓优A T冒烟测试。"),
    ],
    "classroom": [
        ("主讲人", "这节实训重点梳理数据库多版本并发控制和预写日志在崩溃恢复中的作用。"),
        ("助教", "实验环境已经准备好波斯特SQL测试库，大家可以在两个终端里复现读写锁竞争和死锁。"),
        ("参会成员", "在高并发更新同一批订单行时，应该怎样根据事务隔离级别权衡吞吐和一致性？"),
        ("主讲人", "推荐先对比读已提交与可重复读的加锁范围，本周五前把死锁排查实验记录提交到代码库。"),
    ],
    "interview": [
        ("张经理", "想确认一下百川服饰在多仓切换和内网部署时，最关心哪些稳定性与合规要求？"),
        ("客户代表", "首先是财务对账不能有误差，其次所有业务数据必须留在我们自己的内网机房。"),
        ("技术顾问", "我们支持私有化部署，操作日志和库存变更都会写入不可篡改的审计日志供复核。"),
        ("张经理", "好的，我们决定周三前先发一份部署清单和术语导入模板，方便你们安排试点验证。"),
    ],
    "review": [
        ("评审主持", "今天评审订单扣减与库存一致性方案，先看大促压测下的数据库行锁瓶颈。"),
        ("高伟", "热销库存编码并发扣减时容易打满波斯特SQL连接池，建议前置瑞迪斯预扣并保留异步对账。"),
        ("李敏", "回调通知和异步落库都已设计幂等键，并配置了拉比特MQ死信队列做异常重试。"),
        ("评审主持", "方案通过，请高伟在周四前补齐压测对比数据和蓝绿发布回滚预案。"),
    ],
}

SIMULATE_SCRIPTS_EN: dict[str, list[tuple[str, str]]] = {
    "meeting": [
        ("Host", "Let us review v3.4 warehouse sync readiness, focusing on wave picking and European ASN callbacks."),
        ("Backend Lead", "The RabbitMQ receipt consumer and idempotency keys are integrated, eliminating duplicate inventory deductions."),
        ("Device Lead", "Older barcode scanners occasionally drop offline, so we added a local retry queue with ordered resync."),
        ("Frontend Lead", "I will finish UAT smoke verification for the East China warehouse by Thursday afternoon."),
    ],
    "classroom": [
        ("Lecturer", "This lab covers MVCC snapshots and how write-ahead logging supports crash recovery in PostgreSQL."),
        ("Assistant", "The practice database is live, so everyone can reproduce lock contention and deadlocks across two sessions."),
        ("Attendee", "How should we balance throughput and consistency across transaction isolation levels under heavy updates?"),
        ("Lecturer", "Compare Read Committed against Repeatable Read first, and submit the deadlock analysis notes by Friday."),
    ],
    "interview": [
        ("Interviewer", "What are your top priorities for multi-warehouse rollout and on-premise deployment?"),
        ("Client Lead", "Zero reconciliation errors across currencies and keeping all order records inside our intranet."),
        ("Solutions Lead", "We support full on-premise operation with immutable audit trails on every inventory adjustment."),
        ("Interviewer", "Great, we decided to share the deployment checklist and pilot schedule by Wednesday."),
    ],
    "review": [
        ("Review Chair", "Today we review the inventory deduction design and lock contention seen in peak load tests."),
        ("Infra Lead", "Hot SKUs saturate the PostgreSQL pool, so we propose Redis reservation backed by scheduled reconciliation."),
        ("Backend Lead", "All webhooks use idempotency keys, and failed deliveries route to a RabbitMQ dead-letter queue."),
        ("Review Chair", "Approved. Please share the benchmark comparison and blue-green rollback plan by Thursday."),
    ],
}

# Lightweight phrase map used only as final safety net if llm_service cannot be imported.
BUILTIN_ZH_EN_FALLBACK: list[tuple[str, str]] = [
    ("大家好", "Hello everyone"),
    ("会议纪要", "meeting minutes"),
    ("实时同传", "live simultaneous interpretation"),
    ("实时字幕", "live captions"),
    ("语音转写", "speech transcription"),
    ("术语纠偏", "terminology correction"),
    ("术语修正", "terminology correction"),
    ("仓储系统", "WMS"),
    ("知识库", "knowledge base"),
    ("待办事项", "action items"),
    ("风险点", "risk points"),
    ("关键决议", "key decisions"),
    ("私有化部署", "private deployment"),
    ("离线降级", "offline fallback"),
    ("本周五前", "before this Friday"),
    ("周五前", "by Friday"),
    ("周三前", "by Wednesday"),
    ("周四前", "by Thursday"),
    ("明天", "tomorrow"),
    ("下周", "next week"),
    ("负责", "is responsible for"),
    ("决定", "decided to"),
    ("完成", "complete"),
    ("提交", "submit"),
    ("验证", "verify"),
]

BUILTIN_EN_ZH_FALLBACK: list[tuple[str, str]] = [
    ("Hello everyone", "大家好"),
    ("Welcome to", "欢迎来到"),
    ("Thank you for joining", "感谢参与"),
    ("meeting minutes", "会议纪要"),
    ("live captions", "实时字幕"),
    ("action items", "待办事项"),
    ("knowledge base", "知识库"),
    ("terminology correction", "术语纠偏"),
    ("offline fallback", "离线降级"),
    ("private deployment", "私有化部署"),
    ("key decisions", "关键决议"),
    ("customs clearance", "清关"),
    ("warehouse", "仓库"),
    ("risk", "风险"),
    ("by Friday", "周五前"),
    ("by Wednesday", "周三前"),
    ("by Thursday", "周四前"),
    ("next week", "下周"),
]
