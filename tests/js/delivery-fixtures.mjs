// Synthetic V4 views. A reported success and the decision to accept it are separate facts.
// 合成的 V4 任务视图。执行端报告成功和用户验收通过是两件事。
export function deliveryTask(stage = "acceptance_timeout", options = {}) {
  const id = options.id || stage;
  const [state, stepState, next, needs] = {
    awaiting_approval: ["planned", "planned", "approve", true],
    unclaimed: ["queued", "queued", "wait", false],
    running: ["running", "running", "wait", false],
    waiting_input: ["waiting_input", "waiting_input", "answer", true],
    awaiting_acceptance: ["awaiting_acceptance", "result_reported", "review_result", true],
    execution_risk: ["uncertain", "uncertain", "verify_execution", true],
    approval_timeout: ["expired", "expired", "view_timeline", false],
    claim_timeout: ["expired", "expired", "view_timeline", false],
    execution_timeout: ["uncertain", "uncertain", "verify_execution", true],
    acceptance_timeout: ["expired", "expired", "view_evidence", false],
    succeeded: ["succeeded", "accepted", "view_evidence", false],
    revoked: ["revoked", "revoked", "view_evidence", false],
  }[stage];
  const hasAttempt = !["unclaimed", "claim_timeout", "approval_timeout", "awaiting_approval"].includes(stage);
  const hasResult = ["awaiting_acceptance", "acceptance_timeout", "succeeded", "revoked"].includes(stage);
  const review = stage === "awaiting_acceptance";
  const attempt = !hasAttempt ? null : {
    id: `run-${id}`, task_id: id, step_id: "s1", agent_id: "muse-a", generation: 2, agent_generation: 3,
    state: stage === "acceptance_timeout" ? "result_reported" : stepState,
    result_eligible: review || stage === "succeeded", result_received_at: hasResult ? 100 : null,
    result: hasResult ? { text: "已按来源整理样本，附上核对表。", outcome: "succeeded", artifacts: [{ id: "sample-report", name: "核对表.csv" }] } : null,
    stopped_at: null, stopped_by: null, stop_note: null,
  };
  const step = {
    id: "s1", agent_id: "muse-a", agent_name: "Muse", agent_kind: "muse", agent_owner_id: "alice",
    prompt: "按来源整理样本", acceptance: "逐项注明出处", required: true, depends_on: [],
    state: stepState, delivery_stage: stage === "succeeded" ? "accepted" : stage,
    generation: attempt?.generation || 0, agent_generation: 3, current_attempt: attempt?.id || null, attempt,
    can_accept: review, can_reject: review, can_confirm_stopped: next === "verify_execution",
    can_record_stop: stage === "succeeded",
  };
  const evidence = hasResult ? [{ step_id: step.id, attempt_id: attempt.id, outcome: "succeeded", received_at: 100, artifact_count: 1, late: false }] : [];
  const questions = stage !== "waiting_input" ? [] : [{ id: "qa", step_id: step.id, attempt_id: attempt.id, text: "需要核对哪一组样本？", state: "open", can_answer: true, choices: [] }];
  return {
    id, state, title: "整理样本", actor_id: "alice", visibility: "private", revision: 3, plan_hash: "demo-plan",
    desired_state: ["expired", "uncertain", "revoked"].includes(state) ? "cancel" : "run",
    steps: [step], questions, wakes: [], created_at: 20, updated_at: 110,
    can_manage: true, can_approve: next === "approve", can_accept: review,
    thread: { phase: "running", label: "旧状态", archived: false, need: null },
    delivery: { stage, needs_you: needs, next_action: next, step_id: next === "approve" ? null : "s1", evidence },
    ...options,
  };
}

export const statusCard = task => ({
  id: `agent-task:${task.id}`, kind: "task_status", title: task.title, status: task.state,
  data: { execution_kind: "agent", task }, actions: [],
});

export const reviewCard = task => ({
  id: `agent-result:${task.id}`, kind: "agent_result", title: task.title, status: "result_reported",
  data: { task, step: task.steps[0], attempt: task.steps[0].attempt },
  actions: [{ id: "accept" }, { id: "reject" }],
});

export function taskSummary(task) {
  const item = structuredClone(task);
  for (const step of item.steps) {
    delete step.prompt;
    delete step.acceptance;
    delete step.rejection_reason;
    if (step.attempt) {
      delete step.attempt.result;
      delete step.attempt.stop_note;
    }
  }
  for (const question of item.questions) {
    delete question.text;
    delete question.answer;
    delete question.choices;
  }
  return item;
}

export function routePreview(policy) {
  if (policy.seats) {
    return {
      ...structuredClone(policy), as_of: 100, preview_id: "b".repeat(64), requires_human_approval: true, reasons: [], blocked_steps: {},
      steps: policy.seats.map(({ id, role, agent_id }, index) => {
        const pinned = agent_id !== "auto";
        const depends_on = policy.task_kind === "swarm"
          ? id === "synthesis" ? policy.seats.slice(0, index).map(seat => seat.id) : []
          : index ? [policy.seats[index - 1].id] : [];
        return {
          id, role, pinned, depends_on, agent_id: pinned ? agent_id : `match-${id}`, agent_generation: 2,
          agent_name: pinned ? `已指定助手 ${index + 1}` : `候选助手 ${index + 1}`,
          agent_kind: "muse", cost: "included", contact: "recent", shared_environment: false,
          wake_mode: "manual", warnings: role === "general" ? ["specialty_unconfirmed"] : [], fallback_reasons: [], fit: "declared",
        };
      }),
    };
  }
  const workflow = {
    research_synthesis_verify: ["research", "synthesis", "verify"],
    research_synthesis_review: ["research", "synthesis", "review"],
    independent_review: ["draft", "review"],
  }[policy.task_kind];
  return {
    ...policy, as_of: 100, preview_id: "a".repeat(64), requires_human_approval: true, reasons: [], blocked_steps: {},
    steps: workflow.map((role, at) => ({
      id: role, role, agent_id: `example-${role}`, agent_generation: 2,
      agent_name: ["每日研究", "综合助手", "本地检查"][at], agent_kind: ["grok", "muse", "codex"][at],
      cost: ["included", "low", "standard"][at], contact: "recent", shared_environment: at === 0,
      depends_on: at ? [workflow[at - 1]] : [], wake_mode: ["grok_routine", "native_schedule", "manual"][at],
      warnings: [], fallback_reasons: [], fit: "declared",
    })),
  };
}

export function swarmTask({ self = false, count = 2, phase = "parallel", ...fields } = {}) {
  const task = deliveryTask(phase === "awaiting_approval" ? phase : "awaiting_acceptance", {
    id: "swarm-demo", space_id: "space-a", title: "校对每周数据", ...fields,
  });
  const seats = Array.from({ length: count }, (_, i) => ({
    id: `member_${i + 1}`, agent_id: `agent-${i + 1}`, agent_name: ["每日研究", "独立检查"][i] || `校对 ${i + 1}`,
    role: i === 0 ? "research" : "general", pinned: i === 0, stage: i === 0 ? "awaiting_acceptance" : "running",
    waiting_for: i === 0 ? "acceptance" : "execution", next_action: i === 0 ? "review_result" : "wait", question_ids: [],
  }));
  const synthesis = self ? null : { id: "synthesis", agent_id: "final", agent_name: "报告汇总", role: "synthesis",
    pinned: false, stage: "blocked", waiting_for: "dependencies", next_action: "wait", question_ids: [] };
  const plan = phase === "awaiting_approval", ids = seats.map(seat => seat.id);
  task.swarm = {
    phase, members: seats, synthesis, running_step_ids: plan ? [] : ids.slice(1), received_step_ids: plan ? [] : ids.slice(0, 1),
    accepted_step_ids: [], blocking_step_ids: ids, synthesis_unlocked: false, synthesis_ready: false,
    blocked_reason: plan ? "approval_required" : "waiting_results",
  };
  task.steps = [...seats, ...(synthesis ? [synthesis] : [])].map((seat, index) => {
    const step = deliveryTask(plan ? "awaiting_approval" : seat === synthesis ? "unclaimed" : seat.stage).steps[0];
    if (plan) Object.assign(seat, { stage: "awaiting_approval", waiting_for: "approval", next_action: "approve" });
    if (step.attempt) {
      Object.assign(step.attempt, { id: `run-${index + 1}`, step_id: seat.id, agent_id: seat.agent_id, task_id: task.id });
      step.current_attempt = step.attempt.id;
    }
    return { ...step, id: seat.id, agent_id: seat.agent_id, agent_name: seat.agent_name, depends_on: seat === synthesis ? ids : [],
      delivery_stage: seat.stage, prompt: `原始任务 ${index + 1}`, acceptance: "原始验收标准" };
  });
  if (!plan) {
    task.delivery.step_id = "member_1";
    Object.assign(task.delivery.evidence[0], { step_id: "member_1", attempt_id: "run-1" });
  }
  return task;
}

/** The server's receipt contains the concrete connections and their generations, not the route policy. */
export function assignmentReceipt(body, agents = []) {
  const task = deliveryTask("awaiting_approval", {
    id: "new-plan", request_id: body.client_request_id, title: body.title, actor_id: "alice",
    space_id: "space-a", visibility: body.visibility,
  });
  const plan = routePreview(body.routing);
  task.steps = body.steps.map((step, i) => {
    const agent = agents.find(item => item.id === step.agent_id);
    return { ...task.steps[0], ...structuredClone(step), agent_generation: plan.steps[i].agent_generation,
      agent_name: agent?.name || plan.steps[i].agent_name, agent_kind: agent?.kind || plan.steps[i].agent_kind };
  });
  if (body.routing.task_kind === "swarm") {
    const seats = task.steps.map((step, i) => ({
      id: step.id, agent_id: step.agent_id, agent_name: step.agent_name, role: plan.steps[i].role, pinned: plan.steps[i].pinned,
      stage: "awaiting_approval", waiting_for: "approval", next_action: "approve", question_ids: [],
    }));
    const synthesis = seats.at(-1).id === "synthesis" ? seats.pop() : null;
    task.swarm = { phase: "awaiting_approval", members: seats, synthesis, running_step_ids: [], received_step_ids: [],
      accepted_step_ids: [], blocking_step_ids: seats.map(seat => seat.id), synthesis_unlocked: false, synthesis_ready: false,
      blocked_reason: "approval_required" };
  }
  return task;
}
