"""Reference catalogs for initial MeetingMind workspaces (organizations, rooms, people, templates, glossary, docs)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

ORGANIZATION_SPECS: list[dict[str, Any]] = [
    {
        "code": "LT-HQ",
        "name": "联拓软件有限公司",
        "description": "面向零售与制造业提供跨境电商 ERP、订单管理与供应链协同软件",
        "days_ago": 90,
        "updated_days_ago": 5,
    },
    {
        "code": "LT-RD",
        "name": "产品与研发部",
        "parent_code": "LT-HQ",
        "description": "负责订单中心、仓储管理系统（WMS）、PDA 终端及开放平台研发",
        "days_ago": 80,
        "updated_days_ago": 3,
    },
    {
        "code": "ENG-TRAIN",
        "name": "工程实训中心",
        "parent_code": "LT-HQ",
        "description": "负责数据库系统、分布式事务与工程实践课程及新员工技术培训",
        "days_ago": 60,
        "updated_days_ago": 2,
    },
    {
        "code": "EU-OPS",
        "name": "欧洲仓配与本地化交付组",
        "parent_code": "LT-HQ",
        "description": "负责鹿特丹与法兰克福海外仓系统对接、清关单据与承运商时效跟进",
        "days_ago": 50,
        "updated_days_ago": 1,
    },
    {
        "code": "LT-INFRA",
        "name": "基础平台与运维部",
        "parent_code": "LT-HQ",
        "description": "负责数据库高可用、消息队列、监控告警、发布流程与故障演练",
        "days_ago": 48,
        "updated_days_ago": 1,
    },
]

ROOM_SPECS: list[dict[str, Any]] = [
    {
        "name": "3楼 大会议室 301",
        "location": "A座 3层 东侧",
        "capacity": 20,
        "equipment": "双屏投影, 全向会议麦克风, 远程视频终端, 白板",
        "status": "available",
        "org_code": "LT-RD",
        "days_ago": 60,
    },
    {
        "name": "5楼 研发讨论间 502",
        "location": "A座 5层 研发区",
        "capacity": 10,
        "equipment": "75寸触控屏, 桌面拾音麦, 千兆有线网络",
        "status": "occupied",
        "org_code": "LT-RD",
        "days_ago": 55,
    },
    {
        "name": "实训楼阶梯教室 204",
        "location": "软件园实训楼 2层",
        "capacity": 120,
        "equipment": "双路录播, 无线领夹麦, 字幕投影大屏",
        "status": "available",
        "org_code": "ENG-TRAIN",
        "days_ago": 45,
    },
    {
        "name": "10楼 客户接待室 1002",
        "location": "总部 10层 访客区",
        "capacity": 8,
        "equipment": "降噪拾音器, 4K视频会议终端, 无线投屏",
        "status": "available",
        "org_code": "LT-HQ",
        "days_ago": 40,
    },
    {
        "name": "国际视频会议室 405",
        "location": "A座 4层",
        "capacity": 24,
        "equipment": "双屏同声字幕显示, 吸顶阵列麦, 跨国会议桥接",
        "status": "available",
        "org_code": "EU-OPS",
        "days_ago": 35,
    },
    {
        "name": "6楼 架构评审室 608",
        "location": "A座 6层 平台区",
        "capacity": 14,
        "equipment": "双电子白板屏, 监控大屏, 桌面拾音麦",
        "status": "occupied",
        "org_code": "LT-INFRA",
        "days_ago": 30,
    },
]

PARTICIPANT_SPECS: list[dict[str, Any]] = [
    {
        "key": "zhang",
        "name": "张磊",
        "email": "lei.zhang@liantuo-soft.cn",
        "role_title": "产品经理",
        "department": "产品部",
        "aliases": "张经理,Lei,Leo Zhang,张磊",
        "expertise": "WMS,波次拣货,PRD需求规划,客户验收UAT",
        "org_code": "LT-RD",
    },
    {
        "key": "li",
        "name": "李敏",
        "email": "min.li@liantuo-soft.cn",
        "role_title": "后端架构师",
        "department": "研发部",
        "aliases": "敏姐,Min,Mina Li,李架构",
        "expertise": "PostgreSQL,RabbitMQ,幂等性设计,ERP接口集成",
        "org_code": "LT-RD",
    },
    {
        "key": "wang",
        "name": "王鹏",
        "email": "peng.wang@liantuo-soft.cn",
        "role_title": "终端与设备研发",
        "department": "移动设备组",
        "aliases": "鹏哥,Peng,Paul Wang,王工",
        "expertise": "PDA手持终端,离线扫码补传,条码核验,蓝牙打印",
        "org_code": "LT-RD",
    },
    {
        "key": "liu",
        "name": "刘洋",
        "email": "yang.liu@liantuo-soft.cn",
        "role_title": "前端技术负责人",
        "department": "前端工程组",
        "aliases": "刘主管,Yang,Owen Liu,刘洋",
        "expertise": "React,TypeScript,复杂表格交互,实时状态同步",
        "org_code": "LT-RD",
    },
    {
        "key": "sun",
        "name": "孙静",
        "email": "jing.sun@liantuo-soft.cn",
        "role_title": "测试负责人",
        "department": "质量保障部",
        "aliases": "静姐,Jing,Jane Sun,孙工",
        "expertise": "接口回归测试,压测验收,UAT用例管理,缺陷跟踪",
        "org_code": "LT-RD",
    },
    {
        "key": "yang",
        "name": "杨建国",
        "email": "jg.yang@eng-train.edu.cn",
        "role_title": "数据库课程主讲 / 副教授",
        "department": "软件工程实训组",
        "aliases": "杨副教授,Prof. Yang,Jianguo Yang",
        "expertise": "数据库内核,MVCC,WAL日志,事务隔离与死锁分析",
        "org_code": "ENG-TRAIN",
    },
    {
        "key": "zheng",
        "name": "郑凯",
        "email": "kai.zheng@eng-train.edu.cn",
        "role_title": "实验课程助教",
        "department": "软件工程实训组",
        "aliases": "郑凯,Kai,Kevin Zheng",
        "expertise": "PostgreSQL实验,SQL调优,脚本评测",
        "org_code": "ENG-TRAIN",
    },
    {
        "key": "ma",
        "name": "马军",
        "email": "jun.ma@baichuan-apparel.cn",
        "role_title": "供应链总监（企业客户）",
        "department": "百川服饰供应链中心",
        "aliases": "马总,Jun,Mark Ma,马军",
        "expertise": "多仓协同,多币种财务对账,内网私有化部署",
        "org_code": "LT-HQ",
    },
    {
        "key": "david",
        "name": "David Miller",
        "email": "david.miller@eu-ops.liantuo-soft.eu",
        "role_title": "Europe Operations Manager",
        "department": "Rotterdam Hub",
        "aliases": "David,Miller,大卫",
        "expertise": "Warehouse Operations,Carrier SLA,ASN,Fulfillment",
        "org_code": "EU-OPS",
    },
    {
        "key": "hannah",
        "name": "Hannah Brooks",
        "email": "hannah.brooks@eu-ops.liantuo-soft.eu",
        "role_title": "Logistics & Customs Lead",
        "department": "Frankfurt Hub",
        "aliases": "Hannah,Brooks,汉娜",
        "expertise": "Customs Clearance,VAT Invoice,DDP,EDI",
        "org_code": "EU-OPS",
    },
    {
        "key": "gao",
        "name": "高伟",
        "email": "wei.gao@liantuo-soft.cn",
        "role_title": "运维与数据库负责人",
        "department": "基础平台部",
        "aliases": "伟哥,Wei,Will Gao,高工",
        "expertise": "PostgreSQL高可用,Redis,Prometheus,Grafana,蓝绿发布",
        "org_code": "LT-INFRA",
    },
    {
        "key": "wu",
        "name": "吴婷",
        "email": "ting.wu@applicant-mail.cn",
        "role_title": "高级后端开发工程师（候选人）",
        "department": "外部候选人",
        "aliases": "吴婷,Ting,Tina Wu",
        "expertise": "分布式事务,分库分表,消息队列可靠性,性能调优",
        "org_code": "LT-RD",
    },
]

TEMPLATE_SPECS: list[dict[str, Any]] = [
    {
        "key": "weekly",
        "name": "产品迭代周会模板",
        "scene_type": "meeting",
        "description": "适用于研发与产品团队例会，沉淀本周进度、联调阻塞、决议及下周待办。",
        "sections": [
            {"key": "overview", "title": "版本目标与核心进展", "description": "本周里程碑完成情况"},
            {"key": "updates", "title": "模块联调与问题讨论", "description": "后端、终端、前端与测试关键进展"},
            {"key": "decisions", "title": "关键决议事项", "description": "已确认的范围、排期与发布策略"},
            {"key": "risks", "title": "风险点与阻塞项", "description": "依赖风险、现场异常与缓解预案"},
            {"key": "action_items", "title": "行动项与责任人", "description": "可执行任务、负责人及截止日期"},
        ],
        "prompt_instructions": "输出客观精炼的中文工作纪要，保留关键指标、责任人与截止日期，区分已确认决议与待跟进风险。",
        "is_default": True,
    },
    {
        "key": "classroom",
        "name": "课程与技术培训笔记模板",
        "scene_type": "classroom",
        "description": "适用于专业课程、内训讲座与实验辅导，梳理概念脉络、问答精华与课后实验。",
        "sections": [
            {"key": "theme", "title": "主题与知识脉络", "description": "本节议题与前置知识衔接"},
            {"key": "concepts", "title": "核心概念与机制解析", "description": "关键原理、数据结构与适用场景"},
            {"key": "qa", "title": "问答与讨论记录", "description": "典型问题与现场解答"},
            {"key": "homework", "title": "实验任务与提交要求", "description": "实验步骤、评测方式及截止时间"},
        ],
        "prompt_instructions": "按清晰的技术讲义风格整理内容，准确保留英文缩写与专有名词，突出原理对比与实验要求。",
        "is_default": True,
    },
    {
        "key": "interview",
        "name": "企业客户需求访谈模板",
        "scene_type": "interview",
        "description": "适用于 B2B 客户调研与方案沟通，提炼业务痛点、合规约束、试点范围及后续跟进。",
        "sections": [
            {"key": "profile", "title": "客户背景与业务规模", "description": "仓库分布、单量规模与现有系统"},
            {"key": "pain_points", "title": "核心痛点与需求优先级", "description": "现状问题与期望改进目标"},
            {"key": "compliance", "title": "部署与合规要求", "description": "内网部署、审计日志与数据留存约束"},
            {"key": "next_steps", "title": "试点验证与跟进计划", "description": "下一步资料交付、POC 范围与责任人"},
        ],
        "prompt_instructions": "忠实还原客户提出的具体业务约束与验收标准，明确下一步对接事项与时间表。",
        "is_default": True,
    },
    {
        "key": "review",
        "name": "技术方案评审模板",
        "scene_type": "meeting",
        "description": "适用于 RFC 与系统架构评审，覆盖方案边界、权衡取舍、压测指标与上线检查清单。",
        "sections": [
            {"key": "goals", "title": "评审目标与系统边界", "description": "改动范围与 SLA 指标"},
            {"key": "architecture", "title": "核心设计与数据流", "description": "并发控制、消息链路与存储选型"},
            {"key": "tradeoffs", "title": "方案权衡与评审意见", "description": "替代方案对比及遗留顾虑"},
            {"key": "checklist", "title": "上线前检查清单", "description": "监控告警、压测与回滚预案"},
        ],
        "prompt_instructions": "保持工程严谨性，清晰记录性能瓶颈、故障降级策略、回滚条件与责任人。",
        "is_default": False,
    },
    {
        "key": "bilingual_ops",
        "name": "跨国业务双语周会模板",
        "scene_type": "meeting",
        "description": "适用于跨时区多语言团队例会，支持中英双语摘要、KPI 追踪与异常升级。",
        "sections": [
            {"key": "overview", "title": "Weekly Metrics & Status", "description": "Core SLA and throughput summary"},
            {"key": "exceptions", "title": "Exceptions & Customs Updates", "description": "Regional blockers and invoice issues"},
            {"key": "decisions", "title": "Agreed Decisions", "description": "Policy and automation decisions"},
            {"key": "actions", "title": "Action Items & Owners", "description": "Owners and due dates across hubs"},
        ],
        "prompt_instructions": "保持双语术语一致（保留 ASN、VAT、SLA、DDP 等标准缩写），清晰列出责任站点与完成时间。",
        "is_default": False,
    },
    {
        "key": "hiring",
        "name": "技术招聘面试评估模板",
        "scene_type": "interview",
        "description": "适用于中高级研发岗位面试复盘，记录项目深度、系统设计、亮点风险与录用建议。",
        "sections": [
            {"key": "profile", "title": "候选人背景概述", "description": "过往经历与岗位匹配度"},
            {"key": "tech_depth", "title": "技术深度与系统设计", "description": "数据库、高并发与稳定性实践考察"},
            {"key": "highlights_risks", "title": "突出优势与待核查项", "description": "客观记录亮点表现与潜在关注点"},
            {"key": "recommendation", "title": "综合评定与后续流程", "description": "录用建议、入职时间与 HR 跟进"},
        ],
        "prompt_instructions": "依据候选人实际作答给出客观评语与可核查证据，避免主观臆测。",
        "is_default": False,
    },
]

GLOSSARY_SPECS: list[dict[str, Any]] = [
    # --- 供应链与仓储 (8) ---
    {
        "source_term": "WMS",
        "target_term": "仓储管理系统",
        "category": "供应链与仓储",
        "aliases": "仓储系统,W M S,wms",
        "description": "Warehouse Management System，管理入库、库位、波次拣货、复核打包与出库。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "SKU",
        "target_term": "最小存货单位",
        "category": "供应链与仓储",
        "aliases": "库存编码,S K U,sku",
        "description": "Stock Keeping Unit，用于唯一标识颜色、尺码等规格级别的商品库存单元。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "ERP",
        "target_term": "企业资源计划系统",
        "category": "供应链与仓储",
        "aliases": "E R P,企业资源系统,erp",
        "description": "Enterprise Resource Planning，统筹采购、销售、库存与财务核算。",
        "org_code": "LT-HQ",
    },
    {
        "source_term": "ASN",
        "target_term": "提前发货通知单",
        "category": "供应链与仓储",
        "aliases": "到货预报,A S N,asn",
        "description": "Advance Shipping Notice，提前向目的仓同步在途包裹清单与预计到达时间。",
        "org_code": "EU-OPS",
    },
    {
        "source_term": "SLA",
        "target_term": "服务等级协议",
        "category": "供应链与仓储",
        "aliases": "S L A,时效协议,sla",
        "description": "Service Level Agreement，约定承运商签收时效或系统可用率指标。",
        "org_code": "LT-HQ",
    },
    {
        "source_term": "POD",
        "target_term": "签收证明",
        "category": "供应链与仓储",
        "aliases": "P O D,妥投凭证,pod",
        "description": "Proof of Delivery，尾程派送完成后由收件方确认的签收凭证。",
        "org_code": "EU-OPS",
    },
    {
        "source_term": "DDP",
        "target_term": "完税后交货",
        "category": "供应链与仓储",
        "aliases": "D D P,ddp",
        "description": "Delivered Duty Paid，卖方承担跨境运输、清关及税费直至送达指定地点。",
        "org_code": "EU-OPS",
    },
    {
        "source_term": "PDA",
        "target_term": "手持扫码终端",
        "category": "供应链与仓储",
        "aliases": "P D A,扫码枪,pda",
        "description": "库内作业人员用于拣货、盘点与条码核验的移动手持终端。",
        "org_code": "LT-RD",
    },
    # --- 后端与数据库 (8) ---
    {
        "source_term": "PostgreSQL",
        "target_term": "PostgreSQL 关系数据库",
        "category": "后端与数据库",
        "aliases": "波斯特SQL,PG数据库,postgres,postgresql",
        "description": "支持丰富索引、JSONB 与严格 ACID 事务的开源关系型数据库。",
        "org_code": "LT-INFRA",
    },
    {
        "source_term": "Redis",
        "target_term": "Redis 内存数据库",
        "category": "后端与数据库",
        "aliases": "瑞迪斯,redis",
        "description": "用于热点缓存、分布式锁与高并发库存预扣的内存键值存储。",
        "org_code": "LT-INFRA",
    },
    {
        "source_term": "RabbitMQ",
        "target_term": "RabbitMQ 消息队列",
        "category": "后端与数据库",
        "aliases": "拉比特MQ,rabbit mq,rabbitmq",
        "description": "支持确认机制、延迟重试与死信队列的异步消息中间件。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "MVCC",
        "target_term": "多版本并发控制",
        "category": "后端与数据库",
        "aliases": "M V C C,多版本并发控制,mvcc",
        "description": "Multi-Version Concurrency Control，通过行版本快照避免读写互相阻塞。",
        "org_code": "ENG-TRAIN",
    },
    {
        "source_term": "WAL",
        "target_term": "预写式日志",
        "category": "后端与数据库",
        "aliases": "W A L,预写日志,wal",
        "description": "Write-Ahead Logging，在数据页落盘前先顺序写日志以保证持久性与崩溃恢复。",
        "org_code": "ENG-TRAIN",
    },
    {
        "source_term": "Idempotency",
        "target_term": "幂等性",
        "category": "后端与数据库",
        "aliases": "幂等键,幂等性,idempotency",
        "description": "保证同一业务请求重试一次与多次执行产生的最终状态一致。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "Deadlock",
        "target_term": "数据库死锁",
        "category": "后端与数据库",
        "aliases": "死锁,死锁排查,deadlock",
        "description": "两个及以上事务互相持有对方等待的行锁导致的循环阻塞状态。",
        "org_code": "ENG-TRAIN",
    },
    {
        "source_term": "Sharding",
        "target_term": "分库分表",
        "category": "后端与数据库",
        "aliases": "数据库分片,sharding",
        "description": "按租户、时间或订单号将大表水平拆分至多个数据库节点以分散写入压力。",
        "org_code": "LT-INFRA",
    },
    # --- 接口与运维 (6) ---
    {
        "source_term": "Webhook",
        "target_term": "事件回调接口",
        "category": "接口与运维",
        "aliases": "威布胡克,web hook,webhook",
        "description": "当订单状态或物流轨迹变更时，主动向订阅方推送 HTTP 回调通知。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "OAuth2",
        "target_term": "开放授权协议 2.0",
        "category": "接口与运维",
        "aliases": "OAuth 2.0,oauth2",
        "description": "用于开放平台与第三方 ERP 接口安全鉴权的授权框架。",
        "org_code": "LT-INFRA",
    },
    {
        "source_term": "Prometheus",
        "target_term": "Prometheus 指标监控",
        "category": "接口与运维",
        "aliases": "普罗米修斯,prometheus",
        "description": "采集服务延迟、连接池与队列积压等时序指标并触发告警。",
        "org_code": "LT-INFRA",
    },
    {
        "source_term": "Grafana",
        "target_term": "Grafana 可视化看板",
        "category": "接口与运维",
        "aliases": "格拉法纳,grafana",
        "description": "用于展示业务吞吐、数据库负载与告警状态的监控面板。",
        "org_code": "LT-INFRA",
    },
    {
        "source_term": "Blue-Green",
        "target_term": "蓝绿发布",
        "category": "接口与运维",
        "aliases": "蓝绿部署,blue green",
        "description": "维护新旧两套生产环境，验证通过后一次性切流并支持快速回退。",
        "org_code": "LT-INFRA",
    },
    {
        "source_term": "EDI",
        "target_term": "电子数据交换",
        "category": "接口与运维",
        "aliases": "E D I,edi",
        "description": "Electronic Data Interchange，海外仓与物流承运商常用的标准报文格式。",
        "org_code": "EU-OPS",
    },
    # --- 财务与合规 (5) ---
    {
        "source_term": "VAT",
        "target_term": "增值税",
        "category": "财务与合规",
        "aliases": "V A T,增值税发票,vat",
        "description": "Value-Added Tax，欧洲跨境进口清关与本地销售必须核验的税务编号与发票。",
        "org_code": "EU-OPS",
    },
    {
        "source_term": "ISO 27001",
        "target_term": "信息安全管理体系标准",
        "category": "财务与合规",
        "aliases": "ISO27001,iso 27001",
        "description": "规范企业信息安全制度、访问控制、日志审计与灾备要求的国际标准。",
        "org_code": "LT-HQ",
    },
    {
        "source_term": "GDPR",
        "target_term": "欧盟通用数据保护条例",
        "category": "财务与合规",
        "aliases": "G D P R,gdpr",
        "description": "规范收件人姓名、地址与联系方式等个人数据最小化与脱敏留存。",
        "org_code": "EU-OPS",
    },
    {
        "source_term": "On-Premise",
        "target_term": "本地私有化部署",
        "category": "财务与合规",
        "aliases": "内网私有化,on premise,on-prem",
        "description": "软件、录音与数据库均运行在客户自有内网服务器，数据不离开客户机房。",
        "org_code": "LT-HQ",
    },
    {
        "source_term": "Audit Trail",
        "target_term": "审计追踪日志",
        "category": "财务与合规",
        "aliases": "审计日志,audit trail",
        "description": "完整留存库存变更、纪要修订与配置修改记录，支持事后追溯。",
        "org_code": "LT-HQ",
    },
    # --- 研发协作 (5) ---
    {
        "source_term": "Reconciliation",
        "target_term": "账务与库存对账",
        "category": "研发协作",
        "aliases": "对账单,库存对账,reconciliation",
        "description": "周期性比对订单流水、实物库存与财务结算数据，发现差异自动告警。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "PRD",
        "target_term": "产品需求文档",
        "category": "研发协作",
        "aliases": "P R D,需求文档,prd",
        "description": "Product Requirements Document，明确功能范围、业务规则与上线里程碑。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "UAT",
        "target_term": "用户验收测试",
        "category": "研发协作",
        "aliases": "优A T,U A T,uat",
        "description": "User Acceptance Testing，上线前由业务方或测试负责人按真实单据验收。",
        "org_code": "LT-RD",
    },
    {
        "source_term": "POC",
        "target_term": "概念验证试点",
        "category": "研发协作",
        "aliases": "P O C,试点验证,poc",
        "description": "Proof of Concept，正式采购前在客户实际单据与网络环境下小范围试运行。",
        "org_code": "LT-HQ",
    },
    {
        "source_term": "RCA",
        "target_term": "故障根因分析",
        "category": "研发协作",
        "aliases": "R C A,根因分析,rca",
        "description": "Root Cause Analysis，复盘线上故障的触发条件、影响范围与整改措施。",
        "org_code": "LT-INFRA",
    },
]


def build_knowledge_document_specs(now: datetime) -> list[dict[str, Any]]:
    return [
        {
            "title": "仓储与订单系统 v3.4 版本规划（PRD）",
            "category": "project_doc",
            "org_code": "LT-RD",
            "content": (
                "# 仓储与订单系统 v3.4 版本规划\n\n"
                "## 1. 本期目标\n"
                "面向华东仓与欧洲两处海外仓上线新版波次拣货、条码核验及 ASN 到货预报自动回传能力，"
                "减少漏扫与重复发货，将旺季日均处理上限提升至 80,000 单。\n\n"
                "## 2. 关键交付指标\n"
                "- WMS 出库复核接口 P95 响应时间 < 300ms。\n"
                "- PDA 断网期间支持缓存最多 2,000 条扫码事件，恢复网络后按时间戳补传且保证幂等。\n"
                "- 欧洲仓 ASN 回执通过 RabbitMQ 异步消费，失败消息自动进入死信队列并触发告警。\n\n"
                "## 3. 里程碑窗口\n"
                "周四完成华东仓 UAT 冒烟验证，周五 18:00 封板并输出版本发布清单。"
            ),
            "tags": "PRD,v3.4,WMS,波次拣货,UAT",
            "source_filename": "wms_v3_4_prd.md",
            "created_at": now - timedelta(days=20),
            "updated_at": now - timedelta(days=4),
        },
        {
            "title": "PDA 离线扫码补传与波次拣货设计文档",
            "category": "project_doc",
            "org_code": "LT-RD",
            "content": (
                "# PDA 离线扫码补传设计说明\n\n"
                "## 现场背景\n"
                "仓库深处货架区域偶发 Wi-Fi 切换丢包，旧款扫码枪在断网后会直接报错并要求人工重扫。\n\n"
                "## 方案要点\n"
                "1. 终端本地使用 SQLite 队列持久化待传事件，每条记录附带设备编号与客户端幂等键。\n"
                "2. 网络恢复后按批次回放至 WMS 后端，服务端基于幂等键去重并校验 SKU 当前状态。\n"
                "3. 针对冲突单据（如已被取消的波次）在界面标红并转交班组长人工复核。"
            ),
            "tags": "PDA,离线补传,WMS,幂等性,SKU",
            "source_filename": "pda_offline_resync_design.md",
            "created_at": now - timedelta(days=15),
            "updated_at": now - timedelta(days=3),
        },
        {
            "title": "【历史纪要】v3.3 华东仓上线复盘与库存校准纪要",
            "category": "historical_minutes",
            "org_code": "LT-RD",
            "content": (
                "# v3.3 华东仓上线复盘纪要\n\n"
                "参会人：张磊、李敏、王鹏、孙静\n\n"
                "## 复盘结论\n"
                "1. 上线首周整体订单履约稳定，但大促夜班出现两次因重复点击复核导致的重复扣减，随后已在接口层补齐幂等键校验。\n"
                "2. 库存校准任务从每小时改为每 15 分钟增量对账，异常差异会在 5 分钟内推送至值班群。\n"
                "3. 下个版本（v3.4）优先解决旧款扫码枪弱网断连与欧洲仓 ASN 回调延迟问题。"
            ),
            "tags": "历史纪要,华东仓,复盘,对账,幂等性",
            "source_filename": "minutes_v3_3_east_warehouse_retro.md",
            "created_at": now - timedelta(days=12),
            "updated_at": now - timedelta(days=12),
        },
        {
            "title": "《数据库系统实现》第4讲课程大纲与实验指导",
            "category": "reference",
            "org_code": "ENG-TRAIN",
            "content": (
                "# 数据库系统实现（工程实训课）\n\n"
                "主讲：杨建国副教授 | 助教：郑凯\n\n"
                "## 第 4 讲：MVCC、事务隔离级别与死锁排查\n"
                "1. PostgreSQL 中 xmin / xmax 行版本与可见性判断规则。\n"
                "2. Read Committed 与 Repeatable Read 在并发更新下的快照差异与幻读行为。\n"
                "3. WAL 预写日志如何确保事务提交的持久性及崩溃后的重放恢复。\n"
                "4. 使用 `pg_locks` 与 `pg_stat_activity` 定位循环等待导致的死锁。\n\n"
                "## 课后实验\n"
                "在测试库中用两个会话复现交叉更新死锁，导出锁等待截图并提交分析报告。"
            ),
            "tags": "数据库,MVCC,WAL,死锁,PostgreSQL",
            "source_filename": "db_internals_lec4_lab.md",
            "created_at": now - timedelta(days=10),
            "updated_at": now - timedelta(days=2),
        },
        {
            "title": "百川服饰多仓协同与内网部署需求调研提纲",
            "category": "reference",
            "org_code": "LT-HQ",
            "content": (
                "# 百川服饰客户背景与需求提纲\n\n"
                "客户对接人：马军（供应链总监）\n\n"
                "## 业务现状\n"
                "1. 目前国内 4 个分仓与欧洲 2 个合作仓并行发货，跨月需要手工核对人民币、欧元和英镑三类对账单，财务每月初耗时约两天。\n"
                "2. 内部安全制度要求所有订单明细、客户地址和会议录音均留在自有内网机房，支持 On-Premise 私有化部署。\n"
                "3. 关键操作和纪要修订需保留完整 Audit Trail 审计追踪日志，满足年度内审抽查。\n"
                "4. 计划先在华东仓与财务结算组开展两周 POC 试点验证。"
            ),
            "tags": "企业客户,百川服饰,多币种对账,私有化部署,POC",
            "source_filename": "baichuan_requirements_brief.md",
            "created_at": now - timedelta(days=7),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "European Warehouse Customs & ASN Automation Spec",
            "category": "project_doc",
            "org_code": "EU-OPS",
            "content": (
                "# European Hub Customs & ASN Automation\n\n"
                "## Scope\n"
                "Covers inbound shipments arriving at the Rotterdam and Frankfurt hubs under DDP terms.\n\n"
                "## Key Requirements\n"
                "- Validate supplier VAT invoices and HS codes automatically before submitting EDI ASN messages.\n"
                "- Track carrier SLA milestones from port release to POD capture; escalate delays over 24 hours.\n"
                "- Mask recipient personal fields in archived logs to comply with GDPR retention rules."
            ),
            "tags": "EU-OPS,ASN,VAT,DDP,EDI,GDPR",
            "source_filename": "eu_customs_asn_spec.md",
            "created_at": now - timedelta(days=9),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "订单扣减与库存一致性架构方案（RFC-2026-08）",
            "category": "project_doc",
            "org_code": "LT-INFRA",
            "content": (
                "# RFC-2026-08：订单扣减与库存一致性方案\n\n"
                "## 架构目标\n"
                "- 支撑促销峰值 12,000 TPS 扣减请求，超卖率为 0，数据库主库 CPU 控制在 70% 以下。\n\n"
                "## 设计要点\n"
                "1. 热销 SKU 先走 Redis 原子脚本预扣，再通过 RabbitMQ 异步写入 PostgreSQL 订单库。\n"
                "2. 所有消费端和 Webhook 回调强制校验幂等键，异常消息进入死信队列并由值班任务重放。\n"
                "3. 通过 Prometheus + Grafana 监控队列积压、连接池占用及主从复制延迟，发布严格走 Blue-Green 蓝绿切流。"
            ),
            "tags": "RFC-2026-08,Redis,RabbitMQ,PostgreSQL,蓝绿发布",
            "source_filename": "rfc_2026_08_inventory_consistency.md",
            "created_at": now - timedelta(days=8),
            "updated_at": now - timedelta(days=2),
        },
        {
            "title": "企业内网私有化部署与 ISO 27001 安全合规格指引",
            "category": "reference",
            "org_code": "LT-HQ",
            "content": (
                "# On-Premise 部署与安全合规指引\n\n"
                "## 合规基线\n"
                "- 满足 ISO 27001 访问控制、备份恢复与审计留痕要求。\n"
                "- 默认支持完全离线运行，不强制依赖任何外部公网 API。\n"
                "- 所有配置变更、纪要修订和导出操作写入 Audit Trail 审计记录，查询接口强制只读白名单。\n\n"
                "## 部署建议\n"
                "内网部署推荐后端监听 18080 端口、前端静态门户由反向代理统一转发并启用 TLS。"
            ),
            "tags": "ISO 27001,On-Premise,Audit Trail,安全合规",
            "source_filename": "on_premise_security_guide.md",
            "created_at": now - timedelta(days=6),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "高级后端开发工程师技术面试评估标准",
            "category": "reference",
            "org_code": "LT-RD",
            "content": (
                "# 高级后端开发工程师面试评估维度\n\n"
                "1. 数据库基础：索引设计、MVCC 与隔离级别、锁冲突与死锁排查经验。\n"
                "2. 分布式与稳定性：消息队列可靠性、幂等性保证、分库分表与对账补偿。\n"
                "3. 线上故障处理：从监控指标定位瓶颈、RCA 复盘质量以及灰度和回滚意识。\n"
                "4. 跨团队协作：与产品、终端及测试对齐接口契约和交付边界的清晰度。"
            ),
            "tags": "招聘面试,后端,PostgreSQL,分布式事务",
            "source_filename": "backend_interview_rubric.md",
            "created_at": now - timedelta(days=5),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "【历史纪要】大促前数据库主从切换与压测复盘纪要",
            "category": "historical_minutes",
            "org_code": "LT-INFRA",
            "content": (
                "# 大促前数据库主从切换压测复盘\n\n"
                "参会人：高伟、李敏、张磊\n\n"
                "## 演练结论\n"
                "1. 模拟主库故障后 18 秒完成从库提升，应用连接池在 30 秒内恢复正常写入。\n"
                "2. 压测发现单表订单流水在 9,000 TPS 下出现锁等待放大，决定推进热销 SKU 的 Redis 预扣和历史订单按月分库分表。\n"
                "3. 监控大屏新增 RabbitMQ 死信队列堆积阈值告警，超过 500 条立即通知值班人员。"
            ),
            "tags": "历史纪要,主从切换,压测,Sharding,Grafana",
            "source_filename": "minutes_db_failover_drill.md",
            "created_at": now - timedelta(days=14),
            "updated_at": now - timedelta(days=14),
        },
    ]


def serialize_template_sections(sections: list[dict[str, str]]) -> str:
    return json.dumps(sections, ensure_ascii=False)
