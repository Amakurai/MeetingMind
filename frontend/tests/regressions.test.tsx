// @vitest-environment jsdom
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

vi.mock('../src/utils/desktop', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/utils/desktop')>();
  return { ...actual, downloadFromUrl: vi.fn() };
});
vi.mock('../src/utils/wavRecorder', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/utils/wavRecorder')>();
  return {
    ...actual,
    createSingleShotVoiceRecorder: vi.fn(),
    startWavChunkStream: vi.fn(),
  };
});

import { api } from '../src/api/client';
import { AudioRecorderUploader } from '../src/components/AudioRecorderUploader';
import { BilingualView } from '../src/components/BilingualView';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { EmailDraftModal } from '../src/components/EmailDraftModal';
import { LiveCaptionModal } from '../src/components/LiveCaptionModal';
import { MinutesEditor } from '../src/components/MinutesEditor';
import { ToastProvider } from '../src/components/Toast';
import { TranscriptPanel } from '../src/components/TranscriptPanel';
import { VoiceQADrawer } from '../src/components/VoiceQADrawer';
import { MeetingsPage } from '../src/pages/MeetingsPage';
import type {
  EmailDraft,
  Meeting,
  MinutesDocument,
  SystemSettings,
  TranscriptSegment,
} from '../src/types';
import { downloadFromUrl } from '../src/utils/desktop';
import { createSingleShotVoiceRecorder, startWavChunkStream } from '../src/utils/wavRecorder';

const providers = (node: React.ReactNode) => (
  <ToastProvider>
    <ConfirmProvider>{node}</ConfirmProvider>
  </ToastProvider>
);

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(startWavChunkStream).mockReset();
  vi.mocked(createSingleShotVoiceRecorder).mockReset();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('保存邮件草稿期间继续输入的内容不会被响应覆盖，保存失败也不会导出旧稿', async () => {
  const draft: EmailDraft = {
    id: 11,
    meeting_id: 7,
    recipients: 'a@example.com',
    subject: '周会纪要',
    body_markdown: '旧正文',
    language: 'zh',
  };
  vi.spyOn(api, 'listEmailDrafts').mockResolvedValue([draft]);
  let finishSave!: (value: EmailDraft) => void;
  const pending = new Promise<EmailDraft>((resolve) => {
    finishSave = resolve;
  });
  const updateSpy = vi.spyOn(api, 'updateEmailDraft').mockReturnValueOnce(pending);
  vi.mocked(downloadFromUrl).mockResolvedValue({ ok: true } as never);

  render(providers(<EmailDraftModal open onClose={vi.fn()} meetingId={7} meetingTitle="周会" />));
  const body = (await screen.findByLabelText('邮件正文')) as HTMLTextAreaElement;
  expect(body.value).toBe('旧正文');

  fireEvent.change(body, { target: { value: '提交时的正文' } });
  fireEvent.click(screen.getByRole('button', { name: /保存修改/ }));
  await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
  fireEvent.change(body, { target: { value: '保存期间继续输入' } });
  await act(async () => {
    finishSave({ ...draft, body_markdown: '提交时的正文' });
    await pending;
  });
  await screen.findByText('邮件草稿修改已保存');
  expect(body.value).toBe('保存期间继续输入');

  updateSpy.mockRejectedValueOnce(new Error('网络错误'));
  fireEvent.change(body, { target: { value: '再次保存失败' } });
  fireEvent.click(screen.getByRole('button', { name: /保存修改/ }));
  await screen.findByText(/保存邮件草稿失败/);
  fireEvent.click(screen.getByRole('button', { name: /导出 \.eml/ }));
  await act(async () => {
    await Promise.resolve();
  });
  expect(downloadFromUrl).not.toHaveBeenCalled();
});

const qaProps = {
  meetingId: 7,
  meetingTitle: '周会',
  meetingLanguage: 'zh',
};

it('语音问答抽屉关闭时停止正在进行的录音，重新打开后可重新开始', async () => {
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn() } });
  vi.spyOn(api, 'getSqlExamples').mockResolvedValue([]);
  const handle = { stop: vi.fn(async () => new Blob()), cancel: vi.fn() };
  vi.mocked(createSingleShotVoiceRecorder).mockResolvedValueOnce(handle as never);
  const view = render(providers(<VoiceQADrawer open onClose={vi.fn()} {...qaProps} />));

  fireEvent.click(screen.getByTitle('点击录制语音提问'));
  await screen.findByTitle('点击结束录音并识别提问');
  view.rerender(providers(<VoiceQADrawer open={false} onClose={vi.fn()} {...qaProps} />));
  expect(handle.cancel).toHaveBeenCalledTimes(1);

  view.rerender(providers(<VoiceQADrawer open onClose={vi.fn()} {...qaProps} />));
  expect(screen.getByTitle('点击录制语音提问')).toBeTruthy();
});

it('语音问答在授权返回前关闭抽屉时，迟到句柄会被立即释放', async () => {
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn() } });
  vi.spyOn(api, 'getSqlExamples').mockResolvedValue([]);
  let finishStart!: (value: unknown) => void;
  const pending = new Promise((resolve) => {
    finishStart = resolve;
  });
  vi.mocked(createSingleShotVoiceRecorder).mockReturnValueOnce(pending as never);
  const view = render(providers(<VoiceQADrawer open onClose={vi.fn()} {...qaProps} />));
  fireEvent.click(screen.getByTitle('点击录制语音提问'));
  view.rerender(providers(<VoiceQADrawer open={false} onClose={vi.fn()} {...qaProps} />));
  const late = { stop: vi.fn(), cancel: vi.fn() };
  await act(async () => {
    finishStart(late);
    await pending;
  });
  expect(late.cancel).toHaveBeenCalledTimes(1);
  view.rerender(providers(<VoiceQADrawer open onClose={vi.fn()} {...qaProps} />));
  expect(screen.getByTitle('点击录制语音提问')).toBeTruthy();
});

it('准实时同传在麦克风启动完成前离开页面时会释放迟到句柄并解除忙碌', async () => {
  vi.stubGlobal('WebSocket', class {
    static OPEN = 1;
    readyState = 0;
    close = vi.fn();
    send = vi.fn();
  });
  vi.stubGlobal('MediaRecorder', Object.assign(vi.fn(), { isTypeSupported: () => true }));
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn() } });
  const settings: SystemSettings = {
    asr_mode: 'local',
    has_offline_model: true,
    llm_base_url: '',
    llm_model: '',
  };
  vi.spyOn(api, 'getSettings').mockResolvedValue(settings);
  let finishStart!: (value: unknown) => void;
  const pending = new Promise((resolve) => {
    finishStart = resolve;
  });
  vi.mocked(startWavChunkStream).mockReturnValueOnce(pending as never);
  const onBusyChange = vi.fn();
  const meeting: Meeting = {
    id: 7,
    title: '周会',
    scene_type: 'meeting',
    status: 'in_progress',
    language: 'zh',
    target_language: 'en',
  };
  const view = render(
    providers(
      <AudioRecorderUploader
        meeting={meeting}
        speakers={['小林']}
        onSegmentsAdded={vi.fn()}
        onMeetingUpdated={vi.fn()}
        onBusyChange={onBusyChange}
      />
    )
  );
  await screen.findByText(/本地 Whisper 识别/);
  fireEvent.click(screen.getByRole('button', { name: /准实时同传收音/ }));
  await waitFor(() => expect(startWavChunkStream).toHaveBeenCalledTimes(1));
  expect(onBusyChange).toHaveBeenLastCalledWith(true);
  view.unmount();
  expect(onBusyChange).toHaveBeenLastCalledWith(false);
  const late = { stop: vi.fn(async () => {}) };
  await act(async () => {
    finishStart(late);
    await pending;
  });
  expect(late.stop).toHaveBeenCalledTimes(1);
});

it('同传大屏在关闭时取消尚未完成的麦克风启动，迟到句柄会被立即停止', async () => {
  vi.stubGlobal('WebSocket', class {
    static OPEN = 1;
    readyState = 0;
    close = vi.fn();
  });
  let finishStart!: (value: unknown) => void;
  const pending = new Promise((resolve) => {
    finishStart = resolve;
  });
  vi.mocked(startWavChunkStream).mockReturnValueOnce(pending as never);
  const meeting: Meeting = {
    id: 7,
    title: '周会',
    scene_type: 'meeting',
    status: 'in_progress',
    language: 'zh',
    target_language: 'en',
  };
  const captionProps = {
    onClose: vi.fn(),
    meeting,
    segments: [],
    speakers: ['小林'],
    onRefresh: vi.fn(async () => {}),
  };
  const view = render(providers(<LiveCaptionModal open {...captionProps} />));
  fireEvent.click(screen.getByText('麦克风实时同传'));
  await waitFor(() => expect(startWavChunkStream).toHaveBeenCalledTimes(1));
  view.rerender(providers(<LiveCaptionModal open={false} {...captionProps} />));
  const late = { stop: vi.fn(async () => {}) };
  await act(async () => {
    finishStart(late);
    await pending;
  });
  expect(late.stop).toHaveBeenCalledTimes(1);
});

it('筛选转写时隐藏“与下一条合并”，避免合并不在屏幕上的隐藏片段', async () => {
  vi.spyOn(api, 'getTranscriptStats').mockRejectedValue(new Error('无统计数据'));
  const base: TranscriptSegment = {
    id: 1,
    meeting_id: 7,
    seq_no: 1,
    speaker_name: '小林',
    start_time: 0,
    end_time: 2,
    text: 'alpha one',
  };
  const segments: TranscriptSegment[] = [
    base,
    { ...base, id: 2, seq_no: 2, text: 'hidden middle' },
    { ...base, id: 3, seq_no: 3, text: 'alpha again' },
  ];
  render(
    providers(<TranscriptPanel meetingId={7} segments={segments} onRefresh={vi.fn(async () => {})} />)
  );
  expect(screen.getAllByTitle('与下一条片段合并')).toHaveLength(2);
  expect(screen.getByRole('button', { name: '编辑第 #2 条转写片段' })).toBeTruthy();
  fireEvent.change(screen.getByPlaceholderText('检索发言内容或说话人...'), {
    target: { value: 'alpha' },
  });
  expect(screen.queryAllByTitle('与下一条片段合并')).toHaveLength(0);
  fireEvent.change(screen.getByPlaceholderText('检索发言内容或说话人...'), {
    target: { value: '' },
  });
  expect(screen.getAllByTitle('与下一条片段合并')).toHaveLength(2);
});

it('会议卡片可以用键盘 Enter/空格进入工作台', async () => {
  const meeting: Meeting = {
    id: 3,
    title: '架构评审会',
    scene_type: 'meeting',
    status: 'scheduled',
    language: 'zh',
    target_language: 'en',
  };
  vi.spyOn(api, 'listMeetings').mockResolvedValue([meeting]);
  vi.spyOn(api, 'getDashboard').mockRejectedValue(new Error('未模拟'));
  vi.spyOn(api, 'listOrganizations').mockResolvedValue([]);
  vi.spyOn(api, 'listRooms').mockResolvedValue([]);
  vi.spyOn(api, 'listTemplates').mockResolvedValue([]);
  vi.spyOn(api, 'listParticipants').mockResolvedValue([]);
  vi.spyOn(api, 'getSettings').mockRejectedValue(new Error('未模拟'));
  const onSelectMeeting = vi.fn();
  render(providers(<MeetingsPage onSelectMeeting={onSelectMeeting} onGoAdmin={vi.fn()} />));
  const card = await screen.findByRole('button', { name: '进入会议：架构评审会' });
  card.focus();
  fireEvent.keyDown(card, { key: 'Enter' });
  fireEvent.keyDown(card, { key: ' ' });
  expect(onSelectMeeting).toHaveBeenCalledTimes(2);
  expect(onSelectMeeting).toHaveBeenCalledWith(3);
  expect(screen.getByRole('button', { name: '删除会议：架构评审会' })).toBeTruthy();
});

const baseMinutes: MinutesDocument = {
  id: 50,
  meeting_id: 12,
  title: 'Q4 架构评审纪要',
  summary: '讨论了混合 RAG 与准实时同传方案。',
  sections_json: JSON.stringify([
    { title: '架构升级', timestamp: '00:10', summary: '核心架构结论', points: ['采用混合检索'] },
  ]),
  decisions_json: JSON.stringify([{ decision: '周五前完成联调', owner: '张磊', timestamp: '00:40' }]),
  risks_json: JSON.stringify([]),
  markdown_content: '# Q4 架构评审纪要\n\n## 执行摘要\n讨论了混合 RAG 与准实时同传方案。\n',
  status: 'draft',
  current_version: 1,
};

function editorUi(minutes: MinutesDocument, handlers: {
  onDirtyChange?: (dirty: boolean, discard?: () => void) => void;
  onRefresh?: (updated: MinutesDocument) => Promise<void>;
}) {
  return providers(
    <MinutesEditor
      meetingId={12}
      meetingTitle="Q4 架构评审"
      templates={[]}
      minutes={minutes}
      versions={[]}
      runs={[]}
      liveTraces={[]}
      ragCitations={[]}
      onRefresh={handlers.onRefresh ?? vi.fn(async () => {})}
      onWriteError={vi.fn(async () => {})}
      onOpenEmailModal={vi.fn()}
      onDirtyChange={handlers.onDirtyChange}
    />
  );
}

it('结构化卡片修改纳入未保存保护，旧版本卡片不能覆盖新版本', async () => {
  const updateSpy = vi.spyOn(api, 'updateMeetingMinutes');
  const onDirtyChange = vi.fn();
  const view = render(editorUi(baseMinutes, { onDirtyChange }));
  fireEvent.click(screen.getByRole('button', { name: /可视化编辑卡片/ }));
  const titleInput = screen.getByLabelText('结构化纪要标题') as HTMLInputElement;
  expect(titleInput.value).toBe('Q4 架构评审纪要');
  expect(onDirtyChange).toHaveBeenLastCalledWith(false, undefined);

  fireEvent.change(titleInput, { target: { value: '本地卡片修订' } });
  await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true, expect.any(Function)));

  // Another writer saves v2 while this editor still holds the v1-based card draft.
  const v2: MinutesDocument = {
    ...baseMinutes,
    title: 'Q4 架构评审纪要 v2',
    current_version: 2,
    markdown_content: '# Q4 架构评审纪要 v2\n',
  };
  view.rerender(editorUi(v2, { onDirtyChange }));
  expect(titleInput.value).toBe('本地卡片修订');
  expect(screen.getByText(/卡片草稿基于 v1，当前纪要已更新至 v2/)).toBeTruthy();
  const saveButton = screen.getByRole('button', { name: /保存结构化新版本/ }) as HTMLButtonElement;
  expect(saveButton.disabled).toBe(true);
  fireEvent.click(saveButton);
  expect(updateSpy).not.toHaveBeenCalled();

  // Explicit discard reloads the latest server copy and clears the dirty flag.
  fireEvent.click(screen.getByRole('button', { name: /放弃卡片修改并载入 v2/ }));
  fireEvent.click(await screen.findByRole('button', { name: '放弃并载入' }));
  await waitFor(() => expect(screen.getByLabelText('结构化纪要标题')).toHaveProperty('value', 'Q4 架构评审纪要 v2'));
  expect(screen.queryByText(/卡片草稿基于 v1/)).toBeNull();
  expect(onDirtyChange).toHaveBeenLastCalledWith(false, undefined);
});

it('结构化卡片有未保存修改时点取消需要确认', async () => {
  render(editorUi(baseMinutes, {}));
  fireEvent.click(screen.getByRole('button', { name: /可视化编辑卡片/ }));
  fireEvent.change(screen.getByLabelText('结构化执行摘要'), { target: { value: '本地修改的摘要' } });
  fireEvent.click(screen.getByRole('button', { name: /取消/ }));
  fireEvent.click(await screen.findByRole('button', { name: '继续编辑' }));
  expect(screen.getByLabelText('结构化执行摘要')).toBeTruthy();

  fireEvent.click(screen.getByRole('button', { name: /取消/ }));
  fireEvent.click(await screen.findByRole('button', { name: '放弃修改' }));
  await waitFor(() => expect(screen.queryByLabelText('结构化执行摘要')).toBeNull());
});

it('纪要译文草稿纳入脏状态，旧译文草稿不能覆盖新版本', async () => {
  const updateSpy = vi.spyOn(api, 'updateMeetingMinutes');
  const onDirtyChange = vi.fn();
  const meeting: Meeting = {
    id: 12,
    title: '双语会议',
    scene_type: 'meeting',
    status: 'in_progress',
    language: 'zh',
    target_language: 'en',
  };
  const v1: MinutesDocument = { ...baseMinutes, translated_markdown: 'Minutes translation v1' };
  const view = render(
    providers(
      <BilingualView
        meeting={meeting}
        segments={[]}
        minutes={v1}
        onRefresh={vi.fn(async () => {})}
        onOpenLiveCaption={vi.fn()}
        onDirtyChange={onDirtyChange}
      />
    )
  );
  fireEvent.click(screen.getByRole('button', { name: /纪要全文双语/ }));
  fireEvent.click(screen.getByRole('button', { name: /编辑纪要译文/ }));
  const editor = screen.getByLabelText('编辑纪要译文') as HTMLTextAreaElement;
  expect(editor.value).toBe('Minutes translation v1');
  fireEvent.change(editor, { target: { value: '本地译文修改' } });
  await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true));

  const v2: MinutesDocument = {
    ...v1,
    current_version: 2,
    translated_markdown: 'Minutes translation v2',
  };
  view.rerender(
    providers(
      <BilingualView
        meeting={meeting}
        segments={[]}
        minutes={v2}
        onRefresh={vi.fn(async () => {})}
        onOpenLiveCaption={vi.fn()}
        onDirtyChange={onDirtyChange}
      />
    )
  );
  expect(editor.value).toBe('本地译文修改');
  expect(screen.getByText(/译文草稿基于 v1，当前纪要已更新至 v2/)).toBeTruthy();
  const saveButton = screen.getByRole('button', { name: /保存纪要译文/ }) as HTMLButtonElement;
  expect(saveButton.disabled).toBe(true);
  fireEvent.click(saveButton);
  expect(updateSpy).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: /放弃译文草稿并载入 v2/ }));
  fireEvent.click(await screen.findByRole('button', { name: '放弃并载入' }));
  await waitFor(() => expect(screen.getByLabelText('编辑纪要译文')).toHaveProperty('value', 'Minutes translation v2'));
  expect(screen.queryByText(/译文草稿基于 v1/)).toBeNull();
  expect(onDirtyChange).toHaveBeenLastCalledWith(false);
});

it('单段译文修改上报脏状态，取消前需要确认放弃', async () => {
  const onDirtyChange = vi.fn();
  const meeting: Meeting = {
    id: 12,
    title: '双语会议',
    scene_type: 'meeting',
    status: 'in_progress',
    language: 'zh',
    target_language: 'en',
  };
  const segment: TranscriptSegment = {
    id: 5,
    meeting_id: 12,
    seq_no: 1,
    speaker_name: '小林',
    start_time: 0,
    end_time: 3,
    text: '原文',
    translated_text: '旧译文',
  };
  render(
    providers(
      <BilingualView
        meeting={meeting}
        segments={[segment]}
        minutes={null}
        onRefresh={vi.fn(async () => {})}
        onOpenLiveCaption={vi.fn()}
        onDirtyChange={onDirtyChange}
      />
    )
  );
  fireEvent.click(screen.getByTitle('人工校对译文'));
  fireEvent.change(screen.getByLabelText('编辑译文'), { target: { value: '校对后的译文' } });
  await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true));
  fireEvent.click(screen.getByRole('button', { name: /取消/ }));
  fireEvent.click(await screen.findByRole('button', { name: '继续编辑' }));
  expect((screen.getByLabelText('编辑译文') as HTMLTextAreaElement).value).toBe('校对后的译文');

  fireEvent.click(screen.getByRole('button', { name: /取消/ }));
  fireEvent.click(await screen.findByRole('button', { name: '放弃修改' }));
  await waitFor(() => expect(screen.queryByLabelText('编辑译文')).toBeNull());
  expect(screen.getByText('旧译文')).toBeTruthy();
  expect(onDirtyChange).toHaveBeenLastCalledWith(false);
});
