import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { formatDate, formatDateTime, formatLocalDateTimeInput } from '../src/utils/format';

afterEach(() => vi.unstubAllGlobals());

it('SQLite 的 UTC 时间和显式时区都还原为本机时间，纯日期不偏移', () => {
  const expected = formatLocalDateTimeInput(new Date('2026-12-21T02:03:00Z')).replace('T', ' ');
  expect(formatDateTime('2026-12-21T02:03:00.000000')).toBe(expected);
  expect(formatDateTime('2026-12-21 02:03:00')).toBe(expected);
  expect(formatDateTime('2026-12-21T10:03:00+08:00')).toBe(expected);
  expect(formatDate('2026-12-21')).toBe('2026-12-21');
  expect(formatDateTime('invalid')).toBe('invalid');
});

it('识别旧版语音配置，并且不会把已保存的密钥或状态标记回传', async () => {
  const request = vi.fn(async (_url: string, _init: RequestInit) => Response.json({
    asr_mode: 'whisper_api', asr_base_url: 'https://voice.example/v1', has_asr_api_key: true,
    has_llm_api_key: true, llm_api_key: '', asr_api_key: '', llm_model: 'old', llm_base_url: '',
  }));
  vi.stubGlobal('fetch', request);
  const settings = await api.getSettings();
  expect(settings.asr_mode).toBe('openai_whisper');
  expect(settings).not.toHaveProperty('asr_api_key');
  expect(settings).not.toHaveProperty('llm_api_key');
  await api.updateSettings({ llm_model: 'new', has_asr_api_key: true });
  expect(JSON.parse(String(request.mock.calls[1][1].body))).toEqual({ llm_model: 'new' });
  await api.updateSettings({ asr_api_key: '' });
  expect(JSON.parse(String(request.mock.calls[2][1].body))).toEqual({ asr_api_key: '' });
});

it('上传与重新识别都带上用户确认的附件与识别目标', async () => {
  const request = vi.fn(async (_url: string, _init: RequestInit) => Response.json({}));
  vi.stubGlobal('fetch', request);
  const target = 'openai_whisper|https://voice.example/v1';
  await api.uploadAudio(4, new File(['a'], 'a.wav'), {
    expected_audio: 'existing.wav', expected_asr_target: target, replace_existing: true,
  });
  const confirmedAt = '2026-12-21T00:00:01.123456';
  await api.retranscribeAudio(4, true, 'existing.wav', target, confirmedAt);
  expect((request.mock.calls[1][1].body as FormData).get('expected_updated_at')).toBe(confirmedAt);
  for (const [, init] of request.mock.calls) {
    const data = init.body as FormData;
    expect(data.get('expected_audio')).toBe('existing.wav');
    expect(data.get('expected_asr_target')).toBe(target);
  }
  expect((request.mock.calls[0][1].body as FormData).get('replace_audio')).toBe('true');
});
