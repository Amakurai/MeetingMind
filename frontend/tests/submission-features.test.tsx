// @vitest-environment jsdom
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { BilingualView } from '../src/components/BilingualView';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { EmailDraftModal } from '../src/components/EmailDraftModal';
import { MinutesEditor } from '../src/components/MinutesEditor';
import { ToastProvider } from '../src/components/Toast';
import type { EmailDraft, Meeting, MinutesDocument, TranscriptSegment } from '../src/types';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('api.getSettings 保留 Embedding 与默认语言配置并过滤全部 API Key', async () => {
  const fetchSpy = vi.fn(async () =>
    Response.json({
      llm_base_url: 'https://api.openai.com/v1',
      llm_model: 'gpt-4o-mini',
      llm_api_key: 'sk-secret-llm',
      has_llm_api_key: true,
      asr_mode: 'local',
      asr_api_key: 'sk-secret-asr',
      has_asr_api_key: false,
      embedding_base_url: 'https://embed.example/v1',
      embedding_model: 'text-embedding-3-small',
      embedding_api_key: 'sk-secret-emb',
      has_embedding_api_key: true,
      default_language: 'en',
      default_target_language: 'zh',
    })
  );
  vi.stubGlobal('fetch', fetchSpy);

  const settings = await api.getSettings();
  expect(settings.embedding_base_url).toBe('https://embed.example/v1');
  expect(settings.embedding_model).toBe('text-embedding-3-small');
  expect(settings.has_embedding_api_key).toBe(true);
  expect(settings.default_language).toBe('en');
  expect(settings.default_target_language).toBe('zh');
  expect(settings).not.toHaveProperty('llm_api_key');
  expect(settings).not.toHaveProperty('asr_api_key');
  expect(settings).not.toHaveProperty('embedding_api_key');
});

it('EmailDraftModal 支持自定义补充说明生成、保存编辑与删除草稿', async () => {
  const initialDraft: EmailDraft = {
    id: 11,
    meeting_id: 7,
    recipients: 'alice@example.com',
    subject: '【会议纪要】初版主题',
    body_markdown: '初版正文内容',
    language: 'zh',
  };

  vi.spyOn(api, 'listEmailDrafts').mockResolvedValue([]);
  const genSpy = vi.spyOn(api, 'generateEmailDraft').mockResolvedValue(initialDraft);
  const updateSpy = vi.spyOn(api, 'updateEmailDraft').mockResolvedValue({
    ...initialDraft,
    subject: '【会议纪要】修订后主题',
  });
  const deleteSpy = vi.spyOn(api, 'deleteEmailDraft').mockResolvedValue();

  render(
    <ToastProvider>
      <ConfirmProvider>
        <EmailDraftModal
          open
          onClose={vi.fn()}
          meetingId={7}
          meetingTitle="架构评审例会"
          participants={[{ id: 1, name: '林致远', email: 'lin@example.com' }]}
        />
      </ConfirmProvider>
    </ToastProvider>
  );

  const noteInput = await screen.findByLabelText('补充说明');
  fireEvent.change(noteInput, { target: { value: '语气正式，提醒周五前确认待办' } });
  fireEvent.click(screen.getByRole('button', { name: /一键生成邮件草稿/ }));

  await waitFor(() =>
    expect(genSpy).toHaveBeenCalledWith(7, {
      language: 'zh',
      recipients: undefined,
      custom_note: '语气正式，提醒周五前确认待办',
    })
  );

  const subjectInput = await screen.findByLabelText('邮件主题');
  fireEvent.change(subjectInput, { target: { value: '【会议纪要】修订后主题' } });
  fireEvent.click(screen.getByRole('button', { name: /保存修改/ }));

  await waitFor(() =>
    expect(updateSpy).toHaveBeenCalledWith(7, 11, {
      recipients: 'alice@example.com',
      subject: '【会议纪要】修订后主题',
      body_markdown: '初版正文内容',
      language: 'zh',
    })
  );

  fireEvent.click(screen.getByRole('button', { name: /删除/ }));
  fireEvent.click(await screen.findByRole('button', { name: '确认删除' }));
  await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith(7, 11));
});

it('BilingualView 支持单段译文内联校对并调用 updateTranscript 保存', async () => {
  const meeting: Meeting = {
    id: 9,
    title: '双语同传评审会',
    scene_type: 'meeting',
    status: 'in_progress',
    language: 'zh',
    target_language: 'en',
  };
  const segments: TranscriptSegment[] = [
    {
      id: 101,
      meeting_id: 9,
      seq_no: 1,
      speaker_name: '林致远',
      start_time: 0,
      end_time: 5,
      text: '我们采用混合检索架构提升召回率。',
      translated_text: 'We use hybrid retrieval.',
    },
  ];
  const updateSeg = vi.spyOn(api, 'updateTranscript').mockResolvedValue({
    ...segments[0],
    translated_text: 'We adopt a Hybrid RAG architecture to improve recall.',
  });
  const onRefresh = vi.fn(async () => {});

  render(
    <ToastProvider>
      <BilingualView
        meeting={meeting}
        segments={segments}
        minutes={null}
        onRefresh={onRefresh}
        onOpenLiveCaption={vi.fn()}
      />
    </ToastProvider>
  );

  fireEvent.click(screen.getByRole('button', { name: /校对译文/ }));
  const editor = screen.getByLabelText('编辑译文');
  fireEvent.change(editor, {
    target: { value: 'We adopt a Hybrid RAG architecture to improve recall.' },
  });
  fireEvent.click(screen.getByRole('button', { name: /保存译文/ }));

  await waitFor(() =>
    expect(updateSeg).toHaveBeenCalledWith(9, 101, {
      translated_text: 'We adopt a Hybrid RAG architecture to improve recall.',
    })
  );
  expect(onRefresh).toHaveBeenCalled();
});

it('MinutesEditor 支持可视化结构化卡片编辑与一键归档至知识库', async () => {
  const baseMinutes: MinutesDocument = {
    id: 50,
    meeting_id: 12,
    title: 'Q4 架构评审纪要',
    summary: '讨论了混合 RAG 与准实时同传方案。',
    sections_json: JSON.stringify([
      { title: '架构升级', timestamp: '00:10', summary: '核心架构结论', points: ['采用 BM25 + 向量混合检索'] },
    ]),
    decisions_json: JSON.stringify([{ decision: '周五前完成联调', owner: '林致远', timestamp: '00:40' }]),
    risks_json: JSON.stringify([]),
    markdown_content: '# Q4 架构评审纪要\n\n## 执行摘要\n讨论了混合 RAG 与准实时同传方案。\n',
    status: 'draft',
    current_version: 1,
  };

  const updatedMinutes: MinutesDocument = {
    ...baseMinutes,
    title: 'Q4 架构评审纪要（终稿）',
    current_version: 2,
  };

  const updateSpy = vi.spyOn(api, 'updateMeetingMinutes').mockResolvedValue(updatedMinutes);
  const archiveSpy = vi.spyOn(api, 'archiveMinutesToKnowledge').mockResolvedValue({
    id: 901,
    title: baseMinutes.title,
    category: 'historical_minutes',
    meeting_id: 12,
    content: baseMinutes.markdown_content,
  });
  const onRefresh = vi.fn(async () => {});

  render(
    <ToastProvider>
      <ConfirmProvider>
        <MinutesEditor
          meetingId={12}
          meetingTitle="Q4 架构评审"
          templates={[]}
          minutes={baseMinutes}
          versions={[]}
          runs={[]}
          liveTraces={[]}
          ragCitations={[]}
          onRefresh={onRefresh}
          onWriteError={vi.fn(async () => {})}
          onOpenEmailModal={vi.fn()}
        />
      </ConfirmProvider>
    </ToastProvider>
  );

  // One-click archive to knowledge base
  fireEvent.click(screen.getByRole('button', { name: /归档至知识库/ }));
  await waitFor(() => expect(archiveSpy).toHaveBeenCalledWith(12));

  // Open visual structured card editor, modify title & section points, and save
  fireEvent.click(screen.getByRole('button', { name: /可视化编辑卡片/ }));
  const titleInput = screen.getByLabelText('结构化纪要标题');
  fireEvent.change(titleInput, { target: { value: 'Q4 架构评审纪要（终稿）' } });

  const pointsTextarea = screen.getByPlaceholderText('每行输入一条议题要点...');
  fireEvent.change(pointsTextarea, {
    target: { value: '采用 BM25 + 向量混合检索\n新增 PDF/DOCX 真实文档解析' },
  });

  fireEvent.click(screen.getByRole('button', { name: /保存结构化新版本/ }));

  await waitFor(() =>
    expect(updateSpy).toHaveBeenCalledWith(
      12,
      expect.objectContaining({
        title: 'Q4 架构评审纪要（终稿）',
        expected_version: 1,
        sections_json: [
          expect.objectContaining({
            title: '架构升级',
            points: ['采用 BM25 + 向量混合检索', '新增 PDF/DOCX 真实文档解析'],
          }),
        ],
        markdown_content: expect.stringContaining('新增 PDF/DOCX 真实文档解析'),
      })
    )
  );
  expect(onRefresh).toHaveBeenCalledWith(updatedMinutes);
});
