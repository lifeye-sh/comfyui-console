import { getAccessToken, http } from './client'

export const authApi = {
  login: (username: string, password: string) =>
    http.post('/auth/login', { username, password }).then((r) => r.data),
  me: () => http.get('/auth/me').then((r) => r.data),
}

export const dashboardApi = {
  summary: () => http.get('/dashboard/summary').then((r) => r.data),
}

/**
 * V4.1 AI 助手（Iris）。A 期骨架：meta 探测 + 会话列表；B 期接入消息与 SSE。
 */
export type AssistantMeta = {
  enabled: boolean
  tools_level: string
  plan_max_steps: number
  plan_wait_timeout_min: number
  rate_limit_per_hour?: number
}
export type AssistantUsage = {
  turns_used: number
  limit_per_hour: number
  window?: string
}
export type AssistantConversation = {
  id: number
  title: string
  status: string
  last_message_at: string | null
  created_at: string
  updated_at: string
}
export type AssistantMessage = {
  id: number
  role: 'user' | 'assistant' | 'system'
  content: string
  meta: Record<string, unknown>
  created_at: string | null
}
export type AssistantToolTrace = {
  name: string
  status: 'ok' | 'error'
  summary?: string
  elapsed_ms?: number
}
/** 消息附带媒体（meta.attachments，用户从素材库选择或助手工具产出）。 */
export type AssistantMessageAttachment = {
  resource_id: number
  filename?: string
  media_type: 'image' | 'video' | 'audio'
  mime?: string
  width?: number | null
  height?: number | null
  duration?: number | null
  note?: string
}

/** SSE 事件（POST /conversations/{id}/messages，docs/v4 §5.4）。 */
export type AssistantActionPayload = {
  action_id: number
  type: string
  payload: { draft?: Record<string, unknown>; result?: Record<string, unknown>; [key: string]: unknown }
  status: string
  expires_at: string | null
}
export type AssistantActionConfirmResult = {
  batch_id: number
  task_ids: number[]
  enqueued?: number
  board_id?: number
  timeline_id?: number
  render_id?: number
  scope?: string
  status?: string
}
/** D 期计划单（docs/v4 §3.5 计划卡）。 */
export type AssistantPlanStep = {
  step_no: number
  step_type: string
  tool?: string | null
  title: string
  status: string
  result?: { error?: string; action_id?: number; awaiting_confirmation?: boolean; [key: string]: unknown } | null
}
export type AssistantPlanPayload = {
  plan_id: number
  goal: string
  status: string
  failure_policy: string
  steps: AssistantPlanStep[]
}
export type AssistantSseHandler = {
  onMeta?: (data: { conversation_id: number; model: string; turns_used?: number }) => void
  onTool?: (data: AssistantToolTrace) => void
  onAction?: (data: AssistantActionPayload) => void
  onPlan?: (data: AssistantPlanPayload) => void
  onCanvasOp?: (data: Record<string, unknown>) => void
  onTimelineOp?: (data: Record<string, unknown>) => void
  onToken?: (data: { delta: string }) => void
  onDone?: (data: { finish_reason: string; payload: { message: AssistantMessage; trace: AssistantToolTrace[] } }) => void
  onError?: (data: { code: string; message: string }) => void
}

/**
 * 发送一条用户消息并按 SSE 解析（fetch + ReadableStream，docs/v4 §4/§5.4；
 * 断线或异常时抛错由调用方展示）。
 */
export async function streamAssistantMessage(
  conversationId: number,
  body: {
    content: string
    context_page?: string
    workspace_context?: Record<string, unknown>
    attachments?: Array<AssistantMessageAttachment | number>
  },
  handler: AssistantSseHandler,
  signal?: AbortSignal,
): Promise<void> {
  const token = getAccessToken()
  const resp = await fetch(`/api/v2/assistant/conversations/${conversationId}/messages`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  })
  if (!resp.ok || !resp.body) {
    let message = `HTTP ${resp.status}`
    try {
      const detail = await resp.json()
      message = detail?.detail ?? message
    } catch {
      /* keep status text */
    }
    throw new Error(message)
  }
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let sep: number
    while ((sep = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, sep)
      buffer = buffer.slice(sep + 2)
      const lines = block.split('\n')
      const event = (lines.find((l) => l.startsWith('event: ')) ?? '').slice(7)
      const dataLine = lines.find((l) => l.startsWith('data: ')) ?? ''
      if (!event || !dataLine) continue
      try {
        const data = JSON.parse(dataLine.slice(6))
        if (event === 'meta') handler.onMeta?.(data)
        else if (event === 'tool') handler.onTool?.(data)
        else if (event === 'action') handler.onAction?.(data)
        else if (event === 'plan') handler.onPlan?.(data)
        else if (event === 'canvas_op') handler.onCanvasOp?.(data)
        else if (event === 'timeline_op') handler.onTimelineOp?.(data)
        else if (event === 'token') handler.onToken?.(data)
        else if (event === 'done') handler.onDone?.(data)
        else if (event === 'error') handler.onError?.(data)
      } catch {
        /* 忽略不完整 JSON 块 */
      }
    }
  }
}

export const assistantApi = {
  meta: () => http.get('/assistant/meta', { baseURL: '/api/v2' }).then((r) => r.data as AssistantMeta),
  conversations: (params?: Record<string, unknown>) =>
    http.get('/assistant/conversations', { baseURL: '/api/v2', params }).then((r) => r.data as AssistantConversation[]),
  createConversation: (title: string) =>
    http.post('/assistant/conversations', { title }, { baseURL: '/api/v2' }).then((r) => r.data as AssistantConversation),
  messages: (conversationId: number, params?: Record<string, unknown>) =>
    http
      .get(`/assistant/conversations/${conversationId}/messages`, { baseURL: '/api/v2', params })
      .then((r) => r.data as AssistantMessage[]),
  getAction: (actionId: number) =>
    http.get(`/assistant/actions/${actionId}`, { baseURL: '/api/v2' }).then((r) => r.data as AssistantActionPayload & { id: number }),
  confirmAction: (actionId: number) =>
    http
      .post(`/assistant/actions/${actionId}/confirm`, {}, { baseURL: '/api/v2' })
      .then((r) => r.data as AssistantActionConfirmResult),
  cancelAction: (actionId: number) =>
    http
      .post(`/assistant/actions/${actionId}/cancel`, {}, { baseURL: '/api/v2' })
      .then((r) => r.data as { status: string }),
  getPlan: (planId: number) =>
    http.get(`/assistant/plans/${planId}`, { baseURL: '/api/v2' }).then((r) => r.data as AssistantPlanPayload & { current_step: number }),
  planAction: (planId: number, op: 'start' | 'pause' | 'resume' | 'cancel') =>
    http.post(`/assistant/plans/${planId}/${op}`, {}, { baseURL: '/api/v2' }).then((r) => r.data as { id: number; status: string }),
  usage: () => http.get('/assistant/usage', { baseURL: '/api/v2' }).then((r) => r.data as AssistantUsage),
  archiveConversation: (conversationId: number) =>
    http.delete(`/assistant/conversations/${conversationId}`, { baseURL: '/api/v2' }).then((r) => r.data as AssistantConversation),
}

export type ShortDramaStatus = {
  enabled: boolean
  version: '2.1'
  stage: 'foundation' | 'document_import' | 'screenplay' | 'world_setting' | 'storyboard' | 'production'
  capabilities: {
    projects: boolean
    story_import: boolean
    story_bible: boolean
    storyboard: boolean
    task_bridge: boolean
    screenplay: boolean
    world_setting: boolean
    ai_adaptation: boolean
  }
}

export type ShortDramaProject = {
  id: number
  owner_id: number
  name: string
  synopsis: string
  source_type: 'idea' | 'outline' | 'script' | 'novel'
  status: string
  stage: string
  cover_resource_id: number | null
  settings: Record<string, unknown>
  lock_version: number
  deleted_at: string | null
  created_at: string
  updated_at: string
}

export type ShortDramaBrief = {
  id: number
  owner_id: number
  project_id: number
  genre: string
  audience: string
  tone: string
  platform: string
  aspect_ratio: string
  episode_count: number
  episode_duration: number
  quality_tier: 'draft' | 'standard' | 'final'
  visual_style: string
  constraints: Record<string, unknown>
  lock_version: number
  created_at: string
  updated_at: string
}

export type ShortDramaProjectSummary = ShortDramaProject & {
  episode_count: number
  scene_count: number
  shot_count: number
}

export type ShortDramaOverview = {
  project: ShortDramaProject
  brief: ShortDramaBrief
  episode_count: number
  scene_count: number
  shot_count: number
  take_count: number
  selected_take_count: number
  creative_job_count: number
  active_job_count: number
}

export type ShortDramaDocument = {
  id: number
  owner_id: number
  project_id: number
  resource_id: number
  filename: string
  source_format: 'txt' | 'docx' | 'epub'
  title: string
  encoding: string | null
  status: string
  total_chapters: number
  total_paragraphs: number
  total_chars: number
  error: string | null
  created_at: string
  updated_at: string
}

export type CreativeJobLog = { time: string; level: string; message: string }

export type CreativeJob = {
  id: number
  owner_id: number
  project_id: number | null
  job_type: string
  status: string
  progress: number
  input_payload: Record<string, unknown>
  output_payload: Record<string, unknown>
  logs: CreativeJobLog[]
  error: string | null
  retries: number
  heartbeat_at: string | null
  started_at: string | null
  finished_at: string | null
  cancelled_at: string | null
  parent_job_id: number | null
  provider_config_id: number | null
  prompt_template_id: number | null
  model: string | null
  token_usage: { input_tokens?: number; output_tokens?: number; total_tokens?: number }
  estimated_cost: number
  created_at: string
  updated_at: string
}

export type SourceParagraph = { id: number; paragraph_index: number; text: string; char_count: number; source_locator: string }
export type SourceChapter = { id: number; number: number; title: string | null; char_count: number; paragraphs: SourceParagraph[] }
export type SourceContent = { document: ShortDramaDocument; chapters: SourceChapter[] }
export type AIProvider = {id:number;name:string;provider:string;base_url:string;model:string;api_key_hint:string;enabled:boolean;is_default:boolean;timeout_seconds:number;max_tokens:number;created_at:string;updated_at:string}
export type ImageProvider = {id:number;name:string;provider:'gemini_web2api'|'gemini_proxy';base_url:string;model:string;api_key_hint:string;enabled:boolean;is_default:boolean;timeout_seconds:number;max_concurrency:number;created_at:string;updated_at:string}
export type NovelAnalysis = {id:number;owner_id:number;project_id:number;document_id:number;generation_record_id:number|null;version:number;status:string;chapter_start:number;chapter_end:number;content:Record<string,any>;validation_errors:Array<Record<string,any>>;confirmed_at:string|null;created_at:string;updated_at:string}

export type AdaptationOption = {
  key: string
  label: string
  description: string
  metrics: { episode_count: number; source_chapters: number; pace_ratio: number }
  episodes: Array<Record<string, unknown>>
}
export type AdaptationCandidate = {
  id: number; owner_id: number; project_id: number; document_id: number
  chapter_start: number; chapter_end: number; status: string
  options: AdaptationOption[]; validation_errors: Array<Record<string, unknown>>
  confirmed_option: string | null; confirmed_version_id: number | null
  created_at: string; updated_at: string
}
export type ScreenplayElement = { type: 'action' | 'dialogue' | 'narration' | 'transition'; text: string; speaker?: string }
export type SourceReference = { document_id: number; chapter_number: number; paragraph_start: number; paragraph_end: number }
export type DramaScene = {
  id: number; owner_id: number; episode_id: number; scene_no: string; heading: string
  location_name: string; time_of_day: string; interior_exterior: string; content: string
  elements: ScreenplayElement[]; source_references: SourceReference[]; character_ids: number[]; location_id: number | null; purpose: string
  target_duration: number; sort_order: number; status: string; lock_version: number
  created_at: string; updated_at: string
}
export type DramaEpisode = {
  id: number; owner_id: number; project_id: number; number: number; title: string; synopsis: string
  target_duration: number; core_conflict: string; emotional_arc: string; opening_hook: string; ending_hook: string; is_locked: boolean
  sort_order: number; status: string; lock_version: number
  created_at: string; updated_at: string; scenes: DramaScene[]
}
export type ScreenplayRevisionCandidate = {
  id:number;owner_id:number;project_id:number;episode_id:number;generation_record_id:number|null;base_lock_version:number
  status:string;instruction:string;content:Record<string,any>;validation_errors:Array<Record<string,any>>
  confirmed_version_id:number|null;confirmed_at:string|null;created_at:string;updated_at:string
}
export type Screenplay = { project: ShortDramaProject; episodes: DramaEpisode[]; current_version_id: number | null; draft_changed: boolean }
export type StoryVersion = {
  id: number; owner_id: number; project_id: number; parent_version_id: number | null; version: number
  name: string; source: string; summary: string; content: Record<string, any>; is_current: boolean
  created_at: string; updated_at: string
}
export type WorldCandidate = {
  id: number; owner_id: number; project_id: number; story_version_id: number | null; status: string
  payload: Record<string, any>; conflicts: Array<Record<string, any>>; confirmed_at: string | null
  created_at: string; updated_at: string
}
export type WorldCharacter = {
  id: number; owner_id: number; project_id: number; name: string; aliases: string[]; identity: string
  age_appearance: string; appearance: string; personality: string; relationships: Record<string, any>
  negative_traits: string[]; source_references: SourceReference[]; reference_resource_ids: number[]
  primary_resource_id: number | null; status: 'draft' | 'confirmed'; variants: CharacterVariant[]; created_at: string; updated_at: string
}
export type CharacterVariant = { id: number; owner_id: number; character_id: number; name: string; description: string; wardrobe: string; hairstyle: string; makeup: string; primary_resource_id: number|null; reference_resource_ids: number[]; source_references: SourceReference[]; status:'draft'|'confirmed';version:number;is_default:boolean;created_at: string; updated_at: string }
export type WorldLocation = {
  id: number; owner_id: number; project_id: number; name: string; description: string; spatial_layout: string
  time_weather: string; lighting: string; color_palette: string[]; fixed_objects: string[]
  source_references: SourceReference[]; reference_resource_ids: number[]; primary_resource_id: number | null
  status: 'draft' | 'confirmed'; created_at: string; updated_at: string
}
export type WorldProp = {
  id: number; owner_id: number; project_id: number; name: string; description: string; appearance: string
  appearance_scope: string; owner_character_id: number | null; continuity_note: string
  source_references: SourceReference[]; reference_resource_ids: number[]; resource_id: number | null
  status: 'draft' | 'confirmed'; created_at: string; updated_at: string
}
export type WorldRelationship = {
  id: number; owner_id: number; project_id: number; source_character_id: number; target_character_id: number
  relationship_type: string; description: string; source_references: SourceReference[]
  status: 'draft' | 'confirmed'; created_at: string; updated_at: string
}
export type WorldOverview = { characters: WorldCharacter[]; locations: WorldLocation[]; props: WorldProp[]; relationships: WorldRelationship[] }
export type DramaShot = {
  id:number;owner_id:number;scene_id:number;source_story_version_id:number|null;shot_no:number;sort_order:number
  purpose:string;visual_description:string;action:string;expression:string;dialogue:string;timeline_storyboard:string;video_prompt:string;negative_prompt:string;continuity:string;character_ids:number[]
  location_id:number|null;prop_ids:number[];mood:string;shot_size:string;camera_angle:string;camera_movement:string
  composition:string;transition:string;duration:number;first_frame_resource_id:number|null;last_frame_resource_id:number|null
  pose_resource_id:number|null;reference_video_resource_id:number|null;reference_audio_resource_id:number|null
  reference_resource_ids:number[];status:'draft'|'ready';production_settings:Record<string,any>;lock_version:number
  created_at:string;updated_at:string
}
export type StoryboardScene = {scene:DramaScene;shots:DramaShot[];shot_duration:number;target_duration:number;duration_delta:number;blockers:string[]}
export type StoryboardEpisode = {episode:DramaEpisode;scenes:StoryboardScene[]}
export type Storyboard = {project:ShortDramaProject;episodes:StoryboardEpisode[];total_shots:number;ready_shots:number;total_duration:number}
export type StoryboardCandidate = {id:number;owner_id:number;project_id:number;scene_id:number;story_version_id:number;status:string;payload:{shots:Array<Record<string,any>>;target_duration:number;existing_shots:number};validation_warnings:Array<{code:string;message:string}>;confirmed_mode:string|null;confirmed_at:string|null;created_at:string;updated_at:string}
export type CompiledShotTask = {shot_id:number;generation_type_id:number;generation_type_name:string;media_type:'image'|'video'|'audio';workflow_version_id:number;workflow_name:string;params:Record<string,any>;prompt:string;input_resource_ids:number[];validation_errors:Array<{path:string;code:string;message:string}>;validation_warnings:Array<{path:string;code:string;message:string}>}
export type ShotTaskLink = {id:number;owner_id:number;shot_id:number;task_id:number;take_id:number|null;purpose:string;status:string;idempotency_key:string;output_payload:Record<string,any>;sync_error:string|null;sync_attempts:number;next_retry_at:string|null;created_at:string;updated_at:string}
export type DramaTake = {id:number;owner_id:number;shot_id:number;resource_id:number;source_task_id:number|null;take_no:number;status:string;is_selected:boolean;generation_snapshot:Record<string,any>;review_note:string;resource:{id:number;filename:string;media_type:'image'|'video'|'audio';mime:string;width:number|null;height:number|null;duration:number|null;size:number};created_at:string;updated_at:string}
export type ShotProduction = {shot:DramaShot;tasks:Array<{link:ShotTaskLink;task_status:string;task_error:string|null;generation_type_id:number|null;workflow_version_id:number|null;params:Record<string,any>;created_at:string}>;takes:DramaTake[]}
export type EpisodeScript = {episode_id:number;project_id:number;title:string;mode:'novel'|'storyboard';text:string;settings:Record<string,any>;script_revision:number;lock_version:number;updated_at:string;diagnostics:{gates:Array<Record<string,any>>;dialogues:Array<Record<string,any>>;suggestions:Array<Record<string,any>>;summary:Record<string,number>;all_rules_are_advisory:boolean}}
export type ScriptManifest = {id:number;owner_id:number;project_id:number;episode_id:number;version:number;status:string;source_script_revision:number;mode:'novel'|'storyboard';summary:string;total_duration:number;content:{analysis_context?:Record<string,any>;schema_version?:number;story_summary:string;scenes:Array<Record<string,any>>;characters:Array<Record<string,any>>;locations:Array<Record<string,any>>;props:Array<Record<string,any>>};validation_errors:Array<{severity:'p0'|'p1'|'p2';path:string;message:string;category?:string;blocking_stage?:string|null;actionable?:boolean;action?:string;action_label?:string;action_payload?:Record<string,any>}>;lock_version:number;confirmed_at:string|null;created_at:string;updated_at:string}
export type ProjectAssetVersion = {id:number;owner_id:number;project_id:number;entity_type:'character'|'variant'|'location'|'prop';entity_id:number;version:number;resource_id:number|null;source_task_id:number|null;status:string;is_current:boolean;prompt:string;generation_snapshot:Record<string,any>;created_at:string;updated_at:string}
export type PhaseOneCasting = {characters:WorldCharacter[];locations:WorldLocation[];props:WorldProp[];asset_versions:ProjectAssetVersion[]}
export type DramaPipeline = {skill:Record<string,any>;project_id:number;episode_id:number;stages:Array<{id:string;name:string;status:string}>;requirements:Array<{stable_key:string;entity_type:string;entity_id:number;name:string;grade:string;required:boolean;ready:boolean;resource_id:number|null;reason:string}>;pending_assets:Array<Record<string,any>>;asset_atlas_locked:boolean;spatial_issues:Array<{type:string;scene_id?:number;shot_id?:number;label:string;message:string}>;spatial_storyboard_locked:boolean;prompt_ready:boolean;quality_issues:Array<{level:string;shot_id?:number;message:string}>;counts:Record<string,number>}
export type StructuredImportType = 'script'|'assets'|'video_prompts'
export type StructuredDramaImport = {id:number;owner_id:number;project_id:number;batch_key:string;data_type:StructuredImportType;filename:string;checksum:string;parsed_data:Record<string,any>;status:string;error:string;created_at:string;updated_at:string}

export const shortDramaApi = {
  status: () => http.get('/short-drama/status', { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaStatus),
  projects: (params?: Record<string, unknown>) => http.get('/short-drama/projects', { baseURL: '/api/v2', params }).then((r) => r.data as { items: ShortDramaProjectSummary[]; total: number; page: number; page_size: number }),
  createProject: (body: Record<string, unknown>) => http.post('/short-drama/projects', body, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaProject),
  quickCreateProject: (body: Record<string, unknown>) => http.post('/short-drama/projects/quick-create', body, { baseURL: '/api/v2' }).then((r) => r.data as {project:ShortDramaProject;episode_id:number}),
  project: (id: number) => http.get(`/short-drama/projects/${id}`, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaProject),
  patchProject: (id: number, body: Record<string, unknown>) => http.patch(`/short-drama/projects/${id}`, body, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaProject),
  deleteProject: (id: number) => http.delete(`/short-drama/projects/${id}`, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaProject),
  restoreProject: (id: number) => http.post(`/short-drama/projects/${id}/restore`, null, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaProject),
  brief: (id: number) => http.get(`/short-drama/projects/${id}/brief`, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaBrief),
  saveBrief: (id: number, body: Record<string, unknown>) => http.put(`/short-drama/projects/${id}/brief`, body, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaBrief),
  overview: (id: number) => http.get(`/short-drama/projects/${id}/overview`, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaOverview),
  episodeScript: (projectId:number,episodeId:number) => http.get(`/short-drama/projects/${projectId}/episodes/${episodeId}/script`,{baseURL:'/api/v2'}).then(r=>r.data as EpisodeScript),
  saveEpisodeScript: (projectId:number,episodeId:number,body:Record<string,unknown>) => http.patch(`/short-drama/projects/${projectId}/episodes/${episodeId}/script`,body,{baseURL:'/api/v2'}).then(r=>r.data as EpisodeScript),
  generateScriptManifest: (projectId:number,episodeId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/generate`,body,{baseURL:'/api/v2'}).then(r=>r.data as CreativeJob),
  scriptManifests: (projectId:number,episodeId:number) => http.get(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests`,{baseURL:'/api/v2'}).then(r=>r.data as ScriptManifest[]),
  saveScriptManifest: (projectId:number,episodeId:number,manifestId:number,body:Record<string,unknown>) => http.patch(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/${manifestId}`,body,{baseURL:'/api/v2'}).then(r=>r.data as ScriptManifest),
  previewScriptManifestSplit: (projectId:number,episodeId:number,manifestId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/${manifestId}/split-preview`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  applyScriptManifestSplit: (projectId:number,episodeId:number,manifestId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/${manifestId}/split-apply`,body,{baseURL:'/api/v2'}).then(r=>r.data as ScriptManifest),
  confirmScriptManifest: (projectId:number,episodeId:number,manifestId:number) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/${manifestId}/confirm`,null,{baseURL:'/api/v2'}).then(r=>r.data as ScriptManifest),
  unlockScriptManifest: (projectId:number,episodeId:number,manifestId:number) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/${manifestId}/unlock`,null,{baseURL:'/api/v2'}).then(r=>r.data as ScriptManifest),
  reviewScriptManifest: (projectId:number,episodeId:number,manifestId:number) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/${manifestId}/review`,null,{baseURL:'/api/v2'}).then(r=>r.data as ScriptManifest),
  deleteScriptManifest: (projectId:number,episodeId:number,manifestId:number) => http.delete(`/short-drama/projects/${projectId}/episodes/${episodeId}/manifests/${manifestId}`,{baseURL:'/api/v2'}).then(r=>r.data as {deleted:boolean}),
  phaseOneCasting: (projectId:number) => http.get(`/short-drama/projects/${projectId}/casting`,{baseURL:'/api/v2'}).then(r=>r.data as PhaseOneCasting),
  dramaPipeline: (projectId:number,episodeId:number) => http.get('/short-drama/projects/'+projectId+'/episodes/'+episodeId+'/pipeline',{baseURL:'/api/v2'}).then(r=>r.data as DramaPipeline),
  confirmAssetAtlas: (projectId:number,episodeId:number) => http.post('/short-drama/projects/'+projectId+'/episodes/'+episodeId+'/asset-atlas/confirm',null,{baseURL:'/api/v2'}).then(r=>r.data as DramaPipeline),
  confirmSpatialStoryboard: (projectId:number,episodeId:number) => http.post('/short-drama/projects/'+projectId+'/episodes/'+episodeId+'/spatial-storyboard/confirm',null,{baseURL:'/api/v2'}).then(r=>r.data as DramaPipeline),
  generateVideoPrompts: (projectId:number,episodeId:number,body:Record<string,unknown>) => http.post('/short-drama/projects/'+projectId+'/episodes/'+episodeId+'/video-prompts/generate',body,{baseURL:'/api/v2'}).then(r=>r.data as CreativeJob),
  copyProjectAsset: (projectId:number,entityType:'character'|'location'|'prop',entityId:number) => http.post(`/short-drama/projects/${projectId}/assets/${entityType}/${entityId}/copy`,null,{baseURL:'/api/v2'}).then(r=>r.data as {entity_type:string;entity_id:number;name:string}),
  createProjectAssetVersion: (projectId:number,entityType:string,entityId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/assets/${entityType}/${entityId}/versions`,body,{baseURL:'/api/v2'}).then(r=>r.data as ProjectAssetVersion),
  adoptProjectAssetVersion: (projectId:number,versionId:number) => http.post(`/short-drama/projects/${projectId}/asset-versions/${versionId}/adopt`,null,{baseURL:'/api/v2'}).then(r=>r.data as ProjectAssetVersion),
  bindShotCharacter: (projectId:number,shotId:number,body:Record<string,unknown>) => http.put(`/short-drama/projects/${projectId}/shots/${shotId}/character-binding`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  documents: (id: number) => http.get(`/short-drama/projects/${id}/documents`, { baseURL: '/api/v2' }).then((r) => r.data as ShortDramaDocument[]),
  importDocument: (id: number, file: File, onProgress?: (percent: number) => void) => {
    const body = new FormData()
    body.append('file', file)
    return http.post(`/short-drama/projects/${id}/imports`, body, {
      baseURL: '/api/v2',
      onUploadProgress: (event) => {
        if (event.total) onProgress?.(Math.round((event.loaded / event.total) * 100))
      },
    }).then((r) => r.data as { document: ShortDramaDocument; job: CreativeJob })
  },
  structuredImports: (id:number) => http.get(`/short-drama/projects/${id}/structured-imports`,{baseURL:'/api/v2'}).then(r=>r.data as StructuredDramaImport[]),
  previewStructuredImport: (id:number,dataType:StructuredImportType,file:File) => { const body=new FormData();body.append('data_type',dataType);body.append('file',file);return http.post(`/short-drama/projects/${id}/structured-imports/preview`,body,{baseURL:'/api/v2'}).then(r=>r.data as {data_type:StructuredImportType;filename:string;checksum:string;parsed_data:Record<string,any>}) },
  applyStructuredImport: (id:number,dataType:StructuredImportType,file:File,batchKey?:string) => { const body=new FormData();body.append('data_type',dataType);body.append('file',file);if(batchKey)body.append('batch_key',batchKey);return http.post(`/short-drama/projects/${id}/structured-imports/apply`,body,{baseURL:'/api/v2'}).then(r=>r.data as {item:StructuredDramaImport;applied_counts:Record<string,number>;idempotent:boolean}) },
  jobs: (params?: Record<string, unknown>) => http.get('/short-drama/jobs', { baseURL: '/api/v2', params }).then((r) => r.data as { items: CreativeJob[]; total: number; page: number; page_size: number }),
  job: (id: number) => http.get(`/short-drama/jobs/${id}`, { baseURL: '/api/v2' }).then((r) => r.data as CreativeJob),
  cancelJob: (id: number) => http.post(`/short-drama/jobs/${id}/cancel`, null, { baseURL: '/api/v2' }).then((r) => r.data as CreativeJob),
  retryJob: (id: number) => http.post(`/short-drama/jobs/${id}/retry`, null, { baseURL: '/api/v2' }).then((r) => r.data as CreativeJob),
  aiProviders: () => http.get('/short-drama/ai/providers', { baseURL: '/api/v2' }).then(r=>r.data as AIProvider[]),
  createAIProvider: (body:Record<string,unknown>) => http.post('/short-drama/ai/providers',body,{baseURL:'/api/v2'}).then(r=>r.data as AIProvider),
  updateAIProvider: (id:number,body:Record<string,unknown>) => http.put(`/short-drama/ai/providers/${id}`,body,{baseURL:'/api/v2'}).then(r=>r.data as AIProvider),
  deleteAIProvider: (id:number) => http.delete(`/short-drama/ai/providers/${id}`,{baseURL:'/api/v2'}).then(r=>r.data as {deleted:boolean;detached_records?:number}),
  testAIProvider: (id:number) => http.post(`/short-drama/ai/providers/${id}/test`,null,{baseURL:'/api/v2'}).then(r=>r.data as {ok:boolean;model:string;latency_ms:number}),
  // AI 提示词模板管理
  promptTemplates: (code?:string) => http.get(`/short-drama/ai/prompt-templates`,{baseURL:'/api/v2',params:code?{code}:{}}).then(r=>r.data as Array<{id:number;code:string;name:string;version:number;system_prompt:string;user_prompt:string;enabled:boolean;created_at:string}>),
  updatePromptTemplate: (id:number,body:Record<string,unknown>) => http.put(`/short-drama/ai/prompt-templates/${id}`,body,{baseURL:'/api/v2'}).then(r=>r.data as {id:number;code:string;name:string;version:number;system_prompt:string;user_prompt:string}),
  // AI 调用日志
  aiRecords: (projectId:number,params?:Record<string,unknown>) => http.get(`/short-drama/projects/${projectId}/ai/records`,{baseURL:'/api/v2',params}).then(r=>r.data as Array<{id:number;operation:string;model:string;status:string;input_tokens:number;output_tokens:number;total_tokens:number;estimated_cost:number;duration_ms:number;error:string|null;request_snapshot:Record<string,unknown>;response_snapshot:Record<string,unknown>;created_at:string;finished_at:string|null}>),
  analyzeNovel: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/ai/analyze`,body,{baseURL:'/api/v2'}).then(r=>r.data as CreativeJob),
  novelAnalyses: (projectId:number) => http.get(`/short-drama/projects/${projectId}/ai/analyses`,{baseURL:'/api/v2'}).then(r=>r.data as NovelAnalysis[]),
  confirmNovelAnalysis: (projectId:number,analysisId:number) => http.post(`/short-drama/projects/${projectId}/ai/analyses/${analysisId}/confirm`,null,{baseURL:'/api/v2'}).then(r=>r.data as NovelAnalysis),
  generateAIAdaptation: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/ai/adaptation`,body,{baseURL:'/api/v2'}).then(r=>r.data as CreativeJob),
  sourceContent: (projectId: number, documentId: number, params?: Record<string, unknown>) => http.get(`/short-drama/projects/${projectId}/documents/${documentId}/content`, { baseURL: '/api/v2', params }).then((r) => r.data as SourceContent),
  createCandidate: (projectId: number, body: Record<string, unknown>) => http.post(`/short-drama/projects/${projectId}/adaptation-candidates`, body, { baseURL: '/api/v2' }).then((r) => r.data as AdaptationCandidate),
  candidates: (projectId: number) => http.get(`/short-drama/projects/${projectId}/adaptation-candidates`, { baseURL: '/api/v2' }).then((r) => r.data as AdaptationCandidate[]),
  confirmCandidate: (projectId: number, candidateId: number, body: Record<string, unknown>) => http.post(`/short-drama/projects/${projectId}/adaptation-candidates/${candidateId}/confirm`, body, { baseURL: '/api/v2' }).then((r) => r.data as StoryVersion),
  screenplay: (projectId: number) => http.get(`/short-drama/projects/${projectId}/screenplay`, { baseURL: '/api/v2' }).then((r) => r.data as Screenplay),
  createEpisode: (projectId: number, body: Record<string, unknown>) => http.post(`/short-drama/projects/${projectId}/episodes`, body, { baseURL: '/api/v2' }).then((r) => r.data as DramaEpisode),
  patchEpisode: (projectId: number, episodeId: number, body: Record<string, unknown>) => http.patch(`/short-drama/projects/${projectId}/episodes/${episodeId}`, body, { baseURL: '/api/v2' }).then((r) => r.data as DramaEpisode),
  generateEpisodeScreenplay: (projectId:number,episodeId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/ai/generate`,body,{baseURL:'/api/v2'}).then(r=>r.data as CreativeJob),
  episodeScreenplayCandidates: (projectId:number,episodeId:number) => http.get(`/short-drama/projects/${projectId}/episodes/${episodeId}/ai/candidates`,{baseURL:'/api/v2'}).then(r=>r.data as ScreenplayRevisionCandidate[]),
  confirmEpisodeScreenplayCandidate: (projectId:number,episodeId:number,candidateId:number) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/ai/candidates/${candidateId}/confirm`,null,{baseURL:'/api/v2'}).then(r=>r.data as StoryVersion),
  deleteEpisode: (projectId: number, episodeId: number) => http.delete(`/short-drama/projects/${projectId}/episodes/${episodeId}`, { baseURL: '/api/v2' }),
  createScene: (projectId: number, episodeId: number, body: Record<string, unknown>) => http.post(`/short-drama/projects/${projectId}/episodes/${episodeId}/scenes`, body, { baseURL: '/api/v2' }).then((r) => r.data as DramaScene),
  patchScene: (projectId: number, sceneId: number, body: Record<string, unknown>) => http.patch(`/short-drama/projects/${projectId}/scenes/${sceneId}`, body, { baseURL: '/api/v2' }).then((r) => r.data as DramaScene),
  deleteScene: (projectId: number, sceneId: number) => http.delete(`/short-drama/projects/${projectId}/scenes/${sceneId}`, { baseURL: '/api/v2' }),
  reorderScreenplay: (projectId: number, body: Record<string, unknown>) => http.put(`/short-drama/projects/${projectId}/screenplay/reorder`, body, { baseURL: '/api/v2' }).then((r) => r.data as Screenplay),
  createVersion: (projectId: number, name: string) => http.post(`/short-drama/projects/${projectId}/versions`, { name }, { baseURL: '/api/v2' }).then((r) => r.data as StoryVersion),
  versions: (projectId: number) => http.get(`/short-drama/projects/${projectId}/versions`, { baseURL: '/api/v2' }).then((r) => r.data as { items: StoryVersion[] }),
  version: (projectId: number, versionId: number) => http.get(`/short-drama/projects/${projectId}/versions/${versionId}`, { baseURL: '/api/v2' }).then((r) => r.data as StoryVersion),
  renameVersion: (projectId: number, versionId: number, name: string) => http.patch(`/short-drama/projects/${projectId}/versions/${versionId}`, { name }, { baseURL: '/api/v2' }).then((r) => r.data as StoryVersion),
  restoreVersion: (projectId: number, versionId: number) => http.post(`/short-drama/projects/${projectId}/versions/${versionId}/restore`, null, { baseURL: '/api/v2' }).then((r) => r.data as StoryVersion),
  extractWorld: (projectId: number) => http.post(`/short-drama/projects/${projectId}/world-candidates`, null, { baseURL: '/api/v2' }).then((r) => r.data as WorldCandidate),
  confirmWorld: (projectId: number, candidateId: number, skipExisting = true) => http.post(`/short-drama/projects/${projectId}/world-candidates/${candidateId}/confirm`, { skip_existing: skipExisting }, { baseURL: '/api/v2' }).then((r) => r.data as WorldCandidate),
  world: (projectId: number) => http.get(`/short-drama/projects/${projectId}/world`, { baseURL: '/api/v2' }).then((r) => r.data as WorldOverview),
  createWorldItem: (projectId: number, kind: 'characters'|'locations'|'props'|'relationships', body: Record<string, unknown>) => http.post(`/short-drama/projects/${projectId}/${kind}`, body, { baseURL: '/api/v2' }).then((r) => r.data),
  updateWorldItem: (projectId: number, kind: 'characters'|'locations'|'props'|'relationships', itemId: number, body: Record<string, unknown>) => http.put(`/short-drama/projects/${projectId}/${kind}/${itemId}`, body, { baseURL: '/api/v2' }).then((r) => r.data),
  deleteWorldItem: (projectId: number, kind: 'characters'|'locations'|'props'|'relationships', itemId: number) => http.delete(`/short-drama/projects/${projectId}/${kind}/${itemId}`, { baseURL: '/api/v2' }),
  createCharacterVariant: (projectId: number, characterId: number, body: Record<string, unknown>) => http.post(`/short-drama/projects/${projectId}/characters/${characterId}/variants`, body, { baseURL: '/api/v2' }).then((r) => r.data as CharacterVariant),
  updateCharacterVariant: (projectId: number, characterId: number, variantId: number, body: Record<string, unknown>) => http.put(`/short-drama/projects/${projectId}/characters/${characterId}/variants/${variantId}`, body, { baseURL: '/api/v2' }).then((r) => r.data as CharacterVariant),
  deleteCharacterVariant: (projectId: number, characterId: number, variantId: number) => http.delete(`/short-drama/projects/${projectId}/characters/${characterId}/variants/${variantId}`, { baseURL: '/api/v2' }),
  resourceUsages: (resourceId: number) => http.get(`/short-drama/resources/${resourceId}/usages`, { baseURL: '/api/v2' }).then((r) => r.data as { resource_id: number; usages: Array<Record<string, unknown>> }),
  storyboard: (projectId:number) => http.get(`/short-drama/projects/${projectId}/storyboard`,{baseURL:'/api/v2'}).then(r=>r.data as Storyboard),
  createShotCandidate: (projectId:number,sceneId:number,storyVersionId?:number|null) => http.post(`/short-drama/projects/${projectId}/scenes/${sceneId}/shot-candidates`,{story_version_id:storyVersionId||null},{baseURL:'/api/v2'}).then(r=>r.data as StoryboardCandidate),
  confirmShotCandidate: (projectId:number,candidateId:number,mode:'replace_drafts'|'append') => http.post(`/short-drama/projects/${projectId}/shot-candidates/${candidateId}/confirm`,{mode},{baseURL:'/api/v2'}).then(r=>r.data as StoryboardCandidate),
  createShot: (projectId:number,sceneId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/scenes/${sceneId}/shots`,body,{baseURL:'/api/v2'}).then(r=>r.data as DramaShot),
  updateShot: (projectId:number,shotId:number,body:Record<string,unknown>) => http.put(`/short-drama/projects/${projectId}/shots/${shotId}`,body,{baseURL:'/api/v2'}).then(r=>r.data as DramaShot),
  deleteShot: (projectId:number,shotId:number) => http.delete(`/short-drama/projects/${projectId}/shots/${shotId}`,{baseURL:'/api/v2'}),
  copyShot: (projectId:number,shotId:number) => http.post(`/short-drama/projects/${projectId}/shots/${shotId}/copy`,null,{baseURL:'/api/v2'}).then(r=>r.data as DramaShot),
  splitShot: (projectId:number,shotId:number,splitRatio=.5) => http.post(`/short-drama/projects/${projectId}/shots/${shotId}/split`,{split_ratio:splitRatio},{baseURL:'/api/v2'}).then(r=>r.data as DramaShot[]),
  mergeShots: (projectId:number,shotIds:number[]) => http.post(`/short-drama/projects/${projectId}/shots/merge`,{shot_ids:shotIds},{baseURL:'/api/v2'}).then(r=>r.data as DramaShot),
  reorderShots: (projectId:number,sceneId:number,shotIds:number[]) => http.put(`/short-drama/projects/${projectId}/scenes/${sceneId}/shots/reorder`,{shot_ids:shotIds},{baseURL:'/api/v2'}).then(r=>r.data as DramaShot[]),
  bulkPatchShots: (projectId:number,body:Record<string,unknown>) => http.patch(`/short-drama/projects/${projectId}/shots/bulk`,body,{baseURL:'/api/v2'}).then(r=>r.data as DramaShot[]),
  compileProduction: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/production/compile`,body,{baseURL:'/api/v2'}).then(r=>r.data as CompiledShotTask[]),
  createProductionTasks: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/production/tasks`,body,{baseURL:'/api/v2'}).then(r=>r.data as {batch_id:number|null;created_task_ids:number[];existing_task_ids:number[];links:ShotTaskLink[];submitted:boolean}),
  shotProduction: (projectId:number,shotId:number) => http.get(`/short-drama/projects/${projectId}/shots/${shotId}/production`,{baseURL:'/api/v2'}).then(r=>r.data as ShotProduction),
  reconcileProductionTask: (projectId:number,taskId:number) => http.post(`/short-drama/projects/${projectId}/tasks/${taskId}/reconcile`,null,{baseURL:'/api/v2'}).then(r=>r.data as DramaTake[]),
  selectTake: (projectId:number,takeId:number,selected=true) => http.post(`/short-drama/projects/${projectId}/takes/${takeId}/${selected?'select':'unselect'}`,null,{baseURL:'/api/v2'}).then(r=>r.data as DramaTake),
  reviewTake: (projectId:number,takeId:number,review_note:string) => http.patch(`/short-drama/projects/${projectId}/takes/${takeId}/review`,{review_note},{baseURL:'/api/v2'}).then(r=>r.data as DramaTake),
  deleteTake: (projectId:number,takeId:number) => http.delete(`/short-drama/projects/${projectId}/takes/${takeId}`,{baseURL:'/api/v2'}),
  regenerateTake: (projectId:number,takeId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/takes/${takeId}/regenerate`,body,{baseURL:'/api/v2'}).then(r=>r.data as {task_id:number;link:ShotTaskLink}),
  // ---- V3 导演前期 ----
  directorWorkflow: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/workflow-runs`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorCreateWorkflow: (projectId:number) => http.post(`/short-drama/projects/${projectId}/director/workflow-runs`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorAdvance: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/workflow-runs/advance`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorSetGate: (projectId:number,step:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/workflow-runs/gates/${step}`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorIdentities: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/stable-identities`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorAllocateIdentity: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/stable-identities`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorRetireIdentity: (projectId:number,identityId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/stable-identities/${identityId}/retire`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorSubmitApproval: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/approvals`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApprovals: (projectId:number,params?:Record<string,unknown>) => http.get(`/short-drama/projects/${projectId}/director/approvals`,{baseURL:'/api/v2',params}).then(r=>r.data),
  directorApprove: (projectId:number,approvalId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/approvals/${approvalId}/approve`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorReject: (projectId:number,approvalId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/approvals/${approvalId}/reject`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  // V3 故事台账
  directorGenerateLedger: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/ledgers/generate`,body,{baseURL:'/api/v2'}).then(r=>r.data as CreativeJob),
  directorLedgers: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/ledgers`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorLedgerDetail: (projectId:number,ledgerId:number) => http.get(`/short-drama/projects/${projectId}/director/ledgers/${ledgerId}`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApproveLedger: (projectId:number,ledgerId:number) => http.post(`/short-drama/projects/${projectId}/director/ledgers/${ledgerId}/approve`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorCreateDecision: (projectId:number,ledgerId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/ledgers/${ledgerId}/decisions`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorResolveDecision: (projectId:number,decisionId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/ledger-decisions/${decisionId}/resolve`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  // V3 场景台账
  directorSyncSceneLedgers: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/scene-ledgers/sync`,body,{baseURL:'/api/v2'}).then(r=>r.data as {aligned:number;created:number;retired:number}),
  directorSceneLedgers: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/scene-ledgers`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorSceneLedgerDetail: (projectId:number,stableKey:string) => http.get(`/short-drama/projects/${projectId}/director/scene-ledgers/${stableKey}`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorContinuityFacts: (projectId:number,params?:Record<string,unknown>) => http.get(`/short-drama/projects/${projectId}/director/continuity-facts`,{baseURL:'/api/v2',params}).then(r=>r.data),
  directorAddContinuityFact: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/continuity-facts`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorResolveFact: (projectId:number,factId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/continuity-facts/${factId}/resolve`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorTraceCharacter: (projectId:number,characterKey:string) => http.get(`/short-drama/projects/${projectId}/director/characters/${characterKey}/trace`,{baseURL:'/api/v2'}).then(r=>r.data),
  // V3 风格圣经
  directorStyleBibles: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/style-bibles`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorCreateStyleBible: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/style-bibles`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorDeriveStyleBible: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/style-bibles/derive`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApproveStyleBible: (projectId:number,styleId:number) => http.post(`/short-drama/projects/${projectId}/director/style-bibles/${styleId}/approve`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorCheckpointB: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/checkpoint-b`,{baseURL:'/api/v2'}).then(r=>r.data as {passed:boolean;reason?:string;style_id?:number;palette_id?:number}),
  // V3 锚点
  directorCharacterAnchors: (projectId:number,params?:Record<string,unknown>) => http.get(`/short-drama/projects/${projectId}/director/character-anchors`,{baseURL:'/api/v2',params}).then(r=>r.data),
  directorCreateCharAnchor: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/character-anchors`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApproveCharAnchor: (projectId:number,anchorId:number) => http.post(`/short-drama/projects/${projectId}/director/character-anchors/${anchorId}/approve`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorPropAnchors: (projectId:number,params?:Record<string,unknown>) => http.get(`/short-drama/projects/${projectId}/director/prop-anchors`,{baseURL:'/api/v2',params}).then(r=>r.data),
  directorCreatePropAnchor: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/prop-anchors`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApprovePropAnchor: (projectId:number,anchorId:number) => http.post(`/short-drama/projects/${projectId}/director/prop-anchors/${anchorId}/approve`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorCheckpointC: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/checkpoint-c`,{baseURL:'/api/v2'}).then(r=>r.data as {passed:boolean;reason:string;character_total:number;character_approved:number;character_pending:number;prop_total:number;prop_approved:number;prop_pending:number}),
  // V3 空间资产
  directorSpatialPlans: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/spatial-plans`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorCreateSpatialPlan: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/spatial-plans`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApproveSpatialPlan: (projectId:number,planId:number) => http.post(`/short-drama/projects/${projectId}/director/spatial-plans/${planId}/approve`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorLocationViews: (projectId:number,planId:number) => http.get(`/short-drama/projects/${projectId}/director/spatial-plans/${planId}/views`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorCreateLocationView: (projectId:number,planId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/spatial-plans/${planId}/views`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApproveLocationView: (projectId:number,viewId:number) => http.post(`/short-drama/projects/${projectId}/director/location-views/${viewId}/approve`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  // V3 依赖图
  directorBuildDependencyGraph: (projectId:number) => http.post(`/short-drama/projects/${projectId}/director/dependency-graph/build`,null,{baseURL:'/api/v2'}).then(r=>r.data as {ok:boolean;edges:number}),
  directorDependencies: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/dependencies`,{baseURL:'/api/v2'}).then(r=>r.data as Array<{id:number;downstream_type:string;downstream_ref:string;upstream_type:string;upstream_ref:string;dependency_type:string}>),
  // V3 Stale 记录
  directorStaleRecords: (projectId:number,status?:string) => http.get(`/short-drama/projects/${projectId}/director/stale-records`,{baseURL:'/api/v2',params:{status}}).then(r=>r.data as Array<{id:number;asset_type:string;asset_ref:string;stale_reason:string;detail:string;status:string;resolution:string}>),
  directorResolveStale: (projectId:number,staleId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/stale-records/${staleId}/resolve`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  // V3 Manifest
  directorBuildManifest: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/manifests`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorManifests: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/manifests`,{baseURL:'/api/v2'}).then(r=>r.data as Array<Record<string,unknown>>),
  directorManifestDetail: (projectId:number,manifestId:number) => http.get(`/short-drama/projects/${projectId}/director/manifests/${manifestId}`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApproveManifest: (projectId:number,manifestId:number) => http.post(`/short-drama/projects/${projectId}/director/manifests/${manifestId}/approve`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  // V3 审计
  directorCreateAuditRun: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/audit-runs`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  directorAuditRuns: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/audit-runs`,{baseURL:'/api/v2'}).then(r=>r.data as Array<Record<string,unknown>>),
  directorAuditRunDetail: (projectId:number,runId:number) => http.get(`/short-drama/projects/${projectId}/director/audit-runs/${runId}`,{baseURL:'/api/v2'}).then(r=>r.data),
  directorRunRuleAudit: (projectId:number,runId:number) => http.post(`/short-drama/projects/${projectId}/director/audit-runs/${runId}/run-rules`,null,{baseURL:'/api/v2'}).then(r=>r.data as {ok:boolean;rule_issues:number}),
  directorRunLLMAudit: (projectId:number,runId:number) => http.post(`/short-drama/projects/${projectId}/director/audit-runs/${runId}/run-llm`,null,{baseURL:'/api/v2'}).then(r=>r.data as {ok:boolean;llm_issues:number}),
  directorFinishAudit: (projectId:number,runId:number) => http.post(`/short-drama/projects/${projectId}/director/audit-runs/${runId}/finish`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorWaiveIssue: (projectId:number,issueId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/audit-issues/${issueId}/waive`,body,{baseURL:'/api/v2'}).then(r=>r.data),
  // V3 检测缺口
  directorDetectedGaps: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/detected-gaps`,{baseURL:'/api/v2'}).then(r=>r.data as Array<Record<string,unknown>>),
  // V3 Manifest 编译（第 8 轮）
  directorCompileManifestPreview: (projectId:number,manifestId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/manifests/${manifestId}/compile-preview`,body,{baseURL:'/api/v2'}).then(r=>r.data as {manifest_id:number;manifest_version:number;intents:Array<Record<string,unknown>>;total:number;error_count:number;ok_count:number}),
  directorCreateTasksFromManifest: (projectId:number,manifestId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/manifests/${manifestId}/create-tasks`,body,{baseURL:'/api/v2'}).then(r=>r.data as {manifest_id:number;batch_id:number|null;created:number;reused:number;submitted:boolean}),
  directorManifestTaskLinks: (projectId:number,manifestId:number) => http.get(`/short-drama/projects/${projectId}/director/manifests/${manifestId}/task-links`,{baseURL:'/api/v2'}).then(r=>r.data as Array<{id:number;manifest_item_id:number;asset_stable_key:string|null;task_id:number;task_status:string|null;task_error:string|null;output_resource_id:number|null;take_id:number|null;link_status:string;sync_error:string}>),
  directorRefreshManifestStatus: (projectId:number,manifestId:number) => http.post(`/short-drama/projects/${projectId}/director/manifests/${manifestId}/refresh-status`,null,{baseURL:'/api/v2'}).then(r=>r.data as {manifest_id:number;changed_items:number;summary:Record<string,unknown>}),
  // V3 导演对话/建议/提案（第 9 轮）
  directorContextSnapshot: (projectId:number,purpose:string) => http.get(`/short-drama/projects/${projectId}/director/context-snapshot`,{baseURL:'/api/v2',params:{purpose}}).then(r=>r.data),
  directorGuidance: (projectId:number) => http.post(`/short-drama/projects/${projectId}/director/guidance`,null,{baseURL:'/api/v2'}).then(r=>r.data as {suggestions:Array<{kind:string;title:string;detail:string;severity:string}>;revision_hash:string}),
  directorConversations: (projectId:number) => http.get(`/short-drama/projects/${projectId}/director/conversations`,{baseURL:'/api/v2'}).then(r=>r.data as Array<{id:number;title:string;status:string}>),
  directorCreateConversation: (projectId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/conversations`,body,{baseURL:'/api/v2'}).then(r=>r.data as {id:number;title:string}),
  directorConversationDetail: (projectId:number,conversationId:number) => http.get(`/short-drama/projects/${projectId}/director/conversations/${conversationId}`,{baseURL:'/api/v2'}).then(r=>r.data as {id:number;title:string;messages:Array<{id:number;role:string;content:string;revision_hash:string;created_at:string}>}),
  directorSendChat: (projectId:number,conversationId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/conversations/${conversationId}/messages`,body,{baseURL:'/api/v2'}).then(r=>r.data as {id:number;role:string;content:string;revision_hash:string}),
  directorProposals: (projectId:number,statusFilter?:string) => http.get(`/short-drama/projects/${projectId}/director/action-proposals`,{baseURL:'/api/v2',params:statusFilter?{status_filter:statusFilter}:{}}).then(r=>r.data as Array<{id:number;action_type:string;action_desc:string;target_type:string;target_ref:string;revision_current:boolean;title:string;rationale:string;changes:Array<{field:string;before:string;after:string}>;impact_refs:string[];status:string;apply_error:string;dismissed_reason:string}>),
  directorGenerateProposals: (projectId:number) => http.post(`/short-drama/projects/${projectId}/director/action-proposals/generate`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorApplyProposal: (projectId:number,proposalId:number) => http.post(`/short-drama/projects/${projectId}/director/action-proposals/${proposalId}/apply`,null,{baseURL:'/api/v2'}).then(r=>r.data),
  directorDismissProposal: (projectId:number,proposalId:number,body:Record<string,unknown>) => http.post(`/short-drama/projects/${projectId}/director/action-proposals/${proposalId}/dismiss`,body,{baseURL:'/api/v2'}).then(r=>r.data),
}

export const imageProviderApi = {
  list: () => http.get('/image-providers', { baseURL: '/api/v2' }).then(r => r.data as ImageProvider[]),
  create: (body:Record<string,unknown>) => http.post('/image-providers',body,{baseURL:'/api/v2'}).then(r=>r.data as ImageProvider),
  update: (id:number,body:Record<string,unknown>) => http.put(`/image-providers/${id}`,body,{baseURL:'/api/v2'}).then(r=>r.data as ImageProvider),
  remove: (id:number) => http.delete(`/image-providers/${id}`,{baseURL:'/api/v2'}).then(r=>r.data),
  test: (id:number) => http.post(`/image-providers/${id}/test`,null,{baseURL:'/api/v2'}).then(r=>r.data as {ok:boolean;model:string;model_available:boolean;latency_ms:number}),
}

export const nodeApi = {
  list: () => http.get('/nodes').then((r) => r.data),
  create: (body: any) => http.post('/nodes', body).then((r) => r.data),
  probe: (id: number) => http.post(`/nodes/${id}/probe`, null, { timeout: 15000 }).then((r) => r.data),
}

export const runtimeApi = {
  dispatcher: () => http.get('/runtime/dispatcher').then((r) => r.data),
  release: (taskId: number) => http.post(`/runtime/tasks/${taskId}/release`).then((r) => r.data),
  resubmit: (taskId: number) => http.post(`/runtime/tasks/${taskId}/resubmit`).then((r) => r.data),
}

export const workflowApi = {
  list: (params?: any) =>
    http.get('/workflows', { params }).then((r) => r.data),
  exportAll: (params?: { workflow_id?: number; media_type?: string }) =>
    http.get('/workflows/export', { params }).then((r) => r.data as {
      format: string
      count: number
      workflows: Array<any>
    }),
  exportZip: (params?: { workflow_id?: number; media_type?: string }) =>
    http.get('/workflows/export_zip', { params, responseType: 'blob', timeout: 600000 }),
  importAll: (body: any) =>
    http.post('/workflows/import', body).then((r) => r.data as {
      total: number
      created: number
      skipped: number
      errors: number
      results: Array<{ name: string | null; status: string; reason?: string; error?: string; workflow_id?: number }>
      workflows: Array<any>
    }),
  create: (body: any) => http.post('/workflows', body).then((r) => r.data),
  update: (id: number, body: any) => http.patch(`/workflows/${id}`, body).then((r) => r.data),
  addVersion: (id: number, body: any) =>
    http.post(`/workflows/${id}/versions`, body).then((r) => r.data),
  getVersionDetail: (workflowId: number, versionId: number) =>
    http.get(`/workflows/${workflowId}/versions/${versionId}/detail`).then((r) => r.data as {
      id: number
      version: number
      param_schema: Array<Record<string, any>>
      api_json?: Record<string, any>
      output_mapping?: Record<string, any> | null
      text_output_config?: Record<string, any> | null
      nodes?: Array<Record<string, any>>
    }),
  updateVersion: (workflowId: number, versionId: number, body: any) =>
    http.patch(`/workflows/${workflowId}/versions/${versionId}`, body).then((r) => r.data),
  parse: (api_json: any, generation_type_code?: string, parameters?: any[]) =>
    http.post('/workflows/parse', { api_json, generation_type_code, parameters }).then((r) => r.data),
  test: (workflowId: number, versionId: number, body: any) =>
    http.post(`/workflows/${workflowId}/versions/${versionId}/test`, body).then((r) => r.data),
  remove: (id: number) => http.delete(`/workflows/${id}`),
}

export const genTypeApi = {
  list: (params?: any) => http.get('/generation-types', { params }).then((r) => r.data),
  menu: () => http.get('/generation-types/menu').then((r) => r.data),
  patch: (id: number, body: any) => http.patch(`/generation-types/${id}`, body).then((r) => r.data),
  setDefault: (id: number, workflow_version_id: number) =>
    http.patch(`/generation-types/${id}/default-workflow`, { workflow_version_id }).then((r) => r.data),
  motionTransferSchemes: () => http.get('/generation-types/motion-transfer/parameter-schemes').then((r) => r.data),
  saveMotionTransferSchemes: (schemes: any[]) =>
    http.put('/generation-types/motion-transfer/parameter-schemes', { schemes }).then((r) => r.data),
}

export const generationTypeConfigApi = {
  active: (typeId: number) => http.get(`/generation-types/${typeId}/config`, { baseURL: '/api/v2' }).then((r) => r.data),
  draft: (typeId: number) => http.get(`/generation-types/${typeId}/config/draft`, { baseURL: '/api/v2' }).then((r) => r.data),
  saveDraft: (typeId: number, config: Record<string, unknown>) =>
    http.put(`/generation-types/${typeId}/config/draft`, { config }, { baseURL: '/api/v2' }).then((r) => r.data),
  validate: (typeId: number, config: Record<string, unknown>) =>
    http.post(`/generation-types/${typeId}/config/validate`, { config }, { baseURL: '/api/v2' }).then((r) => r.data),
  publish: (typeId: number) => http.post(`/generation-types/${typeId}/config/publish`, null, { baseURL: '/api/v2' }).then((r) => r.data),
  versions: (typeId: number) => http.get(`/generation-types/${typeId}/config/versions`, { baseURL: '/api/v2' }).then((r) => r.data),
  diff: (typeId: number, fromVersionId: number, toVersionId: number) =>
    http.get(`/generation-types/${typeId}/config/diff`, { baseURL: '/api/v2', params: { from_version_id: fromVersionId, to_version_id: toVersionId } }).then((r) => r.data),
  rollback: (typeId: number, sourceVersionId: number) =>
    http.post(`/generation-types/${typeId}/config/rollback`, { source_version_id: sourceVersionId }, { baseURL: '/api/v2' }).then((r) => r.data),
  deactivate: (typeId: number) => http.post(`/generation-types/${typeId}/config/deactivate`, null, { baseURL: '/api/v2' }).then((r) => r.data),
  remove: (typeId: number) => http.delete(`/generation-types/${typeId}`, { baseURL: '/api/v2' }),
}

export const batchApi = {
  create: (body: any) => http.post('/batches', body).then((r) => r.data),
  list: (params?: any) => http.get('/batches', { params }).then((r) => r.data),
  get: (id: number) => http.get(`/batches/${id}`).then((r) => r.data),
  rows: (id: number) => http.get(`/batches/${id}/rows`).then((r) => r.data),
  status: (id: number) => http.get(`/batches/${id}/status`).then((r) => r.data),
  statuses: (ids: number[]) =>
    ids.length
      ? http.get('/batches/statuses', { params: { ids: ids.join(',') } }).then((r) => r.data)
      : Promise.resolve({}),
  submit: (id: number) => http.post(`/batches/${id}/submit`).then((r) => r.data),
  cancel: (id: number) => http.post(`/batches/${id}/cancel`).then((r) => r.data),
  retryFailed: (id: number) => http.post(`/batches/${id}/retry-failed`).then((r) => r.data),
  importCsv: (id: number, file: File, params: any) => {
    const fd = new FormData()
    fd.append('file', file)
    return http.post(`/batches/${id}/import`, fd, { params }).then((r) => r.data)
  },
  saveTemplate: (id: number) => http.post(`/batches/${id}/save-template`).then((r) => r.data),
}

export const taskApi = {
  list: (params?: any) => http.get('/tasks', { params: { limit: 200, ...params } }).then((r) => r.data),
  count: (params?: any) => http.get('/tasks/count', { params }).then((r) => r.data as { total: number }),
  outputSummaries: (taskIds: number[]) => http.get('/tasks/output-summaries', { params: { task_ids: taskIds.join(',') } }).then((r) => r.data),
  get: (id: number) => http.get(`/tasks/${id}`).then((r) => r.data),
  events: (id: number) => http.get(`/tasks/${id}/events`).then((r) => r.data),
  cancel: (id: number) => http.post(`/tasks/${id}/cancel`).then((r) => r.data),
  retry: (id: number) => http.post(`/tasks/${id}/retry`).then((r) => r.data),
  regenerate: (id: number) => http.post(`/tasks/${id}/regenerate`).then((r) => r.data),
  execute: (id: number, params: Record<string, unknown>) => http.post(`/tasks/${id}/execute`, { params }).then((r) => r.data),
  delete: (id: number) => http.delete(`/tasks/${id}`),
  bulk: (task_ids: number[], action: 'delete' | 'cancel' | 'retry' | 'regenerate') =>
    http.post('/tasks/bulk/action', { task_ids, action }).then((r) => r.data),
  outputs: (id: number) => http.get(`/tasks/${id}/outputs`).then((r) => r.data),
  recheck: (id: number) => http.post(`/tasks/${id}/recheck`).then((r) => r.data),
}

/**
 * V5 自由画布（RFC §13）。画布是第一事实源；backend /api/v2/free-canvas*。
 */
export type FreeCanvasViewport = { x: number; y: number; zoom: number }
export type FreeCanvasBoardSummary = {
  id: number
  project_id: number
  episode_id: number | null
  title: string
  viewport: FreeCanvasViewport | null
  lock_version: number
}
export type FreeCanvasNode = {
  id: number
  kind: 'content' | 'generator' | 'note'
  pos_x: number
  pos_y: number
  width: number | null
  height: number | null
  payload: Record<string, any>
  label_ids: number[]
}
export type FreeCanvasEdge = {
  id: number
  from_node_id: number
  from_port: string
  to_node_id: number
  to_port: string
}
export type FreeCanvasBoard = FreeCanvasBoardSummary & {
  nodes: FreeCanvasNode[]
  edges: FreeCanvasEdge[]
}
export type FreeCanvasLabel = {
  id: number
  project_id: number
  name: string
  color: string
}
export type FreeCanvasDeltaResult = FreeCanvasBoard
export const freeCanvasApi = {
  ensureProject: () =>
    http.get('free-canvas/ensure-project', { baseURL: '/api/v2' }).then((r) => r.data) as Promise<{ id: number; name: string }>,
  listBoards: (projectId: number) =>
    http.get(`free-canvas/projects/${projectId}/boards`, { baseURL: '/api/v2' }).then((r) => r.data),
  createBoard: (projectId: number, body: { title?: string; episode_id?: number | null }) =>
    http.post(`free-canvas/projects/${projectId}/boards`, body, { baseURL: '/api/v2' }).then((r) => r.data),
  getBoard: (boardId: number) =>
    http.get(`free-canvas/boards/${boardId}`, { baseURL: '/api/v2' }).then((r) => r.data),
  patchBoard: (boardId: number, body: { title?: string; viewport?: unknown; lock_version?: number }) =>
    http.patch(`free-canvas/boards/${boardId}`, body, { baseURL: '/api/v2' }).then((r) => r.data),
  patchViewport: (boardId: number, viewport: unknown) =>
    http.patch(`free-canvas/boards/${boardId}/viewport`, { viewport }, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<{
      id: number
      viewport: unknown
      lock_version: number
    }>,
  deleteBoard: (boardId: number) =>
    http.delete(`free-canvas/boards/${boardId}`, { baseURL: '/api/v2' }).then((r) => r.data),
  delta: (boardId: number, body: {
    lock_version: number
    upsert_nodes?: Array<{ id?: number; restore?: boolean; kind: 'content' | 'generator' | 'note'; pos_x: number; pos_y: number; width?: number | null; height?: number | null; payload?: Record<string, any>; label_ids?: number[] }>
    remove_node_ids?: number[]
    upsert_edges?: Array<{ id?: number; from_node_id: number; from_port?: string; to_node_id: number; to_port?: string }>
    remove_edge_ids?: number[]
  }) =>
    http.post(`free-canvas/boards/${boardId}/delta`, body, { baseURL: '/api/v2' }).then((r) => r.data),
  run: (boardId: number, nodeIds: number[], lockVersion?: number) =>
    http.post(`free-canvas/boards/${boardId}/run`, { node_ids: nodeIds, lock_version: lockVersion }, { baseURL: '/api/v2' }).then((r) => r.data),
  /** 视频首帧/尾帧图：POST 截帧 → 新图片资源 + 新 content 节点。 */
  extractFirstFrame: (boardId: number, nodeId: number | string) =>
    http.post(`free-canvas/boards/${boardId}/nodes/${nodeId}/first-frame`, {}, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<{
      node: FreeCanvasNode
      resource_id: number
      created: boolean
      base_version?: number
      lock_version?: number
    }>,
  extractTailFrame: (boardId: number, nodeId: number | string) =>
    http.post(`free-canvas/boards/${boardId}/nodes/${nodeId}/tail-frame`, {}, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<{
      node: FreeCanvasNode
      resource_id: number
      created: boolean
      base_version?: number
      lock_version?: number
    }>,
  listLabels: (projectId: number) =>
    http.get(`free-canvas/projects/${projectId}/labels`, { baseURL: '/api/v2' }).then((r) => r.data),
  createLabel: (projectId: number, body: { name: string; color?: string }) =>
    http.post(`free-canvas/projects/${projectId}/labels`, body, { baseURL: '/api/v2' }).then((r) => r.data),
  deleteLabel: (projectId: number, labelId: number) =>
    http.delete(`free-canvas/projects/${projectId}/labels/${labelId}`, { baseURL: '/api/v2' }).then((r) => r.data),
}

export type TimelineAspectRatio = '16:9' | '9:16' | '1:1' | 'source'
export type TimelineResolutionPreset = '720p' | '1080p' | 'source'
export type TimelineFitMode = 'cover' | 'contain'
export type TimelineTransitionType = 'none' | 'crossfade' | 'fade_black' | 'slide_left' | 'slide_right'
export type TimelineKenBurnsPreset = 'zoom_in' | 'zoom_out' | 'pan_left' | 'pan_right'
export type TimelineColorPreset = 'none' | 'warm' | 'cool' | 'vintage' | 'bw'

export interface TimelineTransition {
  type: TimelineTransitionType
  duration_ms: number
}

export interface TimelineKenBurns {
  enabled: boolean
  preset: TimelineKenBurnsPreset
  intensity: number
}

export interface TimelineColor {
  preset: TimelineColorPreset
  brightness: number
  contrast: number
  saturation: number
}

export interface TimelineSubtitleStyle {
  font_size: number
  color: string
  stroke_color: string
  stroke_width: number
  bg_opacity: number
  y_percent: number
}

export interface TimelineSubtitleClip {
  id: string
  text: string
  start_ms: number
  end_ms: number
  style: TimelineSubtitleStyle
}

export type TimelineOverlayKind = 'sticker' | 'text' | 'mosaic'
export type TimelineMosaicMode = 'pixelate' | 'blur'

export interface TimelineOverlayClip {
  id: string
  kind: TimelineOverlayKind
  title?: string
  start_ms: number
  end_ms: number
  x: number
  y: number
  w: number
  h: number
  opacity?: number
  resource_id?: number | null
  text?: string
  font_size?: number
  color?: string
  stroke_color?: string
  stroke_width?: number
  bg_color?: string
  bg_opacity?: number
  mosaic_mode?: TimelineMosaicMode
  intensity?: number
}

export interface TimelineVideoClip {
  id: string
  media_type: 'video' | 'image'
  resource_id: number
  source_node_id?: number | null
  title?: string
  // video fields
  source_duration_ms?: number | null
  trim_start_ms?: number
  trim_end_ms?: number | null
  speed?: number
  reverse?: boolean
  freeze_frame_ms?: number | null
  // image fields
  duration_ms?: number
  ken_burns?: TimelineKenBurns
  // common fields
  volume?: number
  muted?: boolean
  fit_mode?: 'inherit' | TimelineFitMode
  transition_out?: TimelineTransition
  color?: TimelineColor
  [key: string]: any
}

export interface TimelineAudioClip {
  id: string
  resource_id: number
  source_node_id?: number | null
  title?: string
  start_ms: number
  trim_start_ms?: number
  trim_end_ms?: number | null
  source_duration_ms?: number | null
  volume?: number
  fade_in_ms?: number
  fade_out_ms?: number
  [key: string]: any
}

export interface TimelineAudioTrack {
  id: string
  name: string
  role: 'bgm' | 'voice' | 'sfx'
  muted: boolean
  volume: number
  clips: TimelineAudioClip[]
}

export interface TimelineJson {
  schema_version: number
  canvas: {
    fit_mode: TimelineFitMode
    background_color: string
    [key: string]: any
  }
  video_clips: TimelineVideoClip[]
  audio_tracks: TimelineAudioTrack[]
  subtitle_clips: TimelineSubtitleClip[]
  overlay_clips?: TimelineOverlayClip[]
  [key: string]: any
}

export interface FreeCanvasTimeline {
  id: number
  board_id: number
  title: string
  is_default: boolean
  aspect_ratio: TimelineAspectRatio
  fps: 24 | 30
  resolution_preset: TimelineResolutionPreset
  timeline: TimelineJson
  duration_ms: number
  lock_version: number
  created_at: string | null
  updated_at: string | null
}

export interface FreeCanvasTimelineRender {
  id: number
  timeline_id: number
  board_id: number
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
  progress: number
  export_options: {
    resolution_preset?: TimelineResolutionPreset
    fps?: 24 | 30
    aspect_ratio?: TimelineAspectRatio
    write_back_canvas?: boolean
    title?: string
  }
  output_resource_id: number | null
  error_message: string | null
  created_at: string | null
  started_at: string | null
  finished_at: string | null
}

export const freeCanvasTimelineApi = {
  list: (boardId: number) =>
    http.get(`free-canvas/boards/${boardId}/timelines`, { baseURL: '/api/v2' }).then((r) => r.data as FreeCanvasTimeline[]),
  create: (
    boardId: number,
    body: { title?: string; duplicate_from_id?: number | null; aspect_ratio?: TimelineAspectRatio; timeline?: Partial<TimelineJson> },
  ) => http.post(`free-canvas/boards/${boardId}/timelines`, body, { baseURL: '/api/v2' }).then((r) => r.data as FreeCanvasTimeline),
  get: (boardId: number, timelineId: number) =>
    http.get(`free-canvas/boards/${boardId}/timelines/${timelineId}`, { baseURL: '/api/v2' }).then((r) => r.data as FreeCanvasTimeline),
  patch: (
    boardId: number,
    timelineId: number,
    body: {
      lock_version?: number
      title?: string
      aspect_ratio?: TimelineAspectRatio
      fps?: 24 | 30
      resolution_preset?: TimelineResolutionPreset
      timeline?: TimelineJson
      is_default?: boolean
    },
  ) => http.patch(`free-canvas/boards/${boardId}/timelines/${timelineId}`, body, { baseURL: '/api/v2' }).then((r) => r.data as FreeCanvasTimeline),
  remove: (boardId: number, timelineId: number) =>
    http.delete(`free-canvas/boards/${boardId}/timelines/${timelineId}`, { baseURL: '/api/v2' }),
  startRender: (
    boardId: number,
    timelineId: number,
    body: {
      lock_version?: number
      resolution_preset?: TimelineResolutionPreset
      fps?: 24 | 30
      write_back_canvas?: boolean
    },
  ) =>
    http
      .post(`free-canvas/boards/${boardId}/timelines/${timelineId}/render`, body, { baseURL: '/api/v2' })
      .then((r) => r.data as FreeCanvasTimelineRender),
  listRenders: (boardId: number, timelineId: number) =>
    http
      .get(`free-canvas/boards/${boardId}/timelines/${timelineId}/renders`, { baseURL: '/api/v2' })
      .then((r) => r.data as FreeCanvasTimelineRender[]),
  getRender: (renderId: number) =>
    http.get(`free-canvas/renders/${renderId}`, { baseURL: '/api/v2' }).then((r) => r.data as FreeCanvasTimelineRender),
  cancelRender: (renderId: number) =>
    http.post(`free-canvas/renders/${renderId}/cancel`, {}, { baseURL: '/api/v2' }).then((r) => r.data as FreeCanvasTimelineRender),
  importSubtitles: (
    boardId: number,
    timelineId: number,
    body: {
      text?: string
      source?: 'text' | 'episode'
      start_ms?: number
      end_ms?: number | null
      replace_existing?: boolean
      style?: Partial<TimelineSubtitleStyle>
    },
  ) =>
    http
      .post(`free-canvas/boards/${boardId}/timelines/${timelineId}/import-subtitles`, body, { baseURL: '/api/v2' })
      .then((r) => r.data as { created: TimelineSubtitleClip[]; timeline: FreeCanvasTimeline }),
}

export const resourceApi = {
  list: (params?: any) => http.get('/resources', { params }).then((r) => r.data),
  listPage: (params?: any) =>
    http.get('/resources', { params }).then((r) => {
      const items = (r.data || []) as any[]
      const rawTotal = r.headers?.['x-total-count']
      const parsed = rawTotal !== undefined ? Number(rawTotal) : Number.NaN
      const offset = Math.max(0, Number(params?.offset || 0))
      const limit = Math.max(1, Number(params?.limit || 50))
      const total = Number.isFinite(parsed)
        ? (items.length > 0 ? Math.max(parsed, offset + items.length) : Math.max(0, parsed))
        : offset + items.length + (items.length >= limit ? 1 : 0)
      return { items, total }
    }),
  storageSummary: () => http.get('/resources/storage-summary').then((r) => r.data as {
    total_bytes: number
    active_bytes: number
    recycle_bin_bytes: number
    total_count: number
    active_count: number
    recycle_bin_count: number
  }),
  upload: (file: File, media_type = 'image', direction = 'input') => {
    const fd = new FormData()
    fd.append('file', file)
    return http
      .post('/resources', fd, {
        params: { media_type, direction },
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data)
  },
  thumbUrl: (id: number) => `/api/v1/resources/${id}/thumb?v=2-hd`,
  /** 列表网格小图（384px，体积 ~1/5）：任务列表/素材库批量加载用 */
  gridThumbUrl: (id: number) => `/api/v1/resources/${id}/grid`,
  fileUrl: (id: number) => `/api/v1/resources/${id}/file`,
  /** 流式媒体直链（附带 token，供 <video>/<audio> 原生 HTTP Range 206 边下边播） */
  streamUrl: (id: number) => {
    const token = getAccessToken()
    return token ? `/api/v1/resources/${id}/file?token=${encodeURIComponent(token)}` : `/api/v1/resources/${id}/file`
  },
  /** 认证媒体 URL（fetch 生成 blob 用）；thumb 同理需要 token 的场景 */
  fileFetchUrl: (id: number) => `/api/v1/resources/${id}/file`,
  generationInfo: (id: number) => http.get(`/resources/${id}/generation-info`).then((r) => r.data),
  get: (id: number) => http.get(`/resources/${id}`).then((r) => r.data),
  recycle: () => http.get('/resources/recycle/list').then((r) => r.data),
  restore: (id: number) => http.post(`/resources/${id}/restore`).then((r) => r.data),
  extractFrames: (id: number, params: { timestamps?: string; interval?: number }) =>
    http.post(`/resources/${id}/frames`, null, { params }).then((r) => r.data),
  delete: (id: number) => http.delete(`/resources/${id}`),
  move: (id: number, folder_id: number | null) => http.post(`/resources/${id}/move`, { folder_id }).then((r) => r.data),
  batchMove: (resource_ids: number[], folder_id: number | null) =>
    http.post('/resources/batch-move', { resource_ids, folder_id }).then((r) => r.data),
  batchDelete: (resource_ids: number[]) =>
    http.post('/resources/batch-delete', { resource_ids }).then((r) => r.data),
  batchCrop: (resource_ids: number[], aspect_ratio: string) =>
    http.post('/resources/batch-crop', { resource_ids, aspect_ratio }).then((r) => r.data as {
      created: Array<{ id: number; filename: string }>
      failed: Array<{ resource_id: number; reason: string }>
    }),
  batchResize: (payload: {
    resource_ids: number[]
    mode: 'scale' | 'width' | 'height' | 'max_edge' | 'exact'
    scale_percent?: number
    width?: number
    height?: number
    max_edge?: number
  }) =>
    http.post('/resources/batch-resize', payload).then((r) => r.data as {
      created: Array<{ id: number; filename: string; width?: number | null; height?: number | null }>
      failed: Array<{ resource_id: number; reason: string }>
    }),
  batchResizeAsync: (payload: {
    resource_ids: number[]
    mode: 'scale' | 'width' | 'height' | 'max_edge' | 'exact'
    scale_percent?: number
    width?: number
    height?: number
    max_edge?: number
  }) =>
    http.post('/resources/batch-resize-async', payload).then((r) => r.data as {
      job_id: string
      status: 'queued' | 'running' | 'completed' | 'failed'
      mode: string
      total: number
      processed: number
      progress: number
      error?: string | null
      created: Array<{ id: number; filename: string; width?: number | null; height?: number | null }>
      failed: Array<{ resource_id: number; reason: string }>
    }),
  getBatchResizeJob: (jobId: string) =>
    http.get(`/resources/batch-resize-jobs/${jobId}`).then((r) => r.data as {
      job_id: string
      status: 'queued' | 'running' | 'completed' | 'failed'
      mode: string
      total: number
      processed: number
      progress: number
      error?: string | null
      created: Array<{ id: number; filename: string; width?: number | null; height?: number | null }>
      failed: Array<{ resource_id: number; reason: string }>
    }),
  batchPurge: (resource_ids: number[], force = false) =>
    http.post('/resources/batch-purge', { resource_ids, force }).then((r) => r.data as {
      deleted: number
      restored: Array<{ resource_id: number; reason: string }>
      failed: Array<{ resource_id: number; reason: string }>
    }),
  scanMissing: () =>
    http.get('/resources/missing/scan', { params: { page: 1, page_size: 5 } }).then((r) => r.data as {
      total: number
      items: Array<{ id: number; media_type: string; direction: string; title: string | null; in_take: boolean }>
    }),
  purgeMissing: () =>
    http.post('/resources/missing/purge', { confirm: true }).then((r) => r.data as {
      removed: number
      archived: number
      detached_task_links: number
    }),
  trimVideo: (id: number, start: number, end: number) =>
    http.post(`/resources/${id}/trim`, { start, end }).then((r) => r.data),
  mergeVideos: (resource_ids: number[]) =>
    http.post('/resources/merge', { resource_ids }).then((r) => r.data),
}

export const resourceFolderApi = {
  tree: () => http.get('/resource-folders/tree').then((r) => r.data),
  create: (body: any) => http.post('/resource-folders', body).then((r) => r.data),
  patch: (id: number, body: any) => http.patch(`/resource-folders/${id}`, body).then((r) => r.data),
  delete: (id: number) => http.delete(`/resource-folders/${id}`).then((r) => r.data),
}

export const promptApi = {
  listCategories: () => http.get('/prompt-categories').then((r) => r.data),
  createCategory: (name: string) => http.post('/prompt-categories', { name }).then((r) => r.data),
  list: (params?: any) => http.get('/prompts', { params }).then((r) => r.data),
  create: (body: any) => http.post('/prompts', body).then((r) => r.data),
  patch: (id: number, body: any) => http.patch(`/prompts/${id}`, body).then((r) => r.data),
  remove: (id: number) => http.delete(`/prompts/${id}`),
}

export const databaseApi = {
  listBackups: () => http.get('/database/backups').then((r) => r.data),
  exportDatabase: () => http.post('/database/export', undefined, { responseType: 'blob', timeout: 1800000 }),
  importDatabase: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return http.post('/database/import', fd, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 1800000 })
      .then((r) => r.data)
  },
}

export const settingsApi = {  list: () => http.get('/settings').then((r) => r.data),
  patch: (body: any) => http.patch('/settings', body).then((r) => r.data),
  getSelectOptions: () => http.get('/settings/select-options').then((r) => r.data),
  createSelectOptionProject: (label: string, value_type: 'string' | 'number') =>
    http.post('/settings/select-options', { label, value_type }).then((r) => r.data),
  saveSelectOptions: (key: string, options: any[], default_value: any) =>
    http.put(`/settings/select-options/${key}`, { options, default_value }).then((r) => r.data),
  deleteSelectOptionProject: (key: string) => http.delete(`/settings/select-options/${key}`),
}

export const userApi = {
  list: () => http.get('/users').then((r) => r.data),
  create: (body: any) => http.post('/users', body).then((r) => r.data),
  patch: (id: number, body: any) => http.patch(`/users/${id}`, body).then((r) => r.data),
}

export const auditApi = {
  list: (params?: any) => http.get('/audit-logs', { params: { limit: 200, ...params } }).then((r) => r.data),
}

export type GlobalAssetKind = 'character' | 'scene' | 'prop'

export interface GlobalAssetVariant {
  id: number
  asset_id: number
  name: string
  prompt_snippet: string
  primary_resource_id: number | null
  reference_resource_ids: number[]
  version: number
  is_default: boolean
  sort_order: number
  created_by: number | null
  updated_by: number | null
  created_at: string | null
  updated_at: string | null
}

export interface GlobalAssetVersion {
  id: number
  asset_id: number
  variant_id: number | null
  version_no: number
  resource_id: number | null
  source_task_id: number | null
  purpose: string
  prompt: string
  generation_snapshot: Record<string, any>
  is_current: boolean
  created_by: number | null
  created_at: string | null
}

export interface GlobalAssetItem {
  id: number
  kind: GlobalAssetKind
  name: string
  aliases: string[]
  tags: string[]
  prompt_snippet: string
  negative_prompt: string
  extra_meta: Record<string, any>
  primary_resource_id: number | null
  reference_resource_ids: number[]
  version: number
  created_by: number | null
  updated_by: number | null
  legacy_source: Record<string, any> | null
  variants: GlobalAssetVariant[]
  versions?: GlobalAssetVersion[]
  created_at: string | null
  updated_at: string | null
}

export interface GlobalAssetListResult {
  items: GlobalAssetItem[]
  total: number
  all_tags: string[]
}

export interface GlobalAssetSummaryEntry {
  id: number
  kind?: GlobalAssetKind
  name?: string
  version?: number
  primary_resource_id?: number | null
  prompt_snippet?: string
  deleted: boolean
  variants?: Record<string, {
    id: number
    name: string
    version: number
    primary_resource_id: number | null
    deleted: boolean
  }>
}

export const globalAssetApi = {
  list: (params?: { kind?: string; q?: string; tag?: string }) =>
    http.get('global-assets', { baseURL: '/api/v2', params }).then((r) => r.data) as Promise<GlobalAssetListResult>,
  summaryBatch: (ids: number[]) =>
    http.get('global-assets/summary-batch', { baseURL: '/api/v2', params: { ids: ids.join(',') } }).then((r) => r.data) as Promise<{
      items: Record<string, GlobalAssetSummaryEntry>
    }>,
  get: (assetId: number) =>
    http.get(`global-assets/${assetId}`, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetItem>,
  create: (body: {
    kind: GlobalAssetKind
    name: string
    aliases?: string[]
    tags?: string[]
    prompt_snippet?: string
    negative_prompt?: string
    extra_meta?: Record<string, any>
    primary_resource_id?: number | null
    reference_resource_ids?: number[]
  }) =>
    http.post('global-assets', body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetItem>,
  update: (assetId: number, body: Record<string, any>) =>
    http.patch(`global-assets/${assetId}`, body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetItem>,
  remove: (assetId: number) =>
    http.delete(`global-assets/${assetId}`, { baseURL: '/api/v2' }).then((r) => r.data),
  createVariant: (assetId: number, body: {
    name: string
    prompt_snippet?: string
    primary_resource_id?: number | null
    reference_resource_ids?: number[]
    is_default?: boolean
  }) =>
    http.post(`global-assets/${assetId}/variants`, body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetVariant>,
  updateVariant: (assetId: number, variantId: number, body: Record<string, any>) =>
    http.patch(`global-assets/${assetId}/variants/${variantId}`, body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetVariant>,
  removeVariant: (assetId: number, variantId: number) =>
    http.delete(`global-assets/${assetId}/variants/${variantId}`, { baseURL: '/api/v2' }).then((r) => r.data),
  addVersion: (assetId: number, body: {
    resource_id: number
    variant_id?: number | null
    source_task_id?: number | null
    purpose?: string
    prompt?: string
    generation_snapshot?: Record<string, any>
    adopt?: boolean
  }) =>
    http.post(`global-assets/${assetId}/versions`, body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetItem>,
  adoptVersion: (assetId: number, versionId: number) =>
    http.post(`global-assets/${assetId}/versions/${versionId}/adopt`, {}, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetItem>,
  captureFromResource: (body: {
    resource_id: number
    mode: 'new_asset' | 'add_variant' | 'append_reference' | 'replace_primary'
    kind?: GlobalAssetKind
    name?: string
    prompt_snippet?: string
    tags?: string[]
    target_asset_id?: number | null
    variant_name?: string
  }) =>
    http.post('global-assets/from-resource', body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<GlobalAssetItem>,
  getTemplates: () =>
    http.get('global-assets/templates', { baseURL: '/api/v2' }).then((r) => r.data) as Promise<{
      character_turnaround: string
      character_portrait: string
      scene_concept: string
      prop_concept: string
    }>,
  saveTemplates: (body: Partial<Record<'character_turnaround' | 'character_portrait' | 'scene_concept' | 'prop_concept', string>>) =>
    http.put('global-assets/templates', body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<Record<string, string>>,
  legacyDramaPreview: () =>
    http.get('global-assets/legacy-drama-preview', { baseURL: '/api/v2' }).then((r) => r.data) as Promise<{
      projects: Array<{
        project_id: number
        project_name: string
        characters: Array<{ id: number; name: string; summary: string; primary_resource_id: number | null; variant_count: number; already_imported: boolean }>
        locations: Array<{ id: number; name: string; summary: string; primary_resource_id: number | null; already_imported: boolean }>
        props: Array<{ id: number; name: string; summary: string; primary_resource_id: number | null; already_imported: boolean }>
      }>
    }>,
  importLegacyDrama: (body: { character_ids: number[]; location_ids: number[]; prop_ids: number[] }) =>
    http.post('global-assets/import-legacy-drama', body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<{
      imported_count: number
      skipped_count: number
      items: GlobalAssetItem[]
    }>,
}

export interface UpgradeConfig {
  backend_repo: string
  frontend_repo: string
  github_repo: string
  registry_mirror: string
  auto_check_enabled: boolean
}

export interface UpgradeReleaseItem {
  version: string
  tag: string
  is_current: boolean
  is_newer: boolean
  published_at: string | null
  title: string
  notes: string
  url: string | null
  backend_digest?: string | null
  frontend_digest?: string | null
}

export interface UpgradeSummary {
  current_version: string
  latest_version: string
  has_update: boolean
  auto_check_enabled: boolean
  updater_available: boolean
  in_progress: boolean
  phase: string
}

export interface UpgradeReleasesResult {
  current_version: string
  latest_version: string
  has_update: boolean
  has_latest_tag: boolean
  latest_tag_updated_at: string | null
  latest_notes: string
  releases: UpgradeReleaseItem[]
  github_reachable: boolean
  hub_error: string | null
  checked_at: string
  updater_available: boolean
  cli_guide: string
  config: UpgradeConfig
}

export interface UpgradePreflight {
  busy_tasks: number
  busy_renders: number
  total_busy: number
  can_upgrade_cleanly: boolean
  warning: string | null
}

export interface UpgradeState {
  phase: string
  in_progress: boolean
  target_version: string | null
  previous_version: string | null
  previous_backend_image: string | null
  previous_frontend_image: string | null
  target_backend_image?: string | null
  target_frontend_image?: string | null
  backup_file: string | null
  logs: string[]
  error: string | null
  started_at?: string | null
  finished_at?: string | null
  updated_at?: string | null
}

export interface UpgradeStatusResult {
  current_version: string
  updater_available: boolean
  can_rollback: boolean
  cli_guide: string
  state: UpgradeState
}

export const systemUpgradeApi = {
  summary: () =>
    http.get('system/upgrade/summary', { baseURL: '/api/v2' }).then((r) => r.data) as Promise<UpgradeSummary>,
  releases: (refresh = false) =>
    http
      .get('system/upgrade/releases', { baseURL: '/api/v2', params: { refresh } })
      .then((r) => r.data) as Promise<UpgradeReleasesResult>,
  preflight: () =>
    http.get('system/upgrade/preflight', { baseURL: '/api/v2' }).then((r) => r.data) as Promise<UpgradePreflight>,
  status: () =>
    http.get('system/upgrade/status', { baseURL: '/api/v2' }).then((r) => r.data) as Promise<UpgradeStatusResult>,
  start: (body: { target_version: string; force_when_busy?: boolean }) =>
    http.post('system/upgrade/start', body, { baseURL: '/api/v2' }).then((r) => r.data),
  rollback: () =>
    http.post('system/upgrade/rollback', {}, { baseURL: '/api/v2' }).then((r) => r.data),
  saveConfig: (body: Partial<UpgradeConfig>) =>
    http.patch('system/upgrade/config', body, { baseURL: '/api/v2' }).then((r) => r.data) as Promise<UpgradeConfig>,
}
