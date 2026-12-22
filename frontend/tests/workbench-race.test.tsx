// @vitest-environment jsdom
import React from 'react';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const capture = vi.hoisted(() => ({
  onSegmentsAdded: undefined as
    | ((added?: Array<{ id: number; meeting_id: number; seq_no: number; speaker_name: string; start_time: number; end_time: number; text: string }>, replace?: boolean) => void)
    | undefined,
}));

vi.mock('../src/components/AudioRecorderUploader', () => ({
  AudioRecorderUploader: (props: { onSegmentsAdded?: typeof capture.onSegmentsAdded }) => {
    capture.onSegmentsAdded = props.onSegmentsAdded;
    return null;
  },
}));

import { api } from '../src/api/client';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { ToastProvider } from '../src/components/Toast';
import { WorkbenchPage } from '../src/pages/WorkbenchPage';
import type { Meeting, MinutesDocument, TranscriptSegment } from '../src/types';

const meeting: Meeting = {
  id: 7,
  title: '实时会议',
  scene_type: 'meeting',
  status: 'in_progress',
  language: 'zh',
  target_language: 'en',
};
const minutes: MinutesDocument = {
  id: 1,
  meeting_id: 7,
  title: '纪要',
  summary: '摘要',
  sections_json: '[]',
  decisions_json: '[]',
  risks_json: '[]',
  markdown_content: '# 纪要',
  status: 'draft',
  current_version: 1,
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

beforeEach(() => {
  capture.onSegmentsAdded = undefined;
  vi.spyOn(api, 'getMeeting').mockResolvedValue(meeting);
  vi.spyOn(api, 'getMeetingMinutes').mockResolvedValue(minutes);
  vi.spyOn(api, 'listMinutesVersions').mockResolvedValue([]);
  vi.spyOn(api, 'listActionItems').mockResolvedValue([]);
  vi.spyOn(api, 'listAgentRuns').mockResolvedValue([]);
  vi.spyOn(api, 'listTemplates').mockResolvedValue([]);
  vi.spyOn(api, 'listParticipants').mockResolvedValue([]);
  vi.spyOn(api, 'listOrganizations').mockResolvedValue([]);
  vi.spyOn(api, 'listRooms').mockResolvedValue([]);
  vi.spyOn(api, 'getTranscriptStats').mockRejectedValue(new Error('无统计'));
  vi.spyOn(api, 'getSettings').mockRejectedValue(new Error('未模拟'));
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it('实时片段先到、较早的列表刷新响应后到时不会抹掉新片段', async () => {
  const staleRefresh = deferred<TranscriptSegment[]>();
  const listSpy = vi
    .spyOn(api, 'listTranscripts')
    .mockResolvedValueOnce([])
    .mockReturnValueOnce(staleRefresh.promise);
  render(
    <ToastProvider>
      <ConfirmProvider>
        <WorkbenchPage meetingId={7} onBack={vi.fn()} />
      </ConfirmProvider>
    </ToastProvider>
  );
  await waitFor(() => expect(capture.onSegmentsAdded).toBeTypeOf('function'));
  expect(listSpy).toHaveBeenCalledTimes(1);

  const liveSegment: TranscriptSegment = {
    id: 99,
    meeting_id: 7,
    seq_no: 5,
    speaker_name: '小林',
    start_time: 12,
    end_time: 15,
    text: 'WS实时到达的新片段',
  };

  // A no-argument refresh starts a GET; the newer push arrives before it returns.
  await act(async () => {
    capture.onSegmentsAdded?.();
  });
  await waitFor(() => expect(listSpy).toHaveBeenCalledTimes(2));
  await act(async () => {
    capture.onSegmentsAdded?.([liveSegment], false);
  });
  expect(await screen.findByText('WS实时到达的新片段')).toBeTruthy();

  await act(async () => {
    staleRefresh.resolve([]);
    await staleRefresh.promise;
  });
  expect(screen.getByText('WS实时到达的新片段')).toBeTruthy();
});
