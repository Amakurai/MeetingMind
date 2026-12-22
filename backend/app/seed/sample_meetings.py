"""Seed builders for 6 realistic cross-scene sample meetings with transcripts, minutes, actions, and drafts."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.models.entities import (
    ActionItem,
    AgentRunLog,
    EmailDraft,
    Meeting,
    MeetingParticipant,
    MeetingRoom,
    MeetingTemplate,
    MinutesDocument,
    MinutesVersion,
    Organization,
    Participant,
    TranscriptSegment,
)


def _attach_audio_if_missing(meeting: Meeting, path_str: str, dur_sec: float) -> int:
    current = meeting.audio_file_path or ""
    if not current or not Path(current).exists():
        meeting.audio_file_path = path_str
        meeting.audio_duration_sec = dur_sec
        return 1
    if Path(current).name == Path(path_str).name and abs(float(meeting.audio_duration_sec or 0.0) - dur_sec) > 0.5:
        meeting.audio_duration_sec = dur_sec
    return 0


def seed_sample_meetings(
    db: Session,
    *,
    now: datetime,
    orgs: dict[str, Organization],
    rooms: dict[str, MeetingRoom],
    people: dict[str, Participant],
    templates: dict[str, MeetingTemplate],
    audio_assets: dict[str, tuple[str, float]],
) -> int:
    added = 0
    wav_weekly_path, wav_weekly_dur = audio_assets["weekly"]
    wav_class_path, wav_class_dur = audio_assets["classroom"]
    wav_eu_path, wav_eu_dur = audio_assets["eu_ops"]

    # 1. 仓储与订单系统 v3.4 迭代周会 (zh->en, completed, published, with WAV)
    m1_title = "仓储与订单系统 v3.4 迭代周会：波次拣货与欧洲仓接口联调"
    m1 = db.query(Meeting).filter(Meeting.title == m1_title).first()
    if m1 is None:
        m1 = Meeting(
            title=m1_title,
            scene_type="meeting",
            status="completed",
            language="zh",
            target_language="en",
            organization_id=orgs["LT-RD"].id,
            room_id=rooms["3楼 大会议室 301"].id,
            template_id=templates["weekly"].id,
            host_id=people["zhang"].id,
            audio_file_path=wav_weekly_path,
            audio_duration_sec=wav_weekly_dur,
            scheduled_start=now - timedelta(days=1, hours=3),
            created_at=now - timedelta(days=1, hours=4),
            updated_at=now - timedelta(hours=20),
        )
        db.add(m1)
        db.flush()
        added += 1

        db.add_all([
            MeetingParticipant(meeting_id=m1.id, participant_id=people["zhang"].id, attendance_role="host"),
            MeetingParticipant(meeting_id=m1.id, participant_id=people["li"].id, attendance_role="speaker"),
            MeetingParticipant(meeting_id=m1.id, participant_id=people["wang"].id, attendance_role="speaker"),
            MeetingParticipant(meeting_id=m1.id, participant_id=people["liu"].id, attendance_role="speaker"),
            MeetingParticipant(meeting_id=m1.id, participant_id=people["sun"].id, attendance_role="attendee"),
        ])

        db.add_all([
            TranscriptSegment(
                meeting_id=m1.id, seq_no=1, speaker_name="张磊", participant_id=people["zhang"].id,
                start_time=0.0, end_time=24.5,
                text="大家早，今天过一下仓储系统 v3.4 的迭代进度，重点确认华东仓波次拣货和欧洲仓到货预报接口能不能按期封板。",
                cleaned_text="大家早，今天确认 WMS v3.4 迭代进度，重点对齐华东仓波次拣货与欧洲仓 ASN 接口的封板排期。",
                translated_text="Good morning everyone. Today we are reviewing WMS v3.4 progress, focusing on whether wave picking in East China and European ASN callbacks are ready to freeze on schedule.",
                language="zh", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m1.id, seq_no=2, speaker_name="李敏", participant_id=people["li"].id,
                start_time=25.0, end_time=58.0,
                text="后端这边拉比特MQ回执消费和波斯特SQL的库存事务已经联调通了，复核接口P95在210毫秒左右。这次也把客户端幂等键补上了，避免重复提交扣两次。",
                cleaned_text="后端已完成 RabbitMQ 回执消费与 PostgreSQL 库存事务联调，复核接口 P95 约 210ms，并补齐客户端幂等键，防止重复提交导致二次扣减。",
                translated_text="On the backend, RabbitMQ receipt consumption and PostgreSQL inventory transactions are integrated with P95 review latency around 210ms, plus client idempotency keys to stop duplicate deductions.",
                language="zh", confidence=0.96, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m1.id, seq_no=3, speaker_name="王鹏", participant_id=people["wang"].id,
                start_time=59.0, end_time=96.0,
                text="终端这边有个风险要同步，华东仓那批旧款扫码枪走到货架拐角偶尔会断网。我已经加了本地缓存队列，联网后按时间戳补传，但还要真机压测一轮。",
                cleaned_text="终端存在一个风险：华东仓旧款 PDA 扫码枪在货架拐角偶发断网。现已增加本地缓存队列支持联网后按序补传，还需完成一轮真机压测。",
                translated_text="One device risk: older PDA scanners in the East China warehouse occasionally drop offline near rack corners. We added a local retry queue for ordered resync, which still needs a device stress test.",
                language="zh", confidence=0.95, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m1.id, seq_no=4, speaker_name="刘洋", participant_id=people["liu"].id,
                start_time=97.0, end_time=130.0,
                text="前端波次列表、异常标红和筛选导出都开发完了，联调接口没遇到字段问题。我周四下午前把冲突单据弹窗的提示文案再收一轮。",
                cleaned_text="前端波次列表、异常标红与筛选导出均已完成，接口联调正常。刘洋将在周四下午前完成冲突单据弹窗提示优化。",
                translated_text="The frontend wave list, error highlighting, and export filters are ready with clean API integration. Yang Liu will polish the conflict-order modal wording by Thursday afternoon.",
                language="zh", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m1.id, seq_no=5, speaker_name="孙静", participant_id=people["sun"].id,
                start_time=131.0, end_time=164.0,
                text="测试这边欧洲仓威布胡克回调的异常用例还差两条，主要怕供应商重推导致状态回退。建议把幂等性回归和断网补传都列入这轮优A T必测项。",
                cleaned_text="测试侧欧洲仓 Webhook 回调还剩两条异常用例，主要关注重推导致状态回退的风险。建议将幂等性回归和断网补传列入本轮 UAT 必测项。",
                translated_text="Two edge-case Webhook tests for the European hub remain, mainly around state rollback on retries. I recommend marking idempotency regression and offline resync as mandatory UAT items.",
                language="zh", confidence=0.96, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m1.id, seq_no=6, speaker_name="张磊", participant_id=people["zhang"].id,
                start_time=165.0, end_time=192.0,
                text="好，那正式定下来：第一，幂等回归和断网补传作为上线必过项；第二，王鹏周三前做完扫码枪弱网实测；第三，孙静周四下班前出 UAT 冒烟报告，周五 18 点封板。",
                cleaned_text="正式决议：第一，幂等性回归与断网补传作为上线准出必过项；第二，王鹏在周三前完成扫码枪弱网实测；第三，孙静在周四下班前提交 UAT 冒烟报告，周五 18:00 封板。",
                translated_text="Agreed decisions: first, idempotency regression and offline resync are mandatory release gates; second, Peng Wang finishes scanner weak-network testing by Wednesday; third, Jing Sun submits the UAT smoke report by Thursday EOD before Friday 18:00 freeze.",
                language="zh", confidence=0.98, source="audio",
            ),
        ])

        m1_sections_v1 = [
            {
                "title": "一、后端接口与异步回执进展",
                "bullets": [
                    "RabbitMQ 回执消费与 PostgreSQL 库存事务已联调，复核接口 P95 约 210ms。",
                    "已补齐客户端幂等键，防止重复提交造成二次扣减。",
                ],
            },
            {
                "title": "二、PDA 终端与前端联调状态",
                "bullets": [
                    "PDA 已增加本地缓存队列支持断网按序补传，待真机压测。",
                    "前端波次列表、异常标红和导出功能已完成。",
                ],
            },
        ]
        m1_sections_v2 = [
            *m1_sections_v1,
            {
                "title": "三、上线准出与 UAT 安排（v2 补充）",
                "bullets": [
                    "将幂等性回归与断网补传列为 v3.4 上线必过项。",
                    "周四下班前完成 UAT 冒烟测试并输出报告，周五 18:00 正式封板。",
                ],
            },
        ]
        m1_decisions = [
            "将幂等性回归与断网补传列为 WMS v3.4 上线准出必过项。",
            "周五 18:00 正式封板，输出华东仓与欧洲仓发布清单。",
        ]
        m1_risks = [
            "华东仓旧款 PDA 扫码枪在货架拐角偶发断网，需通过弱网实测验证补传队列稳定性。",
            "欧洲仓 Webhook 重推若未拦住可能导致单据状态回退。",
        ]
        m1_md_v1 = (
            "# 仓储与订单系统 v3.4 迭代周会纪要\n\n"
            "## 执行摘要\n"
            "本次周会确认了后端 RabbitMQ 与 PostgreSQL 联调完成（P95 210ms）、前端波次列表就绪，并同步了 PDA 弱网断连风险。\n"
        )
        m1_md_v2 = (
            "# 仓储与订单系统 v3.4 迭代周会纪要（终版）\n\n"
            "## 执行摘要\n"
            "本次周会对齐了 WMS v3.4 在华东仓波次拣货和欧洲仓 ASN 接口方面的联调进度：后端复核接口 P95 达 210ms 并已补齐幂等键，"
            "前端列表与导出就绪。团队确认将幂等性回归与断网补传作为上线准出必过项，周四完成 UAT 冒烟，周五 18:00 封板。\n\n"
            "## 关键决议\n"
            "1. 将幂等性回归与断网补传列为 WMS v3.4 上线准出必过项。\n"
            "2. 周五 18:00 正式封板，输出华东仓与欧洲仓发布清单。\n\n"
            "## 风险与阻塞\n"
            "- 华东仓旧款 PDA 扫码枪在货架拐角偶发断网，需通过弱网实测验证补传队列稳定性。\n"
            "- 欧洲仓 Webhook 重推若未拦住可能导致单据状态回退。\n"
        )
        min1 = MinutesDocument(
            meeting_id=m1.id,
            title="仓储与订单系统 v3.4 迭代周会纪要（终版）",
            current_version=2,
            summary="对齐 WMS v3.4 联调进度：后端 P95 210ms 并完成幂等校验，前端波次列表就绪。正式确认幂等回归与断网补传为上线必过项，周四提交 UAT 报告，周五 18:00 封板。",
            sections_json=json.dumps(m1_sections_v2, ensure_ascii=False),
            decisions_json=json.dumps(m1_decisions, ensure_ascii=False),
            risks_json=json.dumps(m1_risks, ensure_ascii=False),
            markdown_content=m1_md_v2,
            translated_markdown=(
                "# WMS & Order System v3.4 Weekly Minutes (Final)\n\n"
                "## Executive Summary\n"
                "Reviewed v3.4 integration progress across East China wave picking and European ASN callbacks. Backend P95 is 210ms with idempotency keys in place, frontend views are ready, "
                "and idempotency regression plus offline resync are confirmed as mandatory release gates ahead of Friday's 18:00 freeze.\n"
            ),
            status="published",
            created_at=now - timedelta(hours=22),
            updated_at=now - timedelta(hours=20),
        )
        db.add(min1)
        db.flush()

        db.add_all([
            MinutesVersion(
                minutes_id=min1.id, meeting_id=m1.id, version_number=1,
                title="仓储与订单系统 v3.4 迭代周会纪要",
                summary="确认后端 RabbitMQ/PostgreSQL 联调及前端列表进度，同步 PDA 弱网风险。",
                sections_json=json.dumps(m1_sections_v1, ensure_ascii=False),
                decisions_json=json.dumps(m1_decisions[:1], ensure_ascii=False),
                risks_json=json.dumps(m1_risks[:1], ensure_ascii=False),
                markdown_content=m1_md_v1,
                change_note="首次自动生成纪要初稿",
                created_by="agent",
                created_at=now - timedelta(hours=22),
            ),
            MinutesVersion(
                minutes_id=min1.id, meeting_id=m1.id, version_number=2,
                title=min1.title, summary=min1.summary,
                sections_json=min1.sections_json, decisions_json=min1.decisions_json,
                risks_json=min1.risks_json, markdown_content=min1.markdown_content,
                change_note="张磊补充 UAT 准出标准与封板时间",
                created_by="张磊",
                created_at=now - timedelta(hours=20),
            ),
        ])

        db.add_all([
            ActionItem(
                meeting_id=m1.id, minutes_id=min1.id,
                title="完成旧款 PDA 扫码枪弱网断连与按序补传实测",
                description="在货架拐角模拟丢包与重连，确认本地队列不丢单、不重复扣减。",
                assignee_name="王鹏", assignee_id=people["wang"].id,
                due_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
                priority="urgent", status="in_progress", source_timestamp=72.0,
            ),
            ActionItem(
                meeting_id=m1.id, minutes_id=min1.id,
                title="补齐欧洲仓 Webhook 重推异常用例并提交 UAT 冒烟报告",
                description="覆盖重复回调、乱序回调及断网补传必测项。",
                assignee_name="孙静", assignee_id=people["sun"].id,
                due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                priority="high", status="confirmed", source_timestamp=148.0,
            ),
            ActionItem(
                meeting_id=m1.id, minutes_id=min1.id,
                title="优化前端冲突单据弹窗提示文案并完成自测",
                description="明确标记被取消波次的冲突单据，提示班组长人工复核。",
                assignee_name="刘洋", assignee_id=people["liu"].id,
                due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                priority="medium", status="pending_confirm", source_timestamp=112.0,
            ),
            ActionItem(
                meeting_id=m1.id, minutes_id=min1.id,
                title="维护后端复核接口幂等键说明文档并同步测试环境配置",
                description="包含超时重试与死信队列告警阈值。",
                assignee_name="李敏", assignee_id=people["li"].id,
                due_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
                priority="high", status="completed", source_timestamp=40.0,
            ),
        ])

        db.add(AgentRunLog(
            meeting_id=m1.id, task_type="generate_minutes", status="completed",
            input_summary="会议 #1（6条转写片段，模板：产品迭代周会模板）",
            output_summary="已生成结构化纪要 v1，修正 6 处专业术语并抽取 4 条待办",
            tool_traces_json=json.dumps([
                {"tool": "organize_transcript", "status": "ok", "duration_ms": 38, "detail": "清理口语填充并规范标点（6条）"},
                {"tool": "correct_terminology", "status": "ok", "duration_ms": 24, "detail": "修正 仓储系统/拉比特MQ/波斯特SQL/威布胡克/优A T"},
                {"tool": "retrieve_knowledge", "status": "ok", "duration_ms": 31, "detail": "检索命中 v3.4 PRD、PDA 离线设计与 v3.3 复盘纪要"},
                {"tool": "generate_minutes", "status": "ok", "duration_ms": 112, "detail": "生成摘要、章节、2项决议与2项风险并写入 v1"},
                {"tool": "extract_action_items", "status": "ok", "duration_ms": 29, "detail": "抽取 4 条带负责人与截止日期的待办"},
            ], ensure_ascii=False),
            created_at=now - timedelta(hours=22),
        ))

        db.add(EmailDraft(
            meeting_id=m1.id,
            subject="【周会纪要】仓储与订单系统 v3.4 联调决议与待办",
            recipients="lei.zhang@liantuo-soft.cn, min.li@liantuo-soft.cn, peng.wang@liantuo-soft.cn, yang.liu@liantuo-soft.cn, jing.sun@liantuo-soft.cn",
            body_markdown=(
                "各位好：\n\n"
                "现同步《仓储与订单系统 v3.4 迭代周会》纪要与行动项，请核对：\n\n"
                "### 核心决议\n"
                "1. 幂等性回归与断网补传列为上线准出必过项。\n"
                "2. 周五 18:00 正式封板，输出发布清单。\n\n"
                "### 待办跟踪\n"
                "- **王鹏**：周三前完成扫码枪弱网实测（紧急）\n"
                "- **孙静**：周四下班前提交 UAT 冒烟报告（已确认）\n"
                "- **刘洋**：周四下午前优化冲突单据弹窗文案（待确认）\n"
                "- **李敏**：维护幂等键说明文档（已完成）\n"
            ),
            language="zh", status="ready", created_at=now - timedelta(hours=19),
        ))
    else:
        added += _attach_audio_if_missing(m1, wav_weekly_path, wav_weekly_dur)

    # 2. 《数据库系统实现》第4讲 (classroom, zh->en, completed, reviewed, with WAV)
    m2_title = "《数据库系统实现》第4讲：MVCC、隔离级别与死锁排查"
    m2 = db.query(Meeting).filter(Meeting.title == m2_title).first()
    if m2 is None:
        m2 = Meeting(
            title=m2_title,
            scene_type="classroom",
            status="completed",
            language="zh",
            target_language="en",
            organization_id=orgs["ENG-TRAIN"].id,
            room_id=rooms["实训楼阶梯教室 204"].id,
            template_id=templates["classroom"].id,
            host_id=people["yang"].id,
            audio_file_path=wav_class_path,
            audio_duration_sec=wav_class_dur,
            scheduled_start=now - timedelta(days=2, hours=2),
            created_at=now - timedelta(days=2, hours=3),
            updated_at=now - timedelta(days=2),
        )
        db.add(m2)
        db.flush()
        added += 1

        db.add_all([
            MeetingParticipant(meeting_id=m2.id, participant_id=people["yang"].id, attendance_role="host"),
            MeetingParticipant(meeting_id=m2.id, participant_id=people["zheng"].id, attendance_role="attendee"),
            MeetingParticipant(meeting_id=m2.id, participant_id=people["li"].id, attendance_role="guest"),
        ])

        db.add_all([
            TranscriptSegment(
                meeting_id=m2.id, seq_no=1, speaker_name="杨建国", participant_id=people["yang"].id,
                start_time=0.0, end_time=40.0,
                text="这节实训讲数据库里的多版本并发控制。在波斯特SQL中，每次更新都会生成新行版本，通过事务号判断快照可见性，这样读写请求不会互相阻塞。",
                cleaned_text="本节实训讲解数据库 MVCC 机制。在 PostgreSQL 中，每次更新都会生成新的行版本，通过事务号判定快照可见性，避免读写请求互相阻塞。",
                translated_text="This session covers MVCC. In PostgreSQL, every update creates a new row version and uses transaction IDs to determine snapshot visibility so reads and writes do not block each other.",
                language="zh", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m2.id, seq_no=2, speaker_name="杨建国", participant_id=people["yang"].id,
                start_time=41.0, end_time=82.0,
                text="持久性方面依赖预写日志，数据页真正刷盘前会先顺序写入磁盘日志。遇到断电重启，数据库只需要重放未落盘的日志就能恢复已提交事务。",
                cleaned_text="持久性方面依赖 WAL 预写式日志，脏页刷盘前必须先顺序写日志。断电重启时只需重放未落盘日志即可恢复已提交事务。",
                translated_text="Durability relies on WAL: log records are flushed sequentially before dirty pages hit disk, allowing crash recovery to replay committed transactions cleanly.",
                language="zh", confidence=0.96, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m2.id, seq_no=3, speaker_name="李敏", participant_id=people["li"].id,
                start_time=83.0, end_time=116.0,
                text="结合业务补充一点，我们在订单库里遇到过两个事务按相反顺序更新同一组库存编码导致死锁。统一按商品 ID 升序加锁后，锁冲突基本消失了。",
                cleaned_text="结合实际业务补充：订单库曾因两个事务以相反顺序更新同一批 SKU 引发 Deadlock，统一按商品 ID 升序加锁后基本消除了锁冲突。",
                translated_text="From production experience: our order database hit Deadlocks when two transactions updated the same SKUs in reverse order. Locking by ascending ID eliminated most conflicts.",
                language="zh", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m2.id, seq_no=4, speaker_name="郑凯", participant_id=people["zheng"].id,
                start_time=117.0, end_time=154.0,
                text="实验库已经部署好了，我今晚把复现死锁的 SQL 脚本和 pg_locks 查询模板上传到实训仓库。大家注意排查长事务，不然老版本行一直回收不掉会导致表膨胀。",
                cleaned_text="实验库已准备就绪，郑凯今晚将死锁复现脚本与 pg_locks 查询模板推送至实训仓库。排查时需留意长事务阻塞旧版本回收引发的表膨胀风险。",
                translated_text="The lab database is ready. Kai Zheng will upload the deadlock repro script and pg_locks template tonight. Watch out for long transactions blocking vacuum and causing table bloat.",
                language="zh", confidence=0.96, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m2.id, seq_no=5, speaker_name="杨建国", participant_id=people["yang"].id,
                start_time=155.0, end_time=190.0,
                text="本节结论很清楚：并发更新优先约束加锁顺序，监控上盯紧长事务时长。周五前请各位把两会话死锁排查实验报告提交到课程仓库。",
                cleaned_text="本节结论：并发更新须统一加锁顺序，并监控长事务时长。请全体参训成员在周五前提交双会话死锁排查实验报告。",
                translated_text="Key takeaway: enforce consistent lock ordering and monitor long-running transactions. Please submit the two-session deadlock lab report by Friday.",
                language="zh", confidence=0.98, source="audio",
            ),
        ])

        m2_sections = [
            {
                "title": "一、MVCC 行版本与 WAL 持久性",
                "bullets": [
                    "PostgreSQL 通过新行版本与事务快照实现读写不阻塞。",
                    "WAL 预写式日志保证崩溃重启后可完整重放已提交事务。",
                ],
            },
            {
                "title": "二、死锁排查与业务实践",
                "bullets": [
                    "相反顺序更新相同 SKU 容易触发 Deadlock，统一升序加锁可有效消除。",
                    "长事务会阻碍旧版本回收并导致表膨胀，需要纳入监控。",
                ],
            },
        ]
        m2_md_v2 = (
            "# 《数据库系统实现》第4讲笔记（校对版）\n\n"
            "## 执行摘要\n"
            "系统梳理了 PostgreSQL MVCC 快照可见性、WAL 崩溃恢复原理，并结合订单库真实案例讲解了按升序加锁避免死锁与长事务表膨胀风险。\n\n"
            "## 关键结论\n"
            "1. 并发更新同一批记录时必须统一加锁顺序。\n\n"
            "## 风险提示\n"
            "- 长事务未及时提交会阻塞旧版本清理，引发数据库表膨胀。\n"
        )
        min2 = MinutesDocument(
            meeting_id=m2.id,
            title="《数据库系统实现》第4讲笔记（校对版）",
            current_version=2,
            summary="讲解 PostgreSQL MVCC、WAL 日志与崩溃恢复，结合订单库案例总结升序加锁规避死锁及监控长事务的实践。",
            sections_json=json.dumps(m2_sections, ensure_ascii=False),
            decisions_json=json.dumps(["并发更新统一按升序加锁，并监控长事务时长。"], ensure_ascii=False),
            risks_json=json.dumps(["长事务会阻止旧版本行回收，导致表空间膨胀。"], ensure_ascii=False),
            markdown_content=m2_md_v2,
            translated_markdown=(
                "# Database Internals Lecture 4 Notes\n\n"
                "## Summary\n"
                "Covered PostgreSQL MVCC snapshots, WAL durability, consistent lock ordering to avoid deadlocks, and monitoring long transactions to prevent table bloat.\n"
            ),
            status="reviewed",
            created_at=now - timedelta(days=2),
            updated_at=now - timedelta(days=1, hours=20),
        )
        db.add(min2)
        db.flush()

        db.add_all([
            MinutesVersion(
                minutes_id=min2.id, meeting_id=m2.id, version_number=1,
                title="《数据库系统实现》第4讲笔记（初版）",
                summary="整理 MVCC 与 WAL 核心概念及实验任务。",
                sections_json=json.dumps(m2_sections[:1], ensure_ascii=False),
                decisions_json=json.dumps([], ensure_ascii=False),
                risks_json=json.dumps([], ensure_ascii=False),
                markdown_content="# 第4讲笔记（初版）\n\n整理 MVCC 与 WAL 机制。\n",
                change_note="自动生成初始笔记",
                created_by="agent", created_at=now - timedelta(days=2),
            ),
            MinutesVersion(
                minutes_id=min2.id, meeting_id=m2.id, version_number=2,
                title=min2.title, summary=min2.summary,
                sections_json=min2.sections_json, decisions_json=min2.decisions_json,
                risks_json=min2.risks_json, markdown_content=min2.markdown_content,
                change_note="郑凯补充死锁案例与表膨胀风险说明",
                created_by="郑凯", created_at=now - timedelta(days=1, hours=20),
            ),
        ])

        db.add_all([
            ActionItem(
                meeting_id=m2.id, minutes_id=min2.id,
                title="上传死锁复现 SQL 脚本与 pg_locks 查询模板",
                description="提供两个并发会话的复现步骤和预期日志输出。",
                assignee_name="郑凯", assignee_id=people["zheng"].id,
                due_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
                priority="high", status="confirmed", source_timestamp=126.0,
            ),
            ActionItem(
                meeting_id=m2.id, minutes_id=min2.id,
                title="提交双会话死锁排查实验报告",
                description="附锁等待视图截图、死锁原因及调整加锁顺序后的对比结果。",
                assignee_name="实训参训小组",
                due_date=(now + timedelta(days=4)).strftime("%Y-%m-%d"),
                priority="medium", status="pending_confirm", source_timestamp=175.0,
            ),
        ])
    else:
        added += _attach_audio_if_missing(m2, wav_class_path, wav_class_dur)

    # 3. 百川服饰客户需求访谈 (interview, zh->en, in_progress, draft)
    m3_title = "百川服饰客户需求访谈：多币种对账与内网部署调研"
    m3 = db.query(Meeting).filter(Meeting.title == m3_title).first()
    if m3 is None:
        m3 = Meeting(
            title=m3_title,
            scene_type="interview",
            status="in_progress",
            language="zh",
            target_language="en",
            organization_id=orgs["LT-HQ"].id,
            room_id=rooms["10楼 客户接待室 1002"].id,
            template_id=templates["interview"].id,
            host_id=people["zhang"].id,
            audio_duration_sec=195.0,
            scheduled_start=now - timedelta(hours=5),
            created_at=now - timedelta(hours=6),
            updated_at=now - timedelta(hours=2),
        )
        db.add(m3)
        db.flush()
        added += 1

        db.add_all([
            MeetingParticipant(meeting_id=m3.id, participant_id=people["zhang"].id, attendance_role="host"),
            MeetingParticipant(meeting_id=m3.id, participant_id=people["ma"].id, attendance_role="guest"),
            MeetingParticipant(meeting_id=m3.id, participant_id=people["gao"].id, attendance_role="attendee"),
        ])

        db.add_all([
            TranscriptSegment(
                meeting_id=m3.id, seq_no=1, speaker_name="张磊", participant_id=people["zhang"].id,
                start_time=0.0, end_time=28.0,
                text="马总您好，感谢抽出时间。这次主要想了解一下百川服饰在多仓发货和跨币种对账方面目前最耗人力的环节。",
                cleaned_text="马总您好，今天重点了解百川服饰在多仓协同与跨币种对账中最耗人力的环节。",
                translated_text="Hello Mr. Ma, thanks for your time. Today we would like to understand the most time-consuming steps in your multi-warehouse fulfillment and multi-currency reconciliation.",
                language="zh", confidence=0.97, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m3.id, seq_no=2, speaker_name="马军", participant_id=people["ma"].id,
                start_time=29.0, end_time=78.0,
                text="现在国内四个仓加欧洲两个合作仓一起发，财务月底核对人民币、欧元和英镑的对账单要花整整两天。另外信息安全卡得很死，所有单据、录音和纪要必须留在内网私有化环境，不能上公有云。",
                cleaned_text="目前国内四仓与欧洲两仓并行发货，财务月末核对多币种对账单需耗时两天。安全红线要求全部单据、录音及纪要必须 On-Premise 留存内网机房，严禁上传公有云。",
                translated_text="We ship from four domestic warehouses and two European partner hubs, and monthly multi-currency reconciliation takes finance two full days. Strict security policy mandates keeping all records, audio, and minutes On-Premise.",
                language="zh", confidence=0.96, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m3.id, seq_no=3, speaker_name="高伟", participant_id=people["gao"].id,
                start_time=79.0, end_time=122.0,
                text="部署这块完全没问题，我们支持内网离线运行，不需要连公网。配置、修订和查询都会记录完整的审计日志，符合 ISO 27001 的抽查要求，数据库查询也做了只读限制。",
                cleaned_text="部署完全支持内网离线运行，零公网依赖。配置变更、纪要修订与查询均保留完整 Audit Trail 审计日志，符合 ISO 27001 要求，且查询接口强制只读。",
                translated_text="Offline intranet deployment is fully supported with zero external calls. Every configuration change, revision, and query writes an Audit Trail aligned with ISO 27001, with read-only SQL enforcement.",
                language="zh", confidence=0.97, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m3.id, seq_no=4, speaker_name="马军", participant_id=people["ma"].id,
                start_time=123.0, end_time=160.0,
                text="那还挺合适。有一点要提醒，我们财务同事口语里习惯简称各种税号和承运商代码，希望提前把行业术语表导进去减少转写误差。",
                cleaned_text="方案很契合。需要补充的是，财务同事口头常简称税号与承运商代码，希望在试点前导入自定义术语表以降低转写误差。",
                translated_text="That fits well. Note that our finance team frequently abbreviates tax IDs and carrier codes verbally, so we need to import a custom glossary before the pilot.",
                language="zh", confidence=0.96, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m3.id, seq_no=5, speaker_name="马军", participant_id=people["ma"].id,
                start_time=161.0, end_time=195.0,
                text="行，我们决定下周一先在华东仓和财务结算组开两周试点。麻烦张经理本周内把私有化部署清单和术语导入模板发给我们安全部评估。",
                cleaned_text="决定下周一在华东仓与财务结算组启动两周 POC 试点。请张磊本周内将 On-Premise 部署清单与术语导入模板发送至安全部评估。",
                translated_text="We decided to start a two-week POC next Monday with the East China warehouse and finance settlement team. Please send the on-premise checklist and glossary template to our security team this week.",
                language="zh", confidence=0.98, source="realtime",
            ),
        ])

        m3_sections = [
            {
                "title": "一、客户痛点与部署约束",
                "bullets": [
                    "多仓跨币种月末对账耗时两天，财务口头缩写税号和承运商代码较多。",
                    "所有单据、录音与纪要须严格 On-Premise 内网留存，满足 ISO 27001 与 Audit Trail 要求。",
                ],
            },
            {
                "title": "二、试点安排",
                "bullets": [
                    "下周一启动华东仓与财务结算组两周 POC 试点。",
                ],
            },
        ]
        m3_md_v2 = (
            "# 百川服饰客户需求访谈纪要\n\n"
            "## 执行摘要\n"
            "客户痛点集中在多币种对账耗时及内网数据隔离合规。确认下周一在华东仓与财务结算组启动两周私有化 POC 试点。\n\n"
            "## 关键决议\n"
            "1. 下周一启动华东仓与财务结算组两周 POC 试点。\n\n"
            "## 风险与关注\n"
            "- 试点前需通过客户安全部的内网离线部署评估，并提前导入税号与承运商术语表。\n"
        )
        min3 = MinutesDocument(
            meeting_id=m3.id,
            title="百川服饰客户需求访谈纪要",
            current_version=2,
            summary="确认百川服饰多币种对账痛点与内网合规要求，决定下周一在华东仓与财务结算组开展两周私有化 POC 试点。",
            sections_json=json.dumps(m3_sections, ensure_ascii=False),
            decisions_json=json.dumps(["下周一启动华东仓与财务结算组两周 POC 试点。"], ensure_ascii=False),
            risks_json=json.dumps(["需在本周内通过客户安全部内网部署审核，并预置税号/承运商术语表。"], ensure_ascii=False),
            markdown_content=m3_md_v2,
            translated_markdown=(
                "# Baichuan Apparel Customer Interview Summary\n\n"
                "## Summary\n"
                "Captured multi-currency reconciliation pain points and strict on-premise ISO 27001 constraints. Agreed to start a two-week POC pilot next Monday.\n"
            ),
            status="draft",
            created_at=now - timedelta(hours=3),
            updated_at=now - timedelta(hours=2),
        )
        db.add(min3)
        db.flush()

        db.add_all([
            MinutesVersion(
                minutes_id=min3.id, meeting_id=m3.id, version_number=1,
                title="百川服饰客户访谈纪要（初稿）",
                summary="记录客户多仓对账痛点与 POC 意向。",
                sections_json=json.dumps(m3_sections[:1], ensure_ascii=False),
                decisions_json=json.dumps([], ensure_ascii=False),
                risks_json=json.dumps([], ensure_ascii=False),
                markdown_content="# 百川服饰访谈初稿\n\n记录痛点与合规约束。\n",
                change_note="实时转写后生成初稿",
                created_by="agent", created_at=now - timedelta(hours=3),
            ),
            MinutesVersion(
                minutes_id=min3.id, meeting_id=m3.id, version_number=2,
                title=min3.title, summary=min3.summary,
                sections_json=min3.sections_json, decisions_json=min3.decisions_json,
                risks_json=min3.risks_json, markdown_content=min3.markdown_content,
                change_note="张磊补充试点范围与安全审核风险",
                created_by="张磊", created_at=now - timedelta(hours=2),
            ),
        ])

        db.add_all([
            ActionItem(
                meeting_id=m3.id, minutes_id=min3.id,
                title="向百川服饰安全部交付内网部署清单与离线验证包",
                description="包含端口说明、审计日志字段与只读查询安全约束。",
                assignee_name="张磊", assignee_id=people["zhang"].id,
                due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                priority="urgent", status="pending_confirm", source_timestamp=175.0,
            ),
            ActionItem(
                meeting_id=m3.id, minutes_id=min3.id,
                title="整理财务税号与承运商代码术语表导入模板",
                description="供 POC 首周导入以降低口语简称误识别。",
                assignee_name="高伟", assignee_id=people["gao"].id,
                due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                priority="medium", status="pending_confirm", source_timestamp=142.0,
            ),
        ])

    # 4. 欧洲海外仓清关与履约周会 (en->zh, completed, published, with WAV)
    m4_title = "欧洲海外仓清关与履约周会（EN→ZH）"
    m4 = db.query(Meeting).filter(Meeting.title == m4_title).first()
    if m4 is None:
        m4 = Meeting(
            title=m4_title,
            scene_type="meeting",
            status="completed",
            language="en",
            target_language="zh",
            organization_id=orgs["EU-OPS"].id,
            room_id=rooms["国际视频会议室 405"].id,
            template_id=templates["bilingual_ops"].id,
            host_id=people["david"].id,
            audio_file_path=wav_eu_path,
            audio_duration_sec=wav_eu_dur,
            scheduled_start=now - timedelta(days=3, hours=1),
            created_at=now - timedelta(days=3, hours=2),
            updated_at=now - timedelta(days=2, hours=18),
        )
        db.add(m4)
        db.flush()
        added += 1

        db.add_all([
            MeetingParticipant(meeting_id=m4.id, participant_id=people["david"].id, attendance_role="host"),
            MeetingParticipant(meeting_id=m4.id, participant_id=people["hannah"].id, attendance_role="speaker"),
            MeetingParticipant(meeting_id=m4.id, participant_id=people["li"].id, attendance_role="attendee"),
        ])

        db.add_all([
            TranscriptSegment(
                meeting_id=m4.id, seq_no=1, speaker_name="David Miller", participant_id=people["david"].id,
                start_time=0.0, end_time=32.0,
                text="Good morning everyone from Rotterdam and Frankfurt. This week inbound volume rose 14 percent, and carrier SLA for domestic parcels held steady at 96.4 percent.",
                cleaned_text="Good morning everyone from Rotterdam and Frankfurt. This week inbound volume rose 14 percent, and carrier SLA for domestic parcels held steady at 96.4 percent.",
                translated_text="鹿特丹和法兰克福的各位上午好。本周入库量增长了 14%，境内包裹的承运商 SLA 稳定在 96.4%。",
                language="en", confidence=0.98, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m4.id, seq_no=2, speaker_name="Hannah Brooks", participant_id=people["hannah"].id,
                start_time=33.0, end_time=69.0,
                text="The main blocker is customs clearance delay on three DDP apparel containers because supplier VAT invoices missed updated HS codes. We had to resubmit manually.",
                cleaned_text="The main blocker is customs clearance delay on three DDP apparel containers because supplier VAT invoices missed updated HS codes. We had to resubmit manually.",
                translated_text="主要阻塞点是三票 DDP 服装货柜清关延迟，原因是供应商增值税发票漏填了更新后的 HS 编码，只能人工补交。",
                language="en", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m4.id, seq_no=3, speaker_name="Hannah Brooks", participant_id=people["hannah"].id,
                start_time=70.0, end_time=105.0,
                text="We also need automated VAT invoice validation before sending edi asn messages, and remember to mask recipient contact fields in exported logs for gdpr compliance.",
                cleaned_text="We also need automated VAT invoice validation before sending EDI ASN messages, and remember to mask recipient contact fields in exported logs for GDPR compliance.",
                translated_text="我们还需要在发送 EDI ASN 报文前增加 VAT 发票自动校验，并确保导出日志中脱敏收件人联系信息以满足 GDPR 合规。",
                language="en", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m4.id, seq_no=4, speaker_name="李敏", participant_id=people["li"].id,
                start_time=106.0, end_time=140.0,
                text="Understood. Our backend team can add pre-dispatch VAT format checks and return blocking error codes directly to the supplier portal before Thursday.",
                cleaned_text="Understood. Our backend team can add pre-dispatch VAT format checks and return blocking error codes directly to the supplier portal before Thursday.",
                translated_text="收到。后端团队可以在周四前上线发货前 VAT 格式校验，并将拦截错误码直接返回给供应商门户。",
                language="en", confidence=0.96, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m4.id, seq_no=5, speaker_name="David Miller", participant_id=people["david"].id,
                start_time=141.0, end_time=176.0,
                text="Great, we formally decided to make automated VAT invoice validation mandatory for all DDP shipments starting next Monday. Hannah will finalize the carrier delay RCA by Friday, and I will update the weekly POD audit.",
                cleaned_text="Great, we formally decided to make automated VAT invoice validation mandatory for all DDP shipments starting next Monday. Hannah will finalize the carrier delay RCA by Friday, and I will update the weekly POD audit.",
                translated_text="很好，我们正式决定自下周一起对所有 DDP 货物强制启用 VAT 发票自动校验。Hannah 周五前定稿承运商延误 RCA 报告，我负责更新每周 POD 抽检记录。",
                language="en", confidence=0.98, source="audio",
            ),
        ])

        m4_sections = [
            {
                "title": "1. Weekly Volume & Carrier SLA",
                "bullets": [
                    "Inbound volume grew 14% across Rotterdam and Frankfurt hubs.",
                    "Domestic carrier SLA stayed at 96.4%.",
                ],
            },
            {
                "title": "2. Customs Clearance & Compliance",
                "bullets": [
                    "Three DDP containers were delayed due to missing HS codes on VAT invoices.",
                    "Exported logs must mask recipient fields for GDPR compliance.",
                ],
            },
        ]
        m4_md_v2 = (
            "# European Warehouse Ops Weekly Minutes\n\n"
            "## Executive Summary\n"
            "Inbound volume rose 14% with 96.4% carrier SLA. Three DDP containers faced customs clearance delays from incomplete VAT invoices. "
            "Team decided to enforce automated VAT checks prior to EDI ASN transmission starting next Monday.\n\n"
            "## Key Decisions\n"
            "1. Enforce automated VAT invoice validation for all DDP shipments starting next Monday.\n\n"
            "## Risks\n"
            "- Manual invoice resubmission adds 24-48h clearance delay; exported logs must retain GDPR masking.\n"
        )
        m4_zh_md = (
            "# 欧洲海外仓清关与履约周会纪要（中文译稿）\n\n"
            "## 执行摘要\n"
            "本周鹿特丹与法兰克福两仓入库量增长 14%，承运商 SLA 为 96.4%。三票 DDP 货柜因 VAT 发票缺少新 HS 编码出现清关延迟。"
            "会议决定自下周一起对所有 DDP 货物强制执行 EDI ASN 发送前 VAT 发票自动校验。\n\n"
            "## 关键决议\n"
            "1. 自下周一起对所有 DDP 货物强制启用 VAT 发票自动校验。\n\n"
            "## 风险提示\n"
            "- 人工补交发票导致清关延误 24-48 小时；导出日志须落实 GDPR 脱敏。\n"
        )
        min4 = MinutesDocument(
            meeting_id=m4.id,
            title="European Warehouse Ops Weekly Minutes",
            current_version=2,
            summary="Inbound volume up 14% (SLA 96.4%). Decided to mandate pre-dispatch VAT invoice validation before EDI ASN transmission starting next Monday.",
            sections_json=json.dumps(m4_sections, ensure_ascii=False),
            decisions_json=json.dumps(["Mandate automated VAT invoice validation for all DDP shipments starting next Monday."], ensure_ascii=False),
            risks_json=json.dumps(["Customs clearance delays from missing HS codes on supplier VAT invoices."], ensure_ascii=False),
            markdown_content=m4_md_v2,
            translated_markdown=m4_zh_md,
            status="published",
            created_at=now - timedelta(days=3),
            updated_at=now - timedelta(days=2, hours=18),
        )
        db.add(min4)
        db.flush()

        db.add_all([
            MinutesVersion(
                minutes_id=min4.id, meeting_id=m4.id, version_number=1,
                title="European Warehouse Ops Weekly (Draft)",
                summary="Initial summary of weekly SLA and customs issues.",
                sections_json=json.dumps(m4_sections[:1], ensure_ascii=False),
                decisions_json=json.dumps([], ensure_ascii=False),
                risks_json=json.dumps([], ensure_ascii=False),
                markdown_content="# EU Ops Draft\n\nSummarized volume and SLA.\n",
                change_note="Initial English draft",
                created_by="agent", created_at=now - timedelta(days=3),
            ),
            MinutesVersion(
                minutes_id=min4.id, meeting_id=m4.id, version_number=2,
                title=min4.title, summary=min4.summary,
                sections_json=min4.sections_json, decisions_json=min4.decisions_json,
                risks_json=min4.risks_json, markdown_content=min4.markdown_content,
                change_note="David Miller confirmed VAT validation rollout date",
                created_by="David Miller", created_at=now - timedelta(days=2, hours=18),
            ),
        ])

        db.add_all([
            ActionItem(
                meeting_id=m4.id, minutes_id=min4.id,
                title="Add pre-dispatch VAT invoice validation rule to ASN portal",
                description="Block submission and return field-level error codes when HS codes or VAT IDs are missing.",
                assignee_name="李敏", assignee_id=people["li"].id,
                due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                priority="urgent", status="in_progress", source_timestamp=115.0,
            ),
            ActionItem(
                meeting_id=m4.id, minutes_id=min4.id,
                title="Finalize carrier clearance delay RCA report",
                description="Document the three delayed DDP containers and supplier follow-up actions.",
                assignee_name="Hannah Brooks", assignee_id=people["hannah"].id,
                due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                priority="high", status="confirmed", source_timestamp=158.0,
            ),
            ActionItem(
                meeting_id=m4.id, minutes_id=min4.id,
                title="Update weekly POD audit sheet across Rotterdam and Frankfurt",
                description="Verify GDPR masking on exported delivery logs.",
                assignee_name="David Miller", assignee_id=people["david"].id,
                due_date=(now + timedelta(days=4)).strftime("%Y-%m-%d"),
                priority="medium", status="pending_confirm", source_timestamp=168.0,
            ),
        ])

        db.add(AgentRunLog(
            meeting_id=m4.id, task_type="translate_and_polish", status="completed",
            input_summary="欧洲海外仓双语周会（5条英文转写 + 纪要 EN→ZH 翻译）",
            output_summary="已完成 5 条字幕英译中与纪要译稿，保留 VAT/EDI/ASN/DDP/GDPR 标准缩写",
            tool_traces_json=json.dumps([
                {"tool": "correct_terminology", "status": "ok", "duration_ms": 20, "detail": "规范 EDI/ASN/VAT/GDPR/SLA 大小写"},
                {"tool": "translate_and_polish", "status": "ok", "duration_ms": 88, "detail": "完成 EN→ZH 对照翻译"},
            ], ensure_ascii=False),
            created_at=now - timedelta(days=2, hours=19),
        ))

        db.add(EmailDraft(
            meeting_id=m4.id,
            subject="[Minutes] European Warehouse Ops Weekly — VAT Validation Rollout",
            recipients="david.miller@eu-ops.liantuo-soft.eu, hannah.brooks@eu-ops.liantuo-soft.eu, min.li@liantuo-soft.cn",
            body_markdown=(
                "Hi Team,\n\n"
                "Please find the summary from this week's EU warehouse ops sync.\n"
                "- **Decision**: Mandatory automated VAT invoice validation before EDI ASN starting next Monday.\n"
                "- **Owners**: Min Li (VAT check), Hannah Brooks (RCA report), David Miller (POD audit).\n"
            ),
            language="bilingual", status="ready", created_at=now - timedelta(days=2, hours=17),
        ))
    else:
        added += _attach_audio_if_missing(m4, wav_eu_path, wav_eu_dur)

    # 5. 订单扣减与库存一致性架构评审会 (meeting, zh->en, completed, published)
    m5_title = "订单扣减与库存一致性架构评审会"
    m5 = db.query(Meeting).filter(Meeting.title == m5_title).first()
    if m5 is None:
        m5 = Meeting(
            title=m5_title,
            scene_type="meeting",
            status="completed",
            language="zh",
            target_language="en",
            organization_id=orgs["LT-INFRA"].id,
            room_id=rooms["6楼 架构评审室 608"].id,
            template_id=templates["review"].id,
            host_id=people["gao"].id,
            audio_duration_sec=230.0,
            scheduled_start=now - timedelta(days=1, hours=8),
            created_at=now - timedelta(days=1, hours=9),
            updated_at=now - timedelta(days=1, hours=5),
        )
        db.add(m5)
        db.flush()
        added += 1

        db.add_all([
            MeetingParticipant(meeting_id=m5.id, participant_id=people["gao"].id, attendance_role="host"),
            MeetingParticipant(meeting_id=m5.id, participant_id=people["li"].id, attendance_role="speaker"),
            MeetingParticipant(meeting_id=m5.id, participant_id=people["zhang"].id, attendance_role="attendee"),
        ])

        db.add_all([
            TranscriptSegment(
                meeting_id=m5.id, seq_no=1, speaker_name="高伟", participant_id=people["gao"].id,
                start_time=0.0, end_time=42.0,
                text="今天评审 RFC-2026-08 订单扣减方案。大促压测里单表流水冲到九千 TPS 时，波斯特SQL连接池很快被打满，所以打算把热销库存编码迁到瑞迪斯做原子预扣。",
                cleaned_text="今天评审 RFC-2026-08 订单扣减方案。大促压测中单表流水达到 9,000 TPS 时 PostgreSQL 连接池饱和，计划前置 Redis 原子脚本预扣热销 SKU。",
                translated_text="Today we review RFC-2026-08. In peak load tests at 9,000 TPS, the PostgreSQL pool saturated, so we propose atomic Redis reservation for hot SKUs.",
                language="zh", confidence=0.98, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m5.id, seq_no=2, speaker_name="李敏", participant_id=people["li"].id,
                start_time=43.0, end_time=86.0,
                text="异步落库走拉比特MQ，但要防住消息丢失和重复消费。消费端按幂等键去重，失败超过三次进死信队列，同时每 15 分钟跑一次库存对账补偿。",
                cleaned_text="异步落库使用 RabbitMQ，消费端通过幂等键去重，重试超过三次进入死信队列，并每 15 分钟执行一次 Reconciliation 库存对账补偿。",
                translated_text="Async writes go through RabbitMQ with idempotency deduplication, dead-letter routing after three retries, and 15-minute Reconciliation sweeps.",
                language="zh", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m5.id, seq_no=3, speaker_name="高伟", participant_id=people["gao"].id,
                start_time=87.0, end_time=126.0,
                text="监控方面已经在普罗米修斯接了队列积压和复制延迟指标，格拉法纳看板设了告警阈值，死信队列超过 500 条会直接通知值班。",
                cleaned_text="监控已在 Prometheus 接入队列积压与主从延迟指标，并在 Grafana 看板配置死信队列超 500 条告警。",
                translated_text="Prometheus now scrapes queue depth and replication lag, with a Grafana alert firing if the dead-letter queue exceeds 500 messages.",
                language="zh", confidence=0.97, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m5.id, seq_no=4, speaker_name="张磊", participant_id=people["zhang"].id,
                start_time=127.0, end_time=166.0,
                text="有个风险想确认一下，如果瑞迪斯节点重启丢了还没来得及对账的预扣数据，业务上会不会出现超卖？",
                cleaned_text="提出风险确认：若 Redis 节点异常重启丢失尚未对账的预扣数据，是否可能引发超卖？",
                translated_text="Risk check: if a Redis node restarts before reconciliation finishes, could lost reservations cause overselling?",
                language="zh", confidence=0.96, source="audio",
            ),
            TranscriptSegment(
                meeting_id=m5.id, seq_no=5, speaker_name="高伟", participant_id=people["gao"].id,
                start_time=167.0, end_time=230.0,
                text="所以我们要求启用 AOF 落盘，并且在预扣前先落一条轻量待扣流水。正式决议：方案通过，发布严格走蓝绿部署。周四前我提交 12,000 TPS 压测报告，李敏周五前补齐对账告警和回滚手册。",
                cleaned_text="启用 AOF 持久化并先落待扣流水以防重启丢失。正式决议：通过 RFC-2026-08 方案并采用 Blue-Green 发布。高伟周四前提交 12,000 TPS 压测报告，李敏周五前补齐对账告警与回滚手册。",
                translated_text="We enable AOF persistence and persist lightweight pending records to prevent overselling. Decisions: approve RFC-2026-08 with Blue-Green deployment; Wei Gao delivers the 12,000 TPS report by Thursday, and Min Li finishes reconciliation alerts and rollback steps by Friday.",
                language="zh", confidence=0.98, source="audio",
            ),
        ])

        m5_sections = [
            {
                "title": "一、压测瓶颈与方案选型（RFC-2026-08）",
                "bullets": [
                    "9,000 TPS 下 PostgreSQL 连接池饱和，前置 Redis 原子预扣。",
                    "RabbitMQ 异步消费辅以幂等键、死信队列和 15 分钟增量对账。",
                ],
            },
            {
                "title": "二、稳定性监控与上线控制",
                "bullets": [
                    "Prometheus + Grafana 监控死信队列超 500 条告警。",
                    "Redis 启用 AOF 防重启超卖，发布采用 Blue-Green 蓝绿切流。",
                ],
            },
        ]
        m5_md_v2 = (
            "# 订单扣减与库存一致性架构评审纪要（终审版）\n\n"
            "## 执行摘要\n"
            "评审通过 RFC-2026-08 方案：热销 SKU 使用 Redis 预扣 + RabbitMQ 异步落 PostgreSQL，辅以幂等键、死信队列和 15 分钟对账，"
            "发布严格采用 Blue-Green 蓝绿切流。\n\n"
            "## 关键决议\n"
            "1. 通过 RFC-2026-08，启用 Redis AOF 并采用 Blue-Green 蓝绿发布。\n\n"
            "## 风险与措施\n"
            "- 单表流水在 9,000 TPS 易打满连接池；Redis 异常重启存在预扣丢失风险（已通过 AOF 与待扣流水缓解）。\n"
        )
        min5 = MinutesDocument(
            meeting_id=m5.id,
            title="订单扣减与库存一致性架构评审纪要（终审版）",
            current_version=2,
            summary="评审通过 RFC-2026-08（Redis 预扣 + RabbitMQ 异步 + 15 分钟对账），明确启用 AOF、死信告警与 Blue-Green 蓝绿发布。",
            sections_json=json.dumps(m5_sections, ensure_ascii=False),
            decisions_json=json.dumps(["通过 RFC-2026-08 方案并采用 Blue-Green 蓝绿发布。"], ensure_ascii=False),
            risks_json=json.dumps(["Redis 重启丢失预扣可能引发超卖，需通过 AOF 与待扣流水控制。"], ensure_ascii=False),
            markdown_content=m5_md_v2,
            translated_markdown=(
                "# Inventory Consistency Architecture Review Minutes\n\n"
                "## Summary\n"
                "Approved RFC-2026-08 (Redis reservation, RabbitMQ async writes, 15-min reconciliation) with AOF persistence, DLQ alerts, and Blue-Green deployment.\n"
            ),
            status="published",
            created_at=now - timedelta(days=1, hours=6),
            updated_at=now - timedelta(days=1, hours=5),
        )
        db.add(min5)
        db.flush()

        db.add_all([
            MinutesVersion(
                minutes_id=min5.id, meeting_id=m5.id, version_number=1,
                title="订单扣减架构评审纪要（初稿）",
                summary="记录 RFC-2026-08 方案及监控配置。",
                sections_json=json.dumps(m5_sections[:1], ensure_ascii=False),
                decisions_json=json.dumps([], ensure_ascii=False),
                risks_json=json.dumps([], ensure_ascii=False),
                markdown_content="# 架构评审初稿\n\n记录 Redis 预扣方案。\n",
                change_note="首次自动生成",
                created_by="agent", created_at=now - timedelta(days=1, hours=6),
            ),
            MinutesVersion(
                minutes_id=min5.id, meeting_id=m5.id, version_number=2,
                title=min5.title, summary=min5.summary,
                sections_json=min5.sections_json, decisions_json=min5.decisions_json,
                risks_json=min5.risks_json, markdown_content=min5.markdown_content,
                change_note="高伟补充 AOF 防超卖与蓝绿发布要求",
                created_by="高伟", created_at=now - timedelta(days=1, hours=5),
            ),
        ])

        db.add_all([
            ActionItem(
                meeting_id=m5.id, minutes_id=min5.id,
                title="完成 12,000 TPS 订单扣减压测并输出对比报告",
                description="对比方案前后 PostgreSQL 连接池峰值与尾延迟。",
                assignee_name="高伟", assignee_id=people["gao"].id,
                due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                priority="urgent", status="in_progress", source_timestamp=198.0,
            ),
            ActionItem(
                meeting_id=m5.id, minutes_id=min5.id,
                title="补齐库存对账告警配置与蓝绿回滚手册",
                description="明确切流观察窗口、异常回退条件与值班联系人。",
                assignee_name="李敏", assignee_id=people["li"].id,
                due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                priority="high", status="confirmed", source_timestamp=212.0,
            ),
        ])

        db.add(AgentRunLog(
            meeting_id=m5.id, task_type="generate_minutes", status="completed",
            input_summary="架构评审会（5条转写，模板：技术方案评审模板）",
            output_summary="已修正 5 处后端与运维术语并生成架构评审纪要",
            tool_traces_json=json.dumps([
                {"tool": "organize_transcript", "status": "ok", "duration_ms": 34, "detail": "规整 5 条发言文本"},
                {"tool": "correct_terminology", "status": "ok", "duration_ms": 19, "detail": "修正 PostgreSQL/Redis/RabbitMQ/Prometheus/Grafana"},
                {"tool": "retrieve_knowledge", "status": "ok", "duration_ms": 27, "detail": "命中 RFC-2026-08 与主从切换压测纪要"},
                {"tool": "generate_minutes", "status": "ok", "duration_ms": 96, "detail": "输出评审决议与超卖风险"},
            ], ensure_ascii=False),
            created_at=now - timedelta(days=1, hours=6),
        ))

    # 6. 高级后端开发工程师技术终面 (interview, zh->en, in_progress, reviewed)
    m6_title = "高级后端开发工程师技术终面"
    m6 = db.query(Meeting).filter(Meeting.title == m6_title).first()
    if m6 is None:
        m6 = Meeting(
            title=m6_title,
            scene_type="interview",
            status="in_progress",
            language="zh",
            target_language="en",
            organization_id=orgs["LT-RD"].id,
            room_id=rooms["5楼 研发讨论间 502"].id,
            template_id=templates["hiring"].id,
            host_id=people["li"].id,
            audio_duration_sec=185.0,
            scheduled_start=now - timedelta(hours=2),
            created_at=now - timedelta(hours=2, minutes=30),
            updated_at=now - timedelta(minutes=30),
        )
        db.add(m6)
        db.flush()
        added += 1

        db.add_all([
            MeetingParticipant(meeting_id=m6.id, participant_id=people["li"].id, attendance_role="host"),
            MeetingParticipant(meeting_id=m6.id, participant_id=people["gao"].id, attendance_role="speaker"),
            MeetingParticipant(meeting_id=m6.id, participant_id=people["wu"].id, attendance_role="guest"),
        ])

        db.add_all([
            TranscriptSegment(
                meeting_id=m6.id, seq_no=1, speaker_name="李敏", participant_id=people["li"].id,
                start_time=0.0, end_time=28.0,
                text="吴婷你好，今天主要聊一下你之前在电商订单系统里做过的分库分表和消息可靠性实践。",
                cleaned_text="吴婷你好，今天重点沟通你在电商订单系统中的 Sharding 分库分表与消息可靠性实践。",
                translated_text="Hi Ting, today we would like to discuss your experience with database sharding and message reliability in e-commerce order systems.",
                language="zh", confidence=0.98, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m6.id, seq_no=2, speaker_name="吴婷", participant_id=people["wu"].id,
                start_time=29.0, end_time=78.0,
                text="当时单库订单流水超过八千万行，我们按买家 ID 做了 16 分片，历史冷数据按季度归档。后台运营查全量订单走异步导出加只读索引库，避开了跨分片扫全表。",
                cleaned_text="原单库订单流水超 8,000 万行，按买家 ID 拆为 16 分片并按季度归档冷数据；运营全量查询走只读索引库与异步导出，避免跨分片扫表。",
                translated_text="When order rows passed 80 million, we sharded 16 ways by buyer ID and archived cold quarters. Ops exports read from a dedicated index replica to avoid scatter-gather scans.",
                language="zh", confidence=0.97, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m6.id, seq_no=3, speaker_name="高伟", participant_id=people["gao"].id,
                start_time=79.0, end_time=118.0,
                text="有没有排查过比较棘手的线上死锁或者消息堆积故障？怎么保证修完不复发？",
                cleaned_text="是否排查过棘手的线上死锁或消息堆积故障？后续如何建立防复发机制？",
                translated_text="Have you debugged a tricky production deadlock or queue backlog, and how did you prevent regressions?",
                language="zh", confidence=0.97, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m6.id, seq_no=4, speaker_name="吴婷", participant_id=people["wu"].id,
                start_time=119.0, end_time=162.0,
                text="遇到过批量改状态和退款回调交叉加锁引发死锁，当时拉出锁等待链后改成统一按订单号升序更新，并把拉比特MQ死信积压告警加进了普罗米修斯。",
                cleaned_text="曾排查批量状态更新与退款回调交叉加锁导致的 Deadlock，定位锁等待链后统一按订单号升序更新，并在 Prometheus 补齐 RabbitMQ 死信告警。",
                translated_text="We hit a deadlock between batch status updates and refund callbacks. After tracing the lock chain, we enforced ascending order-ID updates and added RabbitMQ DLQ alerts in Prometheus.",
                language="zh", confidence=0.98, source="realtime",
            ),
            TranscriptSegment(
                meeting_id=m6.id, seq_no=5, speaker_name="李敏", participant_id=people["li"].id,
                start_time=163.0, end_time=185.0,
                text="整体思路很清晰。如果流程通过，预计多久能交接完到岗？我们后续同步 HR 跟进背调。",
                cleaned_text="整体工程思路清晰。请确认若通过终面后的预计到岗时间，后续同步 HR 推进背调。",
                translated_text="Very clear engineering thinking. How soon could you onboard if we move forward? We will coordinate background checks with HR.",
                language="zh", confidence=0.97, source="realtime",
            ),
        ])

        m6_sections = [
            {
                "title": "一、分库分表与死锁排查经验",
                "bullets": [
                    "主导过 8,000 万行订单表 16 分片改造与冷数据归档。",
                    "有完整的线上死锁定位、升序加锁改造和死信告警防复发经验。",
                ],
            },
            {
                "title": "二、综合评定",
                "bullets": [
                    "后端基础扎实、表达有条理，建议通过终面并启动 HR 背调与薪资沟通。",
                ],
            },
        ]
        m6_md_v2 = (
            "# 高级后端开发工程师终面评估纪要\n\n"
            "## 执行摘要\n"
            "候选人吴婷在订单分库分表、冷热分离、死锁排查与消息监控上具备扎实的一线经验。两位面试官一致建议通过终面并推进背调。\n\n"
            "## 待核查项\n"
            "- 在背调与 HR 面中确认离职交接周期与竞业协议情况。\n"
        )
        min6 = MinutesDocument(
            meeting_id=m6.id,
            title="高级后端开发工程师终面评估纪要",
            current_version=2,
            summary="候选人吴婷具备订单 16 分片、死锁排查与队列告警实战经验，面试官一致建议通过终面并启动背调。",
            sections_json=json.dumps(m6_sections, ensure_ascii=False),
            decisions_json=json.dumps(["一致通过技术终面，建议推进 HR 背调与 Offer 流程。"], ensure_ascii=False),
            risks_json=json.dumps(["需核实原公司离职交接周期与竞业限制情况。"], ensure_ascii=False),
            markdown_content=m6_md_v2,
            translated_markdown=(
                "# Senior Backend Engineer Final Interview Evaluation\n\n"
                "## Summary\n"
                "Candidate Ting Wu showed solid hands-on experience in 16-way order sharding, deadlock debugging, and RabbitMQ alerting. Unanimous recommendation to proceed to background check.\n"
            ),
            status="reviewed",
            created_at=now - timedelta(hours=1),
            updated_at=now - timedelta(minutes=30),
        )
        db.add(min6)
        db.flush()

        db.add_all([
            MinutesVersion(
                minutes_id=min6.id, meeting_id=m6.id, version_number=1,
                title="终面评估初稿",
                summary="整理候选人分库分表与死锁排查亮点。",
                sections_json=json.dumps(m6_sections[:1], ensure_ascii=False),
                decisions_json=json.dumps([], ensure_ascii=False),
                risks_json=json.dumps([], ensure_ascii=False),
                markdown_content="# 终面初稿\n\n记录核心项目亮点。\n",
                change_note="首次自动生成",
                created_by="agent", created_at=now - timedelta(hours=1),
            ),
            MinutesVersion(
                minutes_id=min6.id, meeting_id=m6.id, version_number=2,
                title=min6.title, summary=min6.summary,
                sections_json=min6.sections_json, decisions_json=min6.decisions_json,
                risks_json=min6.risks_json, markdown_content=min6.markdown_content,
                change_note="李敏补充通过结论与背调核查项",
                created_by="李敏", created_at=now - timedelta(minutes=30),
            ),
        ])

        db.add_all([
            ActionItem(
                meeting_id=m6.id, minutes_id=min6.id,
                title="录入吴婷终面评语并通知 HR 启动背调",
                description="附上分库分表与死锁排查考察记录。",
                assignee_name="李敏", assignee_id=people["li"].id,
                due_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
                priority="high", status="pending_confirm", source_timestamp=170.0,
            ),
            ActionItem(
                meeting_id=m6.id, minutes_id=min6.id,
                title="核实候选人预计到岗周期及竞业声明",
                description="与 HR 对齐入职排期。",
                assignee_name="高伟", assignee_id=people["gao"].id,
                due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                priority="medium", status="pending_confirm", source_timestamp=176.0,
            ),
        ])

    return added
