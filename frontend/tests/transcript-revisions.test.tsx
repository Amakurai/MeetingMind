// @vitest-environment jsdom
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { BilingualView } from '../src/components/BilingualView';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { ToastProvider } from '../src/components/Toast';
import { TranscriptPanel } from '../src/components/TranscriptPanel';
import type { TranscriptSegment } from '../src/types';

const segment: TranscriptSegment = {
  id: 4, meeting_id: 7, seq_no: 1, start_time: 0, end_time: 2, speaker_name: '小王',
  text: '周一发布', cleaned_text: '周一发布。', translated_text: 'Release on Monday.',
};
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function openEditor() {
  const refresh = vi.fn().mockResolvedValue(undefined);
  vi.spyOn(api, 'getTranscriptStats').mockRejectedValue(new Error('无统计数据'));
  const save = vi.spyOn(api, 'updateTranscript').mockImplementation(async (_, __, data) =>
    ({ ...segment, ...data, translated_text: null }));
  render(
    <ToastProvider>
      <ConfirmProvider>
        <TranscriptPanel meetingId={7} segments={[segment]} onRefresh={refresh} />
      </ConfirmProvider>
    </ToastProvider>
  );
  fireEvent.click(screen.getByTitle('行内校对编辑'));
  return { save, refresh };
}

it('校对原文时可以返回保留整理句，确认后才清除旧内容并提示重译', async () => {
  const { save, refresh } = openEditor();
  fireEvent.change(screen.getByLabelText('原转写'), { target: { value: '周五发布' } });
  fireEvent.click(screen.getByText('保存校对'));
  fireEvent.click(await screen.findByText('返回校对'));
  await waitFor(() => expect(screen.getByText('保存校对').closest('button')?.disabled).toBe(false));
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByDisplayValue('周五发布')).toBeTruthy();
  fireEvent.click(screen.getByText('保存校对'));
  fireEvent.click(await screen.findByText('使用新原文'));
  await screen.findByText(/旧译文已清除/);
  expect(save).toHaveBeenCalledWith(7, 4, { text: '周五发布', cleaned_text: null, speaker_name: '小王' });
  expect(refresh).toHaveBeenCalledTimes(1);
});

it('主动清空整理句时明确提交 null，不再被省略', async () => {
  const { save } = openEditor();
  fireEvent.change(screen.getByLabelText('整理句'), { target: { value: '' } });
  fireEvent.click(screen.getByText('保存校对'));
  await screen.findByText(/旧译文已清除/);
  expect(save).toHaveBeenCalledWith(7, 4, expect.objectContaining({ cleaned_text: null }));
});

it('更换目标语言后翻译失败时，原有译文仍标注为上次成功的语种', async () => {
  const refresh = vi.fn();
  vi.spyOn(api, 'translateMeeting').mockRejectedValue(new Error('云端未返回完整译文'));
  render(
    <ToastProvider>
      <BilingualView
        meeting={{ id: 7, title: '发布会', scene_type: 'meeting', status: 'draft', language: 'zh', target_language: 'en' }}
        segments={[segment]} minutes={null} onRefresh={refresh} onOpenLiveCaption={vi.fn()} />
    </ToastProvider>
  );
  fireEvent.change(screen.getByLabelText('目标语言'), { target: { value: 'ja' } });
  fireEvent.click(screen.getByRole('button', { name: /AI 双语翻译与润色/ }));
  await screen.findByText(/翻译失败/);
  expect(screen.getByText(/下方仍为已保存的 English/)).toBeTruthy();
  expect(screen.getByText(/AI 同传译文与术语润色（English/)).toBeTruthy();
  expect(screen.getByText('Release on Monday.')).toBeTruthy();
  expect(refresh).not.toHaveBeenCalled();
});
