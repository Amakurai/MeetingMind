// @vitest-environment jsdom
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { AudioRecorderUploader } from '../src/components/AudioRecorderUploader';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { ToastProvider } from '../src/components/Toast';
import type { AudioUploadResult, Meeting, SystemSettings, TranscriptSegment } from '../src/types';

const meeting: Meeting = {
  id: 7, title: '产品例会', scene_type: 'meeting', status: 'in_progress', language: 'zh', target_language: 'en',
};
const withTranscript: Meeting = {
  ...meeting, audio_file_path: 'old.wav', transcript_count: 1, updated_at: '2026-12-21T08:00:00.123456',
};
const settings: SystemSettings = {
  asr_mode: 'local', has_offline_model: true, llm_base_url: '', llm_model: '',
};
const segment: TranscriptSegment = {
  id: 23, meeting_id: 7, seq_no: 1, speaker_name: '小林', text: '明天开会', start_time: 0, end_time: 2,
};
const saved: AudioUploadResult = {
  status: 'transcribed', engine: 'local', audio_file_path: 'new.webm', audio_duration_sec: 2,
  energy_segment_count: 1, replaced_existing: false, segments: [segment], message: '识别完成',
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

// Keep stop() separate from delivery of the final dataavailable and stop events.
class Recorder {
  mimeType = 'audio/webm';
  state = 'inactive';
  ondataavailable?: (event: { data: Blob }) => void;
  onstop?: () => void;
  onerror?: () => void;
  start = vi.fn(() => { this.state = 'recording'; });
  stop = vi.fn(() => { this.state = 'inactive'; });
  finish() {
    this.state = 'inactive';
    this.ondataavailable?.({ data: new Blob(['tail']) });
    this.onstop?.();
  }
}

const track = { stop: vi.fn() };
const stream = { getTracks: () => [track] };
const getUserMedia = vi.fn(async () => stream);
let recorder: Recorder;
let socket: { close: () => void; onmessage?: (event: { data: string }) => void };

beforeEach(() => {
  recorder = new Recorder();
  socket = { close: vi.fn() };
  vi.stubGlobal('WebSocket', vi.fn(() => socket));
  vi.stubGlobal('MediaRecorder', Object.assign(vi.fn(() => recorder), { isTypeSupported: () => true }));
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } });
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn(() => 'blob:recording');
    static revokeObjectURL = vi.fn();
  });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('未模拟的网络请求')));
  vi.spyOn(api, 'getSettings').mockResolvedValue(settings);
  vi.spyOn(api, 'getMeeting').mockResolvedValue(withTranscript);
  vi.spyOn(api, 'uploadAudio').mockResolvedValue(saved);
  vi.spyOn(api, 'retranscribeAudio').mockResolvedValue(saved);
  vi.spyOn(api, 'pushRealtimeTranscript').mockResolvedValue([segment]);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

function renderUploader(audio_file_path?: string) {
  const handlers = { onSegmentsAdded: vi.fn(), onMeetingUpdated: vi.fn(), onBusyChange: vi.fn() };
  const view = render(
    <ToastProvider>
      <ConfirmProvider>
        <AudioRecorderUploader meeting={{ ...meeting, audio_file_path }} speakers={['小林']} {...handlers} />
      </ConfirmProvider>
    </ToastProvider>
  );
  return { ...view, ...handlers };
}
async function ready(path?: string) {
  const view = renderUploader(path);
  await screen.findByText(/本地 Whisper 识别/);
  return view;
}
const click = (label: string) => fireEvent.click(screen.getByText(label));
const drop = (file: File) => fireEvent.drop(screen.getByText('选择文件'), { dataTransfer: { files: [file] } });
async function startRecording() {
  click('本地录音');
  return screen.findByRole('button', { name: /停止并保存/ });
}
async function recordClip() {
  fireEvent.click(await startRecording());
  await act(async () => recorder.finish());
}

it.each(['取消授权等待', '卸载组件'])('%s 后迟到的麦克风权限只释放音轨，不启动录音', async (action) => {
  const permission = deferred<typeof stream>();
  getUserMedia.mockReturnValueOnce(permission.promise);
  const { unmount, onBusyChange } = await ready();
  click('本地录音');
  expect(onBusyChange).toHaveBeenLastCalledWith(true);
  if (action === '卸载组件') unmount();
  else click('取消等待授权');
  expect(onBusyChange).toHaveBeenLastCalledWith(false);
  await act(async () => permission.resolve(stream));
  expect(track.stop).toHaveBeenCalledTimes(1);
  expect(recorder.start).not.toHaveBeenCalled();
  expect(api.uploadAudio).not.toHaveBeenCalled();
});

it('录音中卸载会关闭设备与连接，迟到的停止事件不会上传', async () => {
  const { unmount } = await ready();
  await startRecording();
  unmount();
  expect(recorder.stop).toHaveBeenCalledTimes(1);
  expect(track.stop).toHaveBeenCalledTimes(1);
  expect(socket.close).toHaveBeenCalledTimes(1);
  await act(async () => recorder.finish());
  expect(api.uploadAudio).not.toHaveBeenCalled();
});

it('重复点击停止只提交一次，包含最后一段数据，上传完成前保持忙碌', async () => {
  const upload = deferred<AudioUploadResult>();
  vi.mocked(api.uploadAudio).mockReturnValueOnce(upload.promise);
  const { onBusyChange, onSegmentsAdded, onMeetingUpdated } = await ready();
  const stop = await startRecording();
  recorder.ondataavailable?.({ data: new Blob(['head']) });
  fireEvent.click(stop);
  fireEvent.click(stop);
  expect(recorder.stop).toHaveBeenCalledTimes(1);
  expect(api.uploadAudio).not.toHaveBeenCalled();
  await act(async () => recorder.finish());
  expect(track.stop).toHaveBeenCalledTimes(1);
  expect(api.uploadAudio).toHaveBeenCalledTimes(1);
  expect(vi.mocked(api.uploadAudio).mock.calls[0][1].size).toBe(8);
  expect(onBusyChange).toHaveBeenLastCalledWith(true);
  expect(onSegmentsAdded).not.toHaveBeenCalled();
  await act(async () => upload.resolve(saved));
  expect(onSegmentsAdded).toHaveBeenCalledWith([segment], false);
  expect(onMeetingUpdated).toHaveBeenCalledTimes(1);
  expect(onBusyChange).toHaveBeenLastCalledWith(false);
});

it('录音上传失败后提供原文件另存，重试成功才释放临时地址和离开保护', async () => {
  vi.mocked(api.uploadAudio).mockRejectedValueOnce(new Error('网络中断'));
  const { onBusyChange, onSegmentsAdded, onMeetingUpdated } = await ready();
  await recordClip();
  const file = vi.mocked(api.uploadAudio).mock.calls[0][1];
  const link = screen.getByRole('link', { name: '另存录音' });
  expect(link.getAttribute('download')).toBe(file.name);
  expect(link.getAttribute('href')).toBe('blob:recording');
  expect(URL.createObjectURL).toHaveBeenCalledWith(file);
  expect(onBusyChange).toHaveBeenLastCalledWith(true);
  expect(onSegmentsAdded).not.toHaveBeenCalled();
  expect(onMeetingUpdated).not.toHaveBeenCalled();
  click('重试上传');
  await screen.findByText(saved.message);
  expect(vi.mocked(api.uploadAudio).mock.calls[1][1]).toBe(file);
  expect(screen.queryByText('另存录音')).toBeNull();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording');
  expect(onBusyChange).toHaveBeenLastCalledWith(false);
});

it('录制意外中断时保留末尾数据，不自动上传，确认丢弃后才释放', async () => {
  const { onBusyChange } = await ready();
  await startRecording();
  await act(async () => {
    recorder.onerror?.();
    recorder.finish();
  });
  expect(api.uploadAudio).not.toHaveBeenCalled();
  expect(track.stop).toHaveBeenCalledTimes(1);
  expect(screen.getByText('另存录音')).toBeTruthy();
  click('丢弃');
  click('取消');
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  expect(onBusyChange).toHaveBeenLastCalledWith(true);
  click('丢弃');
  click('丢弃录音');
  await waitFor(() => expect(screen.queryByText('另存录音')).toBeNull());
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording');
  expect(onBusyChange).toHaveBeenLastCalledWith(false);
});

it('取消替换后本次录音仍可重试，确认时提交原音频路径和覆盖选项', async () => {
  vi.mocked(api.uploadAudio).mockResolvedValueOnce({ ...saved, replaced_existing: true });
  const { onSegmentsAdded } = await ready('old.wav');
  click('覆盖旧转写');
  await recordClip();
  expect(screen.getByText(/识别成功后还会覆盖原文字稿/)).toBeTruthy();
  click('保留原录音');
  await screen.findByText('另存录音');
  expect(api.uploadAudio).not.toHaveBeenCalled();
  expect(onSegmentsAdded).not.toHaveBeenCalled();
  click('重试上传');
  click('确认替换录音');
  await screen.findByText(saved.message);
  expect(api.uploadAudio).toHaveBeenCalledTimes(1);
  expect(api.uploadAudio).toHaveBeenCalledWith(7, expect.any(File), {
    language: 'zh', replace_existing: true, expected_audio: 'old.wav', expected_asr_target: 'local',
  });
  expect(onSegmentsAdded).toHaveBeenCalledWith([segment], true);
});

it('默认未勾选时重新识别已有稿件也须确认，取消不识别，确认后只替换一次', async () => {
  vi.mocked(api.retranscribeAudio).mockResolvedValueOnce({ ...saved, replaced_existing: true });
  const { onSegmentsAdded } = await ready('old.wav');
  click('重新识别当前录音');
  expect(await screen.findByText(/包括人工校对内容/)).toBeTruthy();
  click('取消');
  await screen.findByText('选择文件');
  expect(api.retranscribeAudio).not.toHaveBeenCalled();
  expect(onSegmentsAdded).not.toHaveBeenCalled();
  click('重新识别当前录音');
  fireEvent.click(await screen.findByText('识别并替换'));
  await screen.findByText(saved.message);
  expect(api.retranscribeAudio).toHaveBeenCalledTimes(1);
  expect(api.retranscribeAudio).toHaveBeenCalledWith(7, true, 'old.wav', 'local', withTranscript.updated_at);
  expect(onSegmentsAdded).toHaveBeenCalledWith([segment], true);
});

it('当前没有文字稿时可直接重试，提交时不授权替换之后出现的新稿', async () => {
  vi.mocked(api.getMeeting).mockResolvedValueOnce({ ...withTranscript, transcript_count: 0 });
  const { onSegmentsAdded } = await ready('old.wav');
  click('重新识别当前录音');
  await screen.findByText(saved.message);
  expect(screen.queryByText('识别并替换')).toBeNull();
  expect(api.retranscribeAudio).toHaveBeenCalledWith(7, false, 'old.wav', 'local', withTranscript.updated_at);
  expect(onSegmentsAdded).toHaveBeenCalledWith([segment], false);
});

it('重新识别前若服务器录音已经变更，不发送识别请求', async () => {
  vi.mocked(api.getMeeting).mockResolvedValueOnce({ ...withTranscript, audio_file_path: 'different.wav' });
  const { onSegmentsAdded } = await ready('old.wav');
  click('重新识别当前录音');
  await screen.findByText(/当前录音已变更/);
  expect(api.retranscribeAudio).not.toHaveBeenCalled();
  expect(onSegmentsAdded).not.toHaveBeenCalled();
});

it('勾选覆盖并确认后未识别到发言也不覆盖旧稿', async () => {
  vi.mocked(api.retranscribeAudio).mockResolvedValueOnce({
    ...saved, status: 'no_speech', message: '未识别到发言', segments: [], energy_segment_count: 0,
  });
  const { onSegmentsAdded } = await ready('old.wav');
  click('覆盖旧转写');
  click('重新识别当前录音');
  fireEvent.click(await screen.findByText('识别并替换'));
  await screen.findByText(/原文字稿未改动/);
  expect(api.retranscribeAudio).toHaveBeenCalledWith(7, true, 'old.wav', 'local', withTranscript.updated_at);
  expect(onSegmentsAdded).not.toHaveBeenCalled();
});

it('语音设置加载中或失败时禁止录音、拖放和重识别，重试显示云端目标后恢复操作', async () => {
  const loading = deferred<SystemSettings>();
  vi.mocked(api.getSettings).mockReturnValueOnce(loading.promise).mockResolvedValueOnce({
    ...settings, asr_mode: 'openai_whisper', asr_base_url: 'https://voice.example.test',
  });
  renderUploader('old.wav');
  const file = new File(['audio'], 'new.wav', { type: 'audio/wav' });
  const checkBlocked = () => {
    expect(screen.getByRole('button', { name: /本地录音/ }).hasAttribute('disabled')).toBe(true);
    expect(screen.getByRole('button', { name: /重新识别当前录音/ }).hasAttribute('disabled')).toBe(true);
    drop(file);
    expect(screen.queryByText('确认替换录音')).toBeNull();
    expect(api.uploadAudio).not.toHaveBeenCalled();
  };
  checkBlocked();
  await act(async () => loading.reject(new Error('设置不可用')));
  checkBlocked();
  click('重新加载语音设置');
  await screen.findByText(/云端识别.*voice\.example\.test/);
  drop(file);
  click('确认替换录音');
  await screen.findByText(saved.message);
  expect(api.uploadAudio).toHaveBeenCalledWith(7, file, expect.objectContaining({
    expected_audio: 'old.wav', replace_existing: false,
  }));
});

it('实时输入发送失败保留原文，重试时防止重复提交，并保留等待期间写下的新发言', async () => {
  const pending = deferred<TranscriptSegment[]>();
  const push = vi.mocked(api.pushRealtimeTranscript)
    .mockRejectedValueOnce(new Error('请求失败')).mockReturnValueOnce(pending.promise);
  const { onSegmentsAdded } = await ready();
  const input = screen.getByPlaceholderText(/输入实时发言/) as HTMLInputElement;
  fireEvent.change(input, { target: { value: segment.text } });
  fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
  expect(push).not.toHaveBeenCalled();
  click('保存发言');
  await screen.findByText(/发送失败/);
  expect(input.value).toBe(segment.text);
  expect(onSegmentsAdded).not.toHaveBeenCalled();
  fireEvent.keyDown(input, { key: 'Enter' });
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(push).toHaveBeenCalledTimes(2);
  expect(push).toHaveBeenLastCalledWith(7, expect.objectContaining({ text: segment.text, speaker_name: '小林' }));
  fireEvent.change(input, { target: { value: '请准备资料' } });
  await act(async () => pending.resolve([segment]));
  expect(onSegmentsAdded).toHaveBeenCalledWith([segment], false);
  expect(input.value).toBe('请准备资料');
});

it('听写临时结果只预览，最终结果只追加一次并保留手输文字', async () => {
  const result = (transcript: string, isFinal: boolean) => ({ 0: { transcript }, isFinal });
  const speech = {
    start: vi.fn(), stop: vi.fn(),
    onresult: null as ((event: { results: ReturnType<typeof result>[] }) => void) | null,
  };
  vi.stubGlobal('SpeechRecognition', vi.fn(() => speech));
  await ready();
  const input = screen.getByPlaceholderText(/输入实时发言/) as HTMLInputElement;
  click('听写');
  act(() => speech.onresult?.({ results: [result('明天', false)] }));
  expect(screen.getByText(/听写预览.*明天/)).toBeTruthy();
  expect(input.value).toBe('');
  fireEvent.change(input, { target: { value: '提醒大家' } });
  const final = result('明天开会', true);
  act(() => speech.onresult?.({ results: [final] }));
  expect(screen.queryByText(/听写预览/)).toBeNull();
  act(() => speech.onresult?.({ results: [final, result('记得', false)] }));
  expect(input.value).toBe('提醒大家 明天开会');
});

it('WebSocket 只接收当前会议的发言，卸载后忽略旧连接的消息', async () => {
  const { onSegmentsAdded, unmount } = await ready();
  const send = (row: TranscriptSegment) => socket.onmessage?.({
    data: JSON.stringify({ type: 'segment', segment: row, replace_existing: true }),
  });
  send({ ...segment, meeting_id: 8 });
  expect(onSegmentsAdded).not.toHaveBeenCalled();
  send(segment);
  expect(onSegmentsAdded).toHaveBeenCalledWith([segment], true);
  unmount();
  send(segment);
  expect(onSegmentsAdded).toHaveBeenCalledTimes(1);
});
