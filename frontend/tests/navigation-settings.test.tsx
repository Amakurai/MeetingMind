// @vitest-environment jsdom
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../src/App';
import { api } from '../src/api/client';

beforeEach(() => {
  vi.spyOn(api, 'health').mockResolvedValue({
    status: 'ok',
    llm_mode: 'configured',
    llm_model: 'deepseek-flash',
    db_dialect: 'sqlite',
    db_size_bytes: 20480,
    app_version: '2.4.2',
  });
  vi.spyOn(api, 'getDashboard').mockResolvedValue({
    organizations: 2,
    rooms: 2,
    participants: 4,
    meetings: 1,
    minutes: 1,
    action_items: 2,
    pending_action_items: 1,
    knowledge_documents: 3,
    glossary_terms: 5,
    templates: 2,
  });
  vi.spyOn(api, 'getAdminAnalytics').mockResolvedValue({
    meetings_by_scene: [{ scene_type: 'meeting', label: '项目会议', count: 1 }],
    meetings_by_status: [],
    action_items_by_status: [],
    action_items_by_priority: [],
    room_utilization: [],
    org_activity: [],
    agent_runs_by_type: [],
    total_transcript_segments: 5,
    total_audio_duration_sec: 30,
    knowledge_doc_count: 3,
    glossary_count: 5,
  });
  vi.spyOn(api, 'listMeetings').mockResolvedValue([
    {
      id: 1,
      title: '仓储系统迭代周会',
      scene_type: 'meeting',
      status: 'completed',
      language: 'zh',
      target_language: 'en',
    },
  ]);
  vi.spyOn(api, 'listOrganizations').mockResolvedValue([]);
  vi.spyOn(api, 'listRooms').mockResolvedValue([]);
  vi.spyOn(api, 'listParticipants').mockResolvedValue([]);
  vi.spyOn(api, 'listTemplates').mockResolvedValue([]);
  vi.spyOn(api, 'listAdminMinutes').mockResolvedValue([]);
  vi.spyOn(api, 'listActionItems').mockResolvedValue([]);
  vi.spyOn(api, 'listAdminAgentRuns').mockResolvedValue([]);
  vi.spyOn(api, 'chatWithAgent').mockResolvedValue({
    meeting_id: null,
    resolved_meeting_id: 1,
    resolved_meeting_title: '仓储系统迭代周会',
    message: '列出最近的会议清单',
    mode: 'llm_function_calling',
    executed_tools: ['list_workspace_meetings'],
    answer: '已为你找到 1 场会议：《仓储系统迭代周会》。',
    artifacts: {},
    tool_traces: [
      {
        step: 1,
        tool: 'list_workspace_meetings',
        label: '会议列表检索',
        status: 'completed',
        duration_ms: 18,
        summary: '共检索到 1 场会议',
      },
    ],
    mutated: false,
  });
  vi.spyOn(api, 'getSettings').mockResolvedValue({
    llm_base_url: 'https://api.deepseek.com/v1',
    llm_model: 'deepseek-flash',
    has_llm_api_key: true,
    asr_mode: 'doubao_asr',
    asr_model: 'volc.seedasr.auc',
    has_asr_api_key: true,
    embedding_provider: 'gemini',
    embedding_model: 'gemini-embedding-001',
    has_embedding_api_key: true,
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it('顶部与侧边栏暴露独立的「AI Agent」「模型与设置」「数据洞察」「组织与台账」页面，并支持多轮对话执行', async () => {
  render(<App />);

  // Meetings Center renders cleanly without bulky guide banner
  expect(await screen.findByRole('heading', { name: /会议中心/ })).toBeTruthy();
  expect(screen.queryByText(/如何跑完全流程/)).toBeNull();

  // Direct top-level navigation to standalone AI Agent Hub
  fireEvent.click(screen.getByTitle(/AI Agent \(Ctrl\+3\)/));
  expect(await screen.findByRole('heading', { name: 'AI Agent 助手' })).toBeTruthy();
  const textarea = screen.getByPlaceholderText(/输入你想交流的问题或需要执行的任务/);
  fireEvent.change(textarea, { target: { value: '列出最近的会议清单' } });
  fireEvent.click(screen.getByRole('button', { name: /发送/ }));
  expect(await screen.findByText(/已为你找到 1 场会议：《仓储系统迭代周会》/)).toBeTruthy();
  expect(await screen.findByText('共检索到 1 场会议')).toBeTruthy();
  expect((await screen.findAllByText('会议列表检索')).length).toBeGreaterThanOrEqual(2);

  // Direct top-level navigation to dedicated Model & System Settings page
  fireEvent.click(screen.getByTitle(/模型与设置 \(Ctrl\+7\)/));
  expect(await screen.findByRole('heading', { name: '模型与系统设置' })).toBeTruthy();
  expect(await screen.findByText('对话与纪要模型 (LLM)')).toBeTruthy();
  expect(screen.getByText('语音识别引擎 (ASR)')).toBeTruthy();
  expect(screen.getByText('RAG 向量检索')).toBeTruthy();

  // Direct top-level navigation to Data Insights & Agent Audit page
  fireEvent.click(screen.getByTitle(/数据洞察 \(Ctrl\+5\)/));
  expect(await screen.findByRole('heading', { name: '数据洞察与审计' })).toBeTruthy();
  expect(await screen.findByText('Agent 运行审计记录')).toBeTruthy();

  // Direct top-level navigation to standalone Admin Management page (Task 5: 6 business objects)
  fireEvent.click(screen.getByTitle(/后台管理 \(Ctrl\+6\)/));
  expect(await screen.findByRole('heading', { name: '后台管理' })).toBeTruthy();
  expect(screen.getByRole('button', { name: /组织管理/ })).toBeTruthy();
  expect(screen.getByRole('button', { name: /会议室管理/ })).toBeTruthy();
  expect(screen.getByRole('button', { name: /参会人管理/ })).toBeTruthy();
  expect(screen.getByRole('button', { name: /会议管理/ })).toBeTruthy();
  expect(screen.getByRole('button', { name: /纪要管理/ })).toBeTruthy();
  expect(screen.getByRole('button', { name: /待办事项管理/ })).toBeTruthy();
  expect(screen.queryByText('系统设置')).toBeNull();

  // Opening Workbench without an active meeting shows the helpful 5-step empty-state guide
  fireEvent.click(screen.getByTitle(/会议工作台 \(Ctrl\+2\)/));
  await waitFor(() => {
    expect(screen.getByText('选择或新建一场会议开始全流程')).toBeTruthy();
  });
});
