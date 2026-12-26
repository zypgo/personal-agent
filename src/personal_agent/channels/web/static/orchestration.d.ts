/**
 * V4 UI boundaries. Worker credentials are one-time mutation responses, never cached.
 *
 * V4 界面边界。工作者凭据是一次性的变更响应，绝不缓存。
 */
export type AgentKind = "grok" | "muse" | "personal_agent" | "codex" | "cursor";
export type WakeMode = "manual" | "grok_routine" | "native_schedule" | "verified_hook";
export interface Agent {
  id: string; name: string; kind: AgentKind; owner_id: string; generation?: number; allowed_actor_ids: string[];
  shared_environment: boolean; capabilities: string[]; availability: "unknown" | "online" | "offline";
  secret_env: Record<string,string>; wake_mode: WakeMode; state?: "active" | "revoked"; last_seen_at?: number | null; revoked_at?: number | null;
}
export interface Connection {
  base_url?: string; space_id?: string; agent_id?: string; worker_url?: string; mcp_url?: string; openapi_url?: string;
  bridge_url?: string; openapi_download_path?: string; instructions?: string;
}
export interface AgentCreated { agent: Agent; worker_token: string; connection: Connection; }
export interface Artifact { id?: string; artifact_id?: string; name?: string; filename?: string; size?: number; sha256?: string; download_url?: string; }
export interface Result { text: string; artifacts: Artifact[]; outcome?: string; }
export interface Attempt {
  id: string; state: string; result?: Result | null; progress_text?: string; result_eligible?: boolean;
  attempt_id?: string; step_id?: string; task_id?: string; agent_id?: string; generation?: number; agent_generation?: number;
  result_received_at?: number | null; stopped_at?: number | null; stopped_by?: string | null; stop_note?: string | null;
}
export type DeliveryStage = "awaiting_approval" | "unclaimed" | "running" | "waiting_input" | "awaiting_acceptance"
  | "execution_risk" | "approval_timeout" | "claim_timeout" | "execution_timeout" | "acceptance_timeout"
  | "succeeded" | "failed" | "cancelled" | "revoked" | "rejected";
export interface Evidence {
  step_id: string; attempt_id: string; received_at: number | null;
  outcome: string; artifact_count: number; late: boolean | null;
}
export interface Delivery {
  stage: DeliveryStage; needs_you: boolean; step_id: string | null; evidence: Evidence[];
  next_action: "approve" | "answer" | "review_result" | "verify_execution" | "verify_wake"
    | "view_evidence" | "view_timeline" | "wait" | "none";
}
export interface Step {
  id: string; agent_id: string; prompt: string; depends_on: string[]; acceptance: string; required: boolean; state: string;
  current_attempt?: string | Attempt | null; attempt?: Attempt | null; attempts?: Attempt[]; result?: Result | null;
  generation?: number; agent_generation?: number; delivery_stage?: DeliveryStage | "blocked" | "skipped" | "accepted";
  can_confirm_stopped?: boolean; can_record_stop?: boolean; can_accept?: boolean; can_reject?: boolean;
  agent_name?: string; agent_kind?: AgentKind; agent_owner_id?: string; agent_wake_mode?: WakeMode | null; shared_environment?: boolean;
}
export interface Question { id: string; step_id: string; attempt_id: string; text: string; choices: string[]; can_answer?: boolean; state: "open" | "answered" | "closed"; answer?: string; }
export interface Wake { id: string; wake_id?: string; agent_id: string; step_id: string; state: string; claimed_at?: number | null; can_confirm_stopped?: boolean; }
/**
 * Where a task stands as a thread. `need` is what the owner has to do for it to move on, if anything.
 *
 * 一个任务作为线索，处在什么位置。`need` 是主人要做什么，它才能往下走，如果有的话。
 */
export type ThreadPhase = "needs_you" | "running" | "done" | "closed" | "archived";
export interface Thread {
  phase: ThreadPhase; label: string; need: "approve" | "answer" | "accept" | "check" | null;
  archived: boolean; snoozed_until: number | null; note: string | null;
}
export interface Task {
  id: string; title: string; actor_id: string; request_id?: string; space_id?: string; visibility: "private" | "space"; revision: number; plan_hash: string;
  state: string; steps: Step[]; questions: Question[]; created_at: number; updated_at: number;
  can_manage?: boolean; can_approve?: boolean; can_accept?: boolean;
  wakes?: Wake[]; thread?: Thread; delivery?: Delivery; swarm?: Swarm; deadline_at?: number; desired_state?: string;
}
export type TaskSummary = Omit<Task,"steps" | "questions"> & {
  steps: (Omit<Step,"prompt" | "acceptance" | "result" | "attempt"> & {
    progress_text?: string; attempt?: Omit<Attempt,"result" | "stop_note"> | null;
  })[];
  questions: Omit<Question,"text" | "answer" | "choices">[];
};
export type MemberRole = "general" | "research" | "synthesis" | "verify" | "review" | "coding";
export interface SeatChoice { id: string; role: MemberRole | "draft"; agent_id: string; }
export interface SwarmSeat {
  id: string; agent_id: string; agent_name: string; role: MemberRole; pinned: boolean;
  stage: Step["delivery_stage"]; next_action: Delivery["next_action"]; question_ids: string[];
  waiting_for: "approval" | "claim" | "execution" | "answer" | "acceptance" | "dependencies" | "verification" | "availability" | null;
}
export interface Swarm {
  phase: "awaiting_approval" | "parallel" | "synthesis" | "blocked" | "succeeded" | "failed" | "cancelled" | "expired" | "revoked";
  members: SwarmSeat[]; synthesis: SwarmSeat | null;
  running_step_ids: string[]; received_step_ids: string[]; accepted_step_ids: string[]; blocking_step_ids: string[];
  synthesis_unlocked: boolean; synthesis_ready: boolean;
  blocked_reason: "approval_required" | "waiting_results" | "waiting_acceptance" | "agent_busy" | "incomplete_plan" | "member_failed" | "execution_risk" | "cancel_requested" | "expired" | "revoked" | null;
}
export type Workflow = "single" | "swarm" | "research_synthesis_verify" | "research_synthesis_review" | "independent_review";
export type CostTier = "included" | "low" | "standard" | "high";
export interface PreviewPolicy {
  task_kind: Workflow; seats?: SeatChoice[]; max_cost: CostTier | "any"; require_recent: boolean; visibility: "private" | "space";
}
export interface Assignment {
  id: string; role: string; pinned?: boolean; agent_id: string; agent_generation: number; agent_name: string; agent_kind: AgentKind;
  cost: CostTier | "unknown"; contact: "recent" | "unknown" | "stale" | "offline"; wake_mode: WakeMode;
  depends_on: string[]; shared_environment: boolean; fit: string; warnings: string[]; fallback_reasons: string[];
}
export interface RoutingPreview extends PreviewPolicy {
  steps: Assignment[]; preview_id: string | null; as_of: number; requires_human_approval: true;
  reasons: string[]; blocked_steps: Record<string,string[]>;
}
export interface TaskCreate {
  routing?: PreviewPolicy & { preview_id: string };
  client_request_id: string; title: string; visibility: "private" | "space"; timeout_s: number;
  steps: Pick<Step,"id" | "agent_id" | "prompt" | "depends_on" | "acceptance" | "required">[];
}
export interface PlanApproval { revision: number; plan_hash: string; }
export interface ResultAcceptance extends PlanApproval { step_id: string; attempt_id: string; }
