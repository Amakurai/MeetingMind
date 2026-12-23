// @vitest-environment jsdom
import React from 'react';
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { VersionHistoryPanel } from '../src/components/VersionHistoryPanel';
import { ToastProvider } from '../src/components/Toast';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { api } from '../src/api/client';
import type { MinutesDocument, MinutesVersion } from '../src/types';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('VersionHistoryPanel dedicated view', () => {
  it('previews historical version snapshots in structured and markdown modes and computes diff', async () => {
    const minutes: MinutesDocument = {
      id: 1,
      meeting_id: 10,
      title: '架构评审纪要',
      current_version: 2,
      summary: 'v2 摘要内容',
      sections_json: '[]',
      decisions_json: '[]',
      risks_json: '[]',
      markdown_content: '# v2 正文',
      status: 'draft',
      created_at: '2026-12-22T10:00:00',
      updated_at: '2026-12-22T10:10:00',
    };
    const versions: MinutesVersion[] = [
      {
        id: 1,
        minutes_id: 1,
        meeting_id: 10,
        version_number: 1,
        title: '架构评审纪要',
        summary: 'v1 初始摘要内容',
        sections_json: JSON.stringify([{ title: '一、接口方案', points: ['采用 REST + SSE'] }]),
        decisions_json: JSON.stringify([{ decision: '确认采用方案 A', owner: '陈明' }]),
        risks_json: JSON.stringify([{ risk: '并发峰值压力', severity: 'high' }]),
        markdown_content: '# v1 完整 Markdown 快照内容',
        change_note: 'AI 首次生成',
        created_by: 'Agent',
        created_at: '2026-12-22T10:00:00',
      },
      {
        id: 2,
        minutes_id: 1,
        meeting_id: 10,
        version_number: 2,
        title: '架构评审纪要',
        summary: 'v2 修订后摘要内容',
        sections_json: '[]',
        decisions_json: '[]',
        risks_json: '[]',
        markdown_content: '# v2 完整 Markdown 正文',
        change_note: '人工修订补充结论',
        created_by: '产品经理',
        created_at: '2026-12-22T10:10:00',
      },
    ];

    const diffSpy = vi.spyOn(api, 'diffMinutesVersions').mockResolvedValue({
      v1: 1,
      v2: 2,
      added_lines: 1,
      removed_lines: 1,
      unified_diff: '--- v1\n+++ v2\n-旧内容\n+新内容',
    });

    render(
      <ToastProvider>
        <ConfirmProvider>
          <VersionHistoryPanel
            meetingId={10}
            minutes={minutes}
            versions={versions}
            onRefresh={async () => {}}
          />
        </ConfirmProvider>
      </ToastProvider>
    );

    // Defaults to newest version (v2)
    expect(screen.getByText('v2 修订后摘要内容')).toBeTruthy();

    // Clicking v1 displays v1 full structured snapshot
    fireEvent.click(screen.getByText('AI 首次生成'));
    expect(screen.getByText('v1 初始摘要内容')).toBeTruthy();
    expect(screen.getByText('采用 REST + SSE')).toBeTruthy();

    // Switch to Markdown full view
    fireEvent.click(screen.getByText('Markdown 全文'));
    expect(screen.getByText('v1 完整 Markdown 快照内容')).toBeTruthy();

    // Trigger diff compare
    fireEvent.click(screen.getByText('对比当前'));
    await waitFor(() => {
      expect(diffSpy).toHaveBeenCalledWith(10, 1, 2);
      expect(screen.getByText('+1 新增行')).toBeTruthy();
    });
    diffSpy.mockRestore();
  });
});

describe('EmailDraftModal SMTP direct send', () => {
  it('invokes SMTP send endpoint and renders sent status pill', async () => {
    const { EmailDraftModal } = await import('../src/components/EmailDraftModal');
    const draft = {
      id: 42,
      meeting_id: 10,
      subject: '项目例会跟进',
      recipients: 'alice@example.com',
      body_markdown: '请查收会议纪要。',
      language: 'zh',
      status: 'draft',
      created_at: '2026-12-23T09:00:00',
    };
    const listSpy = vi.spyOn(api, 'listEmailDrafts').mockResolvedValue([draft]);
    const sendSpy = vi.spyOn(api, 'sendEmailDraft').mockResolvedValue({
      ok: true,
      status: 'sent',
      recipients: ['alice@example.com'],
      message: '已成功发送至 1 位收件人',
      draft: { ...draft, status: 'sent' },
    });

    render(
      <ToastProvider>
        <ConfirmProvider>
          <EmailDraftModal
            open
            onClose={() => {}}
            meetingId={10}
            meetingTitle="项目例会"
            participants={[]}
          />
        </ConfirmProvider>
      </ToastProvider>
    );

    const sendBtn = await screen.findByText('SMTP 直接发送');
    fireEvent.click(sendBtn);
    await waitFor(() => {
      expect(sendSpy).toHaveBeenCalledWith(10, 42);
      expect(screen.getByText('已通过 SMTP 发送')).toBeTruthy();
    });
    listSpy.mockRestore();
    sendSpy.mockRestore();
  });
});

describe('AdminPage Prompts Viewer, VoiceQADrawer Timestamp Seek & Workbench Smart Workflow Bar', () => {
  it('renders backend system/user prompt text and key badge in AdminPage Prompts modal', async () => {
    const { AdminPage } = await import('../src/pages/AdminPage');
    vi.spyOn(api, 'getDashboard').mockResolvedValue({
      organizations: 0,
      rooms: 0,
      participants: 0,
      meetings: 0,
      minutes: 0,
      action_items: 0,
      pending_action_items: 0,
      knowledge_documents: 0,
      glossary_terms: 0,
      templates: 0,
    });
    vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok' });
    vi.spyOn(api, 'getAdminAnalytics').mockResolvedValue({
      meetings_by_scene: [],
      meetings_by_status: [],
      action_items_by_status: [],
      action_items_by_priority: [],
      room_utilization: [],
      org_activity: [],
      agent_runs_by_type: [],
      total_transcript_segments: 0,
      total_audio_duration_sec: 0,
      knowledge_doc_count: 0,
      glossary_count: 0,
    });
    vi.spyOn(api, 'listOrganizations').mockResolvedValue([]);
    vi.spyOn(api, 'listRooms').mockResolvedValue([]);
    vi.spyOn(api, 'listParticipants').mockResolvedValue([]);
    vi.spyOn(api, 'listTemplates').mockResolvedValue([]);
    vi.spyOn(api, 'listMeetings').mockResolvedValue([]);
    vi.spyOn(api, 'listAdminMinutes').mockResolvedValue([]);
    vi.spyOn(api, 'listActionItems').mockResolvedValue([]);
    vi.spyOn(api, 'listAdminAgentRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getSettings').mockResolvedValue({
      llm_base_url: 'https://api.openai.com/v1',
      llm_model: 'gpt-4o-mini',
      asr_mode: 'local',
    });
    vi.spyOn(api, 'listAgentPrompts').mockResolvedValue({
      total: 1,
      prompts: [
        {
          key: 'summary',
          name: '会议执行摘要生成',
          description: '提炼简明准确的执行摘要',
          variables: ['meeting_title', 'transcript'],
          system: '你是资深企业级会议纪要专家，严禁编造事实。',
          user: '【会议标题】{meeting_title}',
        },
      ],
    });
    vi.spyOn(api, 'listAgentTools').mockResolvedValue({ total: 0, tools: [] });

    render(
      <ToastProvider>
        <ConfirmProvider>
          <AdminPage initialModule="agent_runs" onOpenMeeting={vi.fn()} />
        </ConfirmProvider>
      </ToastProvider>
    );

    const openBtn = await screen.findByText(/提示词与工具库/);
    fireEvent.click(openBtn);
    await waitFor(() => {
      expect(screen.getByText('summary')).toBeTruthy();
      expect(screen.getByText(/你是资深企业级会议纪要专家，严禁编造事实。/)).toBeTruthy();
      expect(screen.getByText('{meeting_title}')).toBeTruthy();
    });
  });

  it('allows clicking transcript citation timestamp inside VoiceQADrawer to seek audio', async () => {
    const { VoiceQADrawer } = await import('../src/components/VoiceQADrawer');
    vi.spyOn(api, 'getSqlExamples').mockResolvedValue([]);
    vi.spyOn(api, 'streamMeetingQA').mockImplementation(async (_mid, _q, handlers) => {
      handlers.onCitations?.([
        {
          source_type: 'transcript',
          title: '李敏 的发言 (#3)',
          speaker: '李敏',
          timestamp: '00:42',
          start_time: 42,
          snippet: '我们确认本周五上线接口。',
        },
      ]);
      handlers.onToken?.('已确认周五上线。');
      handlers.onDone?.();
    });

    const onSeekAudio = vi.fn();
    render(
      <ToastProvider>
        <ConfirmProvider>
          <VoiceQADrawer
            open
            onClose={vi.fn()}
            meetingId={10}
            meetingTitle="联调会"
            hasAudio
            onSeekAudio={onSeekAudio}
          />
        </ConfirmProvider>
      </ToastProvider>
    );

    const input = screen.getByPlaceholderText(/提问会议结论/);
    fireEvent.change(input, { target: { value: '什么时候上线？' } });
    fireEvent.click(screen.getByRole('button', { name: /提问/ }));

    const tsBtn = await screen.findByRole('button', { name: /00:42/ });
    fireEvent.click(tsBtn);
    expect(onSeekAudio).toHaveBeenCalledWith(42);
  });

  it('renders WorkbenchPage Smart Workflow Bar and supports 1-click pending action confirmation', async () => {
    const { WorkbenchPage } = await import('../src/pages/WorkbenchPage');
    vi.spyOn(api, 'getMeeting').mockResolvedValue({
      id: 10,
      title: '闭环测试周会',
      scene_type: 'meeting',
      status: 'in_progress',
      language: 'zh',
      target_language: 'en',
    });
    vi.spyOn(api, 'listTranscripts').mockResolvedValue([
      {
        id: 1,
        meeting_id: 10,
        seq_no: 1,
        speaker_name: '张磊',
        start_time: 0,
        end_time: 10,
        text: '请李敏周四提交压测报告。',
      },
    ]);
    vi.spyOn(api, 'getTranscriptStats').mockResolvedValue({
      meeting_id: 10,
      total_segments: 1,
      total_duration_sec: 10,
      total_chars: 12,
      avg_confidence: 0.98,
      languages: [{ language: 'zh', count: 1 }],
      speakers: [],
    });
    vi.spyOn(api, 'getSettings').mockResolvedValue({
      llm_base_url: 'https://api.openai.com/v1',
      llm_model: 'gpt-4o-mini',
      asr_mode: 'local',
    });
    vi.spyOn(api, 'getMeetingMinutes').mockResolvedValue({
      id: 2,
      meeting_id: 10,
      title: '闭环测试周会 - 会议纪要',
      current_version: 1,
      summary: '确认周四提交报告。',
      markdown_content: '# 闭环测试周会 - 会议纪要',
      status: 'draft',
    });
    vi.spyOn(api, 'listMinutesVersions').mockResolvedValue([]);
    vi.spyOn(api, 'listActionItems').mockResolvedValue([
      {
        id: 77,
        meeting_id: 10,
        title: '提交压测报告',
        assignee_name: '李敏',
        priority: 'high',
        status: 'pending_confirm',
      },
    ]);
    vi.spyOn(api, 'listAgentRuns').mockResolvedValue([]);
    vi.spyOn(api, 'listTemplates').mockResolvedValue([]);
    vi.spyOn(api, 'listParticipants').mockResolvedValue([]);
    vi.spyOn(api, 'listOrganizations').mockResolvedValue([]);
    vi.spyOn(api, 'listRooms').mockResolvedValue([]);
    const confirmSpy = vi.spyOn(api, 'batchConfirmActionItems').mockResolvedValue({ updated_count: 1 });

    render(
      <ToastProvider>
        <ConfirmProvider>
          <WorkbenchPage meetingId={10} onBack={vi.fn()} />
        </ConfirmProvider>
      </ToastProvider>
    );

    const quickConfirmBtn = await screen.findByRole('button', { name: /一键确认 1 项待办/ });
    fireEvent.click(quickConfirmBtn);
    await waitFor(() => {
      expect(confirmSpy).toHaveBeenCalledWith([77], 'confirmed');
    });
  });

  it('applies latest DeepSeek V4.1 and Doubao Seed-ASR 2.0 presets in AdminPage settings', async () => {
    const { AdminPage } = await import('../src/pages/AdminPage');
    vi.spyOn(api, 'getDashboard').mockResolvedValue({
      organizations: 0,
      rooms: 0,
      participants: 0,
      meetings: 1,
      minutes: 1,
      action_items: 0,
      pending_action_items: 0,
      knowledge_documents: 0,
      glossary_terms: 0,
      templates: 0,
    });
    vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok' });
    vi.spyOn(api, 'getAdminAnalytics').mockResolvedValue({
      meetings_by_scene: [],
      meetings_by_status: [],
      action_items_by_status: [],
      action_items_by_priority: [],
      room_utilization: [],
      org_activity: [],
      agent_runs_by_type: [],
      total_transcript_segments: 0,
      total_audio_duration_sec: 0,
      knowledge_doc_count: 0,
      glossary_count: 0,
    });
    vi.spyOn(api, 'listOrganizations').mockResolvedValue([]);
    vi.spyOn(api, 'listRooms').mockResolvedValue([]);
    vi.spyOn(api, 'listParticipants').mockResolvedValue([]);
    vi.spyOn(api, 'listTemplates').mockResolvedValue([]);
    vi.spyOn(api, 'listMeetings').mockResolvedValue([]);
    vi.spyOn(api, 'listAdminMinutes').mockResolvedValue([]);
    vi.spyOn(api, 'listActionItems').mockResolvedValue([]);
    vi.spyOn(api, 'listAdminAgentRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getSettings').mockResolvedValue({
      llm_base_url: 'https://api.deepseek.com/v1',
      llm_model: 'deepseek-flash',
      asr_mode: 'local',
    });

    render(
      <ToastProvider>
        <ConfirmProvider>
          <AdminPage initialModule="settings" onOpenMeeting={vi.fn()} />
        </ConfirmProvider>
      </ToastProvider>
    );

    const dsFlashBtn = await screen.findByRole('button', { name: /DeepSeek V4\.1 Flash/ });
    const dsProBtn = screen.getByRole('button', { name: /DeepSeek V4 Pro/ });
    const doubaoBtn = screen.getByRole('button', { name: /豆包语音 2\.0 Flash/ });

    fireEvent.click(dsProBtn);
    const modelInput = screen.getByPlaceholderText(/deepseek-flash \/ deepseek-v4-pro/) as HTMLInputElement;
    expect(modelInput.value).toBe('deepseek-v4-pro');

    fireEvent.click(dsFlashBtn);
    expect(modelInput.value).toBe('deepseek-flash');

    fireEvent.click(doubaoBtn);
    const resourceInput = screen.getByPlaceholderText(/volc\.seedasr\.auc_turbo/) as HTMLInputElement;
    expect(resourceInput.value).toBe('volc.seedasr.auc_turbo');
  });
});
