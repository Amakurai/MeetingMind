// @vitest-environment jsdom
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { VersionHistoryPanel } from '../src/components/VersionHistoryPanel';
import { ToastProvider } from '../src/components/Toast';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { api } from '../src/api/client';
import type { MinutesDocument, MinutesVersion } from '../src/types';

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
