// @vitest-environment jsdom
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../src/App';
import { api } from '../src/api/client';
import type { Meeting, MinutesDocument } from '../src/types';

// Exercise navigation and editing with the real dialogs, but no microphone or server.
vi.mock('../src/components/AudioRecorderUploader', () => ({
  AudioRecorderUploader: ({ onBusyChange, onMeetingUpdated }: {
    onBusyChange: (busy: boolean) => void;
    onMeetingUpdated: () => void;
  }) => (
    <>
      <button onClick={() => onBusyChange(true)}>开始录音</button>
      <button onClick={() => onBusyChange(false)}>处理完成</button>
      <button onClick={onMeetingUpdated}>刷新详情</button>
    </>
  ),
}));

const meeting = (id: number): Meeting => ({
  id, title: `会议 ${id}`, status: 'in_progress', scene_type: 'meeting', language: 'zh', target_language: 'en',
});
const minutes = (id: number, markdown: string, version = 2): MinutesDocument => ({
  id, meeting_id: id, current_version: version, title: `纪要 ${id}`,
  summary: '摘要', markdown_content: markdown, status: 'draft',
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok' });
  vi.spyOn(api, 'listMeetings').mockResolvedValue([meeting(1), meeting(2)]);
  vi.spyOn(api, 'getMeeting').mockImplementation(async (id) => meeting(id));
  vi.spyOn(api, 'getMeetingMinutes').mockImplementation(async (id) => minutes(id, `原文 ${id}`));
  vi.spyOn(api, 'listMinutesVersions').mockImplementation(async (id) =>
    [1, 2].map((v) => ({
      id: v, minutes_id: id, meeting_id: id, title: `纪要 ${id}`, version_number: v, markdown_content: '历史正文',
    }))
  );
  vi.spyOn(api, 'getDashboard').mockRejectedValue(new Error('暂无统计'));
  vi.spyOn(api, 'getTranscriptStats').mockRejectedValue(new Error('暂无统计'));
  for (const method of [
    'listOrganizations', 'listRooms', 'listTemplates', 'listParticipants', 'listAgentRuns',
    'listTranscripts', 'listActionItems', 'listKnowledgeDocs', 'listGlossary', 'getSqlExamples',
  ] as const) {
    vi.spyOn(api, method).mockResolvedValue([]);
  }
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const click = (text: string | RegExp) => fireEvent.click(screen.getByText(text));
const change = (input: HTMLElement, value: string) => fireEvent.change(input, { target: { value } });
const wouldWarn = () => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
async function openMeeting() {
  render(<App />);
  fireEvent.click(await screen.findByText('会议 1'));
  await screen.findByText('开始录音');
}
async function startDraft() {
  await openMeeting();
  click('纪要编辑与版本');
  click('Markdown 编辑');
  const body = screen.getByDisplayValue('原文 1');
  change(body, '人工修改');
  return body;
}
async function chooseMeeting(id: number) {
  fireEvent.keyDown(window, { ctrlKey: true, key: 'k' });
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^会议 ${id} `) }));
}

it('保存响应只确认提交时的内容，保留后续正文和新修订说明', async () => {
  const pending = deferred<MinutesDocument>();
  const save = vi.spyOn(api, 'updateMeetingMinutes')
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(minutes(1, '继续补充', 4));
  const body = await startDraft();
  const note = screen.getByPlaceholderText(/填写本次修订/);
  change(note, '第一份说明');
  click(/^保存为新版本/);
  expect(save).toHaveBeenCalledWith(1, expect.objectContaining({
    markdown_content: '人工修改', change_note: '第一份说明', expected_version: 2,
  }));
  expect((screen.getByText(/一键运行全流程/) as HTMLButtonElement).disabled).toBe(true);
  change(body, '继续补充');
  change(note, '新说明');
  await act(async () => pending.resolve(minutes(1, '人工修改', 3)));
  expect(screen.getByDisplayValue('继续补充')).toBe(body);
  expect(screen.getByDisplayValue('新说明')).toBe(note);
  expect(wouldWarn()).toBe(true);
  click(/^保存为新版本/);
  await screen.findByText('已保存为新版本 v4');
  expect(save).toHaveBeenLastCalledWith(1, expect.objectContaining({ expected_version: 3 }));
  expect(screen.queryByText('有未保存修改')).toBeNull();
  expect((note as HTMLInputElement).value).toBe('');
  expect(wouldWarn()).toBe(false);
});

it.each([
  ['一键运行全流程纪要 Agent', '确认重新生成'],
  ['重新运行纪要 Agent', '确认重新生成'],
  ['回滚到此版本', '确认回滚'],
])('%s 在取消时不写入，确认只覆盖已确认的草稿', async (action, confirmText) => {
  const pending = deferred<MinutesDocument>();
  const generate = vi.spyOn(api, 'generateMinutes').mockImplementation(async () => ({ minutes: await pending.promise }));
  const rollback = vi.spyOn(api, 'rollbackMinutesVersion').mockReturnValue(pending.promise);
  const body = await startDraft();
  click(action);
  click('继续编辑');
  expect(generate).not.toHaveBeenCalled();
  expect(rollback).not.toHaveBeenCalled();
  expect(screen.getByDisplayValue('人工修改')).toBe(body);
  click(action);
  click(confirmText);
  await waitFor(() => expect(action === '回滚到此版本' ? rollback : generate).toHaveBeenCalledTimes(1));
  change(body, '确认之后又补了一句');
  await act(async () => pending.resolve(minutes(1, '替换结果', 3)));
  expect(screen.getByDisplayValue('确认之后又补了一句')).toBe(body);
  expect(wouldWarn()).toBe(true);
  click('结构化视图');
  click('放弃修改');
  await screen.findByText('人工编辑并保存新版本');
  click('Markdown 编辑');
  expect(screen.getByDisplayValue('替换结果')).toBeTruthy();
});

it('全流程失败保留草稿，再次确认成功后才替换原稿', async () => {
  vi.spyOn(api, 'generateMinutes')
    .mockRejectedValueOnce(new Error('连接失败'))
    .mockResolvedValueOnce({ minutes: minutes(1, '生成结果', 3) });
  await startDraft();
  click(/一键运行全流程/);
  click('确认重新生成');
  await screen.findByText(/运行纪要 Agent 失败/);
  expect(screen.getByDisplayValue('人工修改')).toBeTruthy();
  expect(wouldWarn()).toBe(true);
  click(/一键运行全流程/);
  click('确认重新生成');
  await screen.findByDisplayValue('生成结果');
  expect(wouldWarn()).toBe(false);
});

it('切标签、命令面板打开当前会议和跨会议跳转均可取消放弃草稿', async () => {
  await startDraft();
  click('转写与实时输入');
  click('继续编辑');
  await chooseMeeting(1);
  click('留在本页');
  expect(screen.getByDisplayValue('人工修改')).toBeTruthy();
  await chooseMeeting(2);
  click('放弃并离开');
  await screen.findByTitle(/当前会议.*会议 2/);
  expect(wouldWarn()).toBe(false);
  click('纪要编辑与版本');
  click('Markdown 编辑');
  expect(screen.getByDisplayValue('原文 2')).toBeTruthy();
});

it('音频处理期间阻止离开、切标签及切会议，完成后恢复导航', async () => {
  await openMeeting();
  click('开始录音');
  expect(wouldWarn()).toBe(true);
  click('纪要编辑与版本');
  expect(screen.getByText(/请先结束录音/)).toBeTruthy();
  fireEvent.keyDown(window, { ctrlKey: true, key: '1' });
  fireEvent.click(screen.getByTitle('返回会议列表'));
  await chooseMeeting(2);
  expect(api.getMeeting).toHaveBeenCalledTimes(1);
  expect(screen.getByTitle(/当前会议.*会议 1/)).toBeTruthy();
  click('处理完成');
  expect(wouldWarn()).toBe(false);
  await chooseMeeting(2);
  await screen.findByTitle(/当前会议.*会议 2/);
});

it('全流程运行时新开始的录音不会被自动跳转打断', async () => {
  const generation = deferred<{ minutes: MinutesDocument }>();
  vi.spyOn(api, 'generateMinutes').mockReturnValueOnce(generation.promise);
  await openMeeting();
  click(/一键运行全流程/);
  click('开始录音');
  await act(async () => generation.resolve({ minutes: minutes(1, '新纪要', 3) }));
  expect(screen.getByText(/全流程纪要 Agent 完成/)).toBeTruthy();
  expect(wouldWarn()).toBe(true);
  click('处理完成');
  click('纪要编辑与版本');
  click('Markdown 编辑');
  expect(screen.getByDisplayValue('新纪要')).toBeTruthy();
});

it('切换会议会清空旧标题，迟到的刷新与全流程结果不能切回纪要页', async () => {
  await openMeeting();
  const detail = deferred<Meeting>();
  const second = deferred<Meeting>();
  const generation = deferred<{ minutes: MinutesDocument }>();
  vi.mocked(api.getMeeting).mockReturnValueOnce(detail.promise).mockReturnValueOnce(second.promise);
  vi.spyOn(api, 'generateMinutes').mockReturnValueOnce(generation.promise);
  click('刷新详情');
  click(/一键运行全流程/);
  await chooseMeeting(2);
  await screen.findByTitle(/当前会议.*工作台视图/);
  await act(async () => second.resolve(meeting(2)));
  await act(async () => {
    detail.resolve(meeting(1));
    generation.resolve({ minutes: minutes(1, '旧结果', 3) });
  });
  expect(screen.getByTitle(/当前会议.*会议 2/)).toBeTruthy();
  expect(screen.getByText('开始录音')).toBeTruthy();
  expect(screen.queryByText(/全流程纪要 Agent 完成/)).toBeNull();
});

it('语音问答连接失败后可以重试，切换会议会中止旧流并清空问答', async () => {
  const stream = vi.spyOn(api, 'streamMeetingQA')
    .mockRejectedValueOnce(new Error('服务断开'))
    .mockImplementationOnce(async (_id, _q, _callbacks, signal) => new Promise((_, reject) => {
      signal?.addEventListener('abort', () => reject(new DOMException('中止', 'AbortError')));
    }));
  await openMeeting();
  click('流式语音问答');
  const input = screen.getByPlaceholderText(/提问会议结论/);
  change(input, '会议一的问题');
  click('提问');
  await screen.findByText(/问答请求异常：服务断开/);
  change(input, '继续问');
  click('提问');
  await chooseMeeting(2);
  await screen.findByTitle(/当前会议.*会议 2/);
  expect(stream.mock.calls[1][3]?.aborted).toBe(true);
  expect(screen.queryByPlaceholderText(/提问会议结论/)).toBeNull();
  click('流式语音问答');
  expect(screen.queryByText('继续问')).toBeNull();
});
