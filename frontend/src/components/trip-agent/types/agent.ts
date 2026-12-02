export type ServerEventType =
  | 'history'
  | 'turn_started'
  | 'agent_stage'
  | 'token'
  | 'tool_call'
  | 'tool_result'
  | 'proposal'
  | 'trip_updated'
  | 'checkpoints'
  | 'warning'
  | 'error'
  | 'turn_done';

export type ClientMessageType =
  | 'user_message'
  | 'approve'
  | 'reject'
  | 'cancel'
  | 'undo'
  | 'clear'
  | 'list_checkpoints'
  | 'rewind';

export type PhotoMode = 'ocr' | 'vision';

export interface AgentAttachmentChoice {
  mode: PhotoMode;
  provider?: string;
  model?: string;
  destinationId?: string;
}

export interface AgentChangeSet {
  revision?: number;
  undo_token?: string;
  changes?: Array<{ day?: number; stop_id?: string; kind?: string }>;
  [key: string]: unknown;
}

export interface RawAgentToolPoi {
  poi_id?: string;
  id?: string;
  osm_id?: string;
  name?: string;
  category?: string;
  type?: string;
  lat?: number;
  lng?: number;
  latitude?: number;
  longitude?: number;
  coordinates?: { lat?: number; lng?: number };
  price?: number;
  cost_eur?: number;
  duration_mins?: number;
  score?: number;
  rating?: number | null;
  stars?: number | null;
  photo_url?: string | null;
  image?: string | null;
  photos?: Array<{ url?: string }>;
  description?: string | null;
  display_name?: string | null;
  address?: string | null;
  neighborhood?: string | null;
  city?: string | null;
  opening_hours?: string | null;
  [key: string]: unknown;
}

export interface AgentToolData {
  pois?: RawAgentToolPoi[];
  places?: RawAgentToolPoi[];
  nearby?: RawAgentToolPoi[];
  suggestions?: RawAgentToolPoi[];
  results?: RawAgentToolPoi[];
  items?: RawAgentToolPoi[];
  city?: string;
  [key: string]: unknown;
}

export interface AgentHistoryMessage {
  role: 'user' | 'assistant';
  content: string;
  timestamp: number;
}

export interface AgentServerEvent {
  event: ServerEventType;
  turn_id?: string;
  timestamp?: number;
  token?: string;
  messages?: AgentHistoryMessage[];
  call_id?: string;
  tool?: string;
  args?: Record<string, unknown>;
  ok?: boolean;
  summary?: string;
  change_set?: AgentChangeSet;
  data?: AgentToolData;
  proposal_id?: string;
  diff?: Record<string, unknown>;
  expires_in_seconds?: number;
  revision?: number;
  undo_token?: string;
  affected_days?: number[];
  changed_stop_ids?: string[];
  message?: string;
  code?: string;
  final_text?: string;
  tools_called?: string[];
  specialist?: string;
  stage_summary?: string;
  checkpoints?: Array<{
    checkpoint_id?: string;
    created_at?: string | null;
    user_message?: string;
    last_revision?: number | null;
    active_specialist?: string | null;
    tools_called?: string[];
  }>;
}

export interface AgentClientMessage {
  type: ClientMessageType;
  message?: string;
  attachment_ids?: string[];
  attachment_mode?: PhotoMode;
  vision_provider?: string;
  vision_model?: string;
  vision_destination_id?: string;
  proposal_id?: string;
  ui_context?: WorkspaceContextData;
  undo_token?: string;
  revision?: number;
  mode?: 'concierge' | 'fast';
  checkpoint_id?: string;
}

export interface ToolCallItem {
  call_id: string;
  tool: string;
  args?: Record<string, unknown>;
  summary?: string;
  status: 'running' | 'done' | 'error';
  change_set?: AgentChangeSet;
  data?: AgentToolData;
  error?: string;
}

export interface ProposalItem {
  proposal_id: string;
  tool: string;
  summary: string;
  diff?: Record<string, unknown>;
  expires_in_seconds?: number;
  created_at: number;
}

export type AgentErrorCategory =
  | 'access_denied'
  | 'rate_limit'
  | 'auth_failure'
  | 'context_overflow'
  | 'connection_error'
  | 'vision'
  | 'internal';

export interface AgentErrorInfo {
  category: AgentErrorCategory;
  title: string;
  description: string;
  statusCode?: number;
  modelName?: string;
  code?: string;
  rawMessage?: string;
  suggestedFix?: string;
  canRetry?: boolean;
  canSwitchModel?: boolean;
}

export interface AgentChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: number;
  toolCalls?: ToolCallItem[];
  proposal?: ProposalItem;
  isStreaming?: boolean;
  error?: AgentErrorInfo;
}

export interface WorkspaceContextData {
  active_tab?: string;
  selected_day?: number | 'all';
  selected_stop_id?: string;
  destination?: string;
  location?: {
    lat: number;
    lng: number;
    accuracy?: number;
  };
  bounds?: {
    north?: number;
    south?: number;
    east?: number;
    west?: number;
  };
}
