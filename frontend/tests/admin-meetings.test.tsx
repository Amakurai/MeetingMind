// @vitest-environment jsdom
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../src/api/client';
import { ConfirmProvider } from '../src/components/ConfirmDialog';
import { ToastProvider } from '../src/components/Toast';
import { AdminPage } from '../src/pages/AdminPage';
import type { Meeting, MeetingRoom, MeetingTemplate, Organization, Participant } from '../src/types';
import { formatApiDateTimeInput, formatLocalDateTimeInput } from '../src/utils/format';

const orgs: Organization[] = [
  { id: 1, name: '研发中心', code: 'RD', description: '核心研发' },
  { id: 2, name: '产品中心', code: 'PM', description: '产品规划' },
];

const rooms: MeetingRoom[] = [
  { id: 10, name: '大会议室 A', location: '3F', capacity: 20, status: 'available', organization_id: 1 },
  { id: 11, name: '研讨室 B', location: '4F', capacity: 8, status: 'available', organization_id: 2 },
];

const participants: Participant[] = [
  { id: 101, name: '林致远', role_title: '产品总监', department: '产品部', organization_id: 2 },
  { id: 102, name: '陈思琪', role_title: '算法架构师', department: '算法部', organization_id: 1 },
  { id: 103, name: '王昊然', role_title: '前端负责人', department: '研发部', organization_id: 1 },
];

const templates: MeetingTemplate[] = [
  { id: 201, name: '研发周会模板', scene_type: 'meeting', is_default: true },
  { id: 202, name: '客户访谈模板', scene_type: 'interview', is_default: false },
];

const initialMeeting: Meeting = {
  id: 301,
  title: '架构评审初版',
  scene_type: 'meeting',
  status: 'scheduled',
  language: 'zh',
  target_language: 'en',
  organization_id: 1,
  organization_name: '研发中心',
  room_id: 10,
  room_name: '大会议室 A',
  template_id: 201,
  template_name: '研发周会模板',
  host_id: 101,
  host_name: '林致远',
  scheduled_start: '2026-12-21T02:03:00.000000',
  participants: [
    { id: 1, participant_id: 101, participant: participants[0] },
    { id: 2, participant_id: 102, participant: participants[1] },
  ],
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function setupAdmin(initialMeetings: Meeting[] = [initialMeeting]) {
  let currentMeetings = [...initialMeetings];
  vi.spyOn(api, 'getDashboard').mockResolvedValue({
    organizations: orgs.length,
    rooms: rooms.length,
    participants: participants.length,
    meetings: currentMeetings.length,
    minutes: 0,
    action_items: 0,
    pending_action_items: 0,
    knowledge_documents: 0,
    glossary_terms: 0,
    templates: templates.length,
  });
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
  vi.spyOn(api, 'listOrganizations').mockResolvedValue(orgs);
  vi.spyOn(api, 'listRooms').mockResolvedValue(rooms);
  vi.spyOn(api, 'listParticipants').mockResolvedValue(participants);
  vi.spyOn(api, 'listTemplates').mockResolvedValue(templates);
  vi.spyOn(api, 'listMeetings').mockImplementation(async () => currentMeetings);
  vi.spyOn(api, 'listAdminMinutes').mockResolvedValue([]);
  vi.spyOn(api, 'listActionItems').mockResolvedValue([]);
  vi.spyOn(api, 'getSettings').mockResolvedValue({
    llm_base_url: 'https://api.openai.com/v1',
    llm_model: 'gpt-4o-mini',
    asr_mode: 'local',
  });

  const createMeeting = vi.spyOn(api, 'createMeeting').mockImplementation(async (payload) => {
    const created: Meeting = {
      id: 302,
      title: payload.title || '',
      scene_type: payload.scene_type || 'meeting',
      status: payload.status || 'scheduled',
      language: payload.language || 'zh',
      target_language: payload.target_language || 'en',
      organization_id: payload.organization_id ?? null,
      room_id: payload.room_id ?? null,
      template_id: payload.template_id ?? null,
      host_id: payload.host_id ?? null,
      scheduled_start: payload.scheduled_start ?? null,
      participants: (payload.participant_ids || []).map((pid, idx) => ({
        id: idx + 10,
        participant_id: pid,
        participant: participants.find((p) => p.id === pid),
      })),
    };
    currentMeetings = [created, ...currentMeetings];
    return created;
  });

  const updateMeeting = vi.spyOn(api, 'updateMeeting').mockImplementation(async (id, payload) => {
    const existing = currentMeetings.find((m) => m.id === id) || initialMeeting;
    const updated: Meeting = {
      ...existing,
      ...payload,
      participants:
        payload.participant_ids !== undefined
          ? payload.participant_ids.map((pid, idx) => ({
              id: idx + 20,
              participant_id: pid,
              participant: participants.find((p) => p.id === pid),
            }))
          : existing.participants,
    };
    currentMeetings = currentMeetings.map((m) => (m.id === id ? updated : m));
    return updated;
  });

  const onMeetingUpdated = vi.fn();
  render(
    <ToastProvider>
      <ConfirmProvider>
        <AdminPage
          initialModule="meetings"
          onOpenMeeting={vi.fn()}
          onMeetingUpdated={onMeetingUpdated}
        />
      </ConfirmProvider>
    </ToastProvider>
  );

  return { createMeeting, updateMeeting, onMeetingUpdated };
}

it('formatApiDateTimeInput 将 SQLite UTC 时间准确转换为本地 datetime-local 字符串', () => {
  const expected = formatLocalDateTimeInput(new Date('2026-12-21T02:03:00Z'));
  expect(formatApiDateTimeInput('2026-12-21T02:03:00.000000')).toBe(expected);
  expect(formatApiDateTimeInput('2026-12-21T10:03:00+08:00')).toBe(expected);
  expect(formatApiDateTimeInput(null)).toBe('');
  expect(formatApiDateTimeInput('not-a-date')).toBe('');
});

it('后台会议管理支持新建会议并提交完整字段与参会人', async () => {
  const { createMeeting } = setupAdmin();
  await screen.findByText('架构评审初版');

  fireEvent.click(screen.getByRole('button', { name: /新增会议/ }));
  const titleInput = screen.getByLabelText('会议标题 *');

  fireEvent.click(screen.getByRole('button', { name: '保存会议' }));
  await screen.findByText('请填写会议标题');
  expect(createMeeting).not.toHaveBeenCalled();

  fireEvent.change(titleInput, { target: { value: '客户需求深度访谈' } });
  fireEvent.change(screen.getByLabelText('适用场景'), { target: { value: 'interview' } });
  fireEvent.change(screen.getByLabelText('会议状态'), { target: { value: 'in_progress' } });
  fireEvent.change(screen.getByLabelText('源语言'), { target: { value: 'en' } });
  fireEvent.change(screen.getByLabelText('目标翻译语言'), { target: { value: 'zh' } });
  fireEvent.change(screen.getByLabelText('所属组织'), { target: { value: '2' } });
  fireEvent.change(screen.getByLabelText('会议室'), { target: { value: '11' } });
  fireEvent.change(screen.getByLabelText('会议纪要模板'), { target: { value: '202' } });
  fireEvent.change(screen.getByLabelText('主持人'), { target: { value: '102' } });
  fireEvent.change(screen.getByLabelText('会议开始时间'), { target: { value: '2026-12-22T14:30' } });

  // Uncheck the third default-selected participant (王昊然)
  const wangCheckbox = screen.getByRole('checkbox', { name: /王昊然/ });
  expect((wangCheckbox as HTMLInputElement).checked).toBe(true);
  fireEvent.click(wangCheckbox);

  fireEvent.click(screen.getByRole('button', { name: '保存会议' }));

  await screen.findByText('会议创建成功');
  expect(createMeeting).toHaveBeenCalledWith({
    title: '客户需求深度访谈',
    scene_type: 'interview',
    status: 'in_progress',
    language: 'en',
    target_language: 'zh',
    organization_id: 2,
    room_id: 11,
    template_id: 202,
    host_id: 102,
    scheduled_start: new Date('2026-12-22T14:30').toISOString(),
    participant_ids: [101, 102],
  });
  await screen.findByText('客户需求深度访谈');
});

it('后台会议管理支持编辑已有会议，正确回填本地时间与参会人并同步更新', async () => {
  const { updateMeeting, onMeetingUpdated } = setupAdmin();
  await screen.findByText('架构评审初版');

  fireEvent.click(screen.getByRole('button', { name: '编辑会议 架构评审初版' }));

  const dialog = screen.getByRole('dialog');
  expect((within(dialog).getByLabelText('会议标题 *') as HTMLInputElement).value).toBe('架构评审初版');
  expect((within(dialog).getByLabelText('所属组织') as HTMLSelectElement).value).toBe('1');
  expect((within(dialog).getByLabelText('会议室') as HTMLSelectElement).value).toBe('10');
  expect((within(dialog).getByLabelText('会议纪要模板') as HTMLSelectElement).value).toBe('201');
  expect((within(dialog).getByLabelText('主持人') as HTMLSelectElement).value).toBe('101');
  expect((within(dialog).getByLabelText('会议开始时间') as HTMLInputElement).value).toBe(
    formatLocalDateTimeInput(new Date('2026-12-21T02:03:00Z'))
  );

  const linBox = within(dialog).getByRole('checkbox', { name: /林致远/ }) as HTMLInputElement;
  const chenBox = within(dialog).getByRole('checkbox', { name: /陈思琪/ }) as HTMLInputElement;
  const wangBox = within(dialog).getByRole('checkbox', { name: /王昊然/ }) as HTMLInputElement;
  expect(linBox.checked).toBe(true);
  expect(chenBox.checked).toBe(true);
  expect(wangBox.checked).toBe(false);

  fireEvent.change(within(dialog).getByLabelText('会议标题 *'), { target: { value: '架构评审终稿' } });
  fireEvent.change(within(dialog).getByLabelText('会议室'), { target: { value: '11' } });
  fireEvent.change(within(dialog).getByLabelText('会议状态'), { target: { value: 'completed' } });
  fireEvent.click(chenBox); // remove 102
  fireEvent.click(wangBox); // add 103

  fireEvent.click(within(dialog).getByRole('button', { name: '保存会议' }));

  await screen.findByText('会议信息已更新');
  expect(updateMeeting).toHaveBeenCalledWith(301, {
    title: '架构评审终稿',
    scene_type: 'meeting',
    status: 'completed',
    language: 'zh',
    target_language: 'en',
    organization_id: 1,
    room_id: 11,
    template_id: 201,
    host_id: 101,
    scheduled_start: new Date(formatLocalDateTimeInput(new Date('2026-12-21T02:03:00Z'))).toISOString(),
    participant_ids: [101, 103],
  });
  await waitFor(() => expect(onMeetingUpdated).toHaveBeenCalledWith(expect.objectContaining({ id: 301, title: '架构评审终稿' })));
  await screen.findByText('架构评审终稿');
});
