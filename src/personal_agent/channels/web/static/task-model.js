// What a task says about itself, worked out from the task the server sent: where it stands, who has
// it, how far it has got, what a decision would cost. The chat's task panel, its decision cards and
// the Tasks page all read it, so they say the same thing in the same words. Nothing here touches the
// page, so Node can test it.
// 一个任务对自己的说法，由服务器发来的任务推算出来：它处在哪、谁在做、做到哪了、做一个决定要付出什么。
// 聊天里的任务面板、决定卡片和「任务」页都读它，所以它们用同样的话说同一件事。这里没有任何东西碰页面，
// 所以 Node 能测试它。

export const MEMBER_ROLES = Object.freeze(["general", "research", "synthesis", "verify", "review", "coding"]);
export const AGENT_KINDS = Object.freeze({ grok: "Grok", muse: "Meta Muse", personal_agent: "栖序", codex: "Codex", cursor: "Cursor" });

const STATES = Object.freeze({
  planned: "待确认计划", draft: "待确认计划", awaiting_approval: "待确认计划", waiting_approval: "等待批准", approved: "已批准",
  pending: "等待前序验收", blocked: "等待前序验收", ready: "等待领取", queued: "等待领取", waiting_claim: "等待领取",
  claimed: "已领取", running: "正在处理", waiting_input: "等待你的回答", result_reported: "成果待验收",
  reported: "成果待验收", awaiting_acceptance: "成果待验收", accepted: "已验收", succeeded: "已完成",
  failed: "执行失败", rejected: "成果未通过", cancel_requested: "取消待确认", cancelling: "取消待确认", cancelled: "已取消",
  uncertain: "原执行待核查", stopped: "已确认停止", expired: "已过期", revoked: "授权已撤销", skipped: "前序未通过，已跳过",
});
export const TASK_TERMINAL = new Set(["succeeded", "failed", "cancelled", "expired", "revoked", "rejected"]);
export const REVIEW_STATES = new Set(["result_reported", "reported", "awaiting_acceptance"]);
export const PLAN_STATES = new Set(["planned", "draft", "awaiting_approval"]);
export const statusLabel = state => Object.hasOwn(STATES, state) ? STATES[state] : "等待状态更新";

// Only the new delivery surfaces select a language. No browser preference or task is stored.
// 交付面板按语言显示，不保存浏览器偏好或任务。
const LANGUAGES = ["zh-CN", "zh-TW", "en", "ja"];
export function taskLocale(doc) {
  const language = doc?.documentElement?.lang;
  const tag = String((language && language !== "zh-CN" ? language : doc?.defaultView?.navigator?.language) || language || "").toLowerCase();
  if (/^zh-(hant|tw|hk|mo)(-|$)/.test(tag)) return "zh-TW";
  return LANGUAGES.find(code => tag.split("-")[0] === code) || "zh-CN";
}

const COPY = {
  awaiting_approval: ["计划待批准", "計畫待核准", "Awaiting approval", "承認待ち"],
  unclaimed: ["尚未领取", "尚未領取", "Unclaimed", "未受領"],
  running: ["执行中", "執行中", "Running", "実行中"],
  waiting_input: ["等待回答", "等待回答", "Awaiting an answer", "回答待ち"],
  awaiting_acceptance: ["已交付，待验收", "已交付，待驗收", "Ready for review", "提出済み・確認待ち"],
  execution_risk: ["执行待核查", "執行待核查", "Execution unconfirmed", "実行状況の確認が必要"],
  approval_timeout: ["审批超时", "審批逾時", "Approval timed out", "承認期限切れ"],
  claim_timeout: ["领取超时", "領取逾時", "Claim timed out", "受領期限切れ"],
  execution_timeout: ["执行超时", "執行逾時", "Execution timed out", "実行期限切れ"],
  acceptance_timeout: ["验收超时", "驗收逾時", "Review timed out", "検収期限切れ"],
  accepted: ["已验收", "已驗收", "Accepted", "検収済み"],
  blocked: ["等待前序验收", "等待前序驗收", "Waiting for prerequisites", "前の手順の検収待ち"],
  skipped: ["已跳过", "已跳過", "Skipped", "スキップ済み"],
  succeeded: ["已完成", "已完成", "Completed", "完了"],
  failed: ["执行失败", "執行失敗", "Failed", "失敗"],
  cancelled: ["已取消", "已取消", "Cancelled", "キャンセル済み"],
  rejected: ["未通过", "未通過", "Rejected", "却下"],
  revoked: ["授权已撤销", "授權已撤銷", "Access revoked", "権限取消済み"],
  approve: ["查看计划", "檢視計畫", "Review plan", "計画を見る"],
  answer: ["去回答", "前往回答", "Answer", "回答する"],
  review_result: ["去验收", "前往驗收", "Review", "検収する"],
  verify_execution: ["核查执行", "核查執行", "Check run", "実行を確認"],
  verify_wake: ["核查触发", "核查觸發", "Check trigger", "起動を確認"],
  view_evidence: ["查看证据", "檢視證據", "View evidence", "記録を見る"],
  view_timeline: ["查看时间线", "檢視時間軸", "View timeline", "履歴を見る"],
  evidence: ["只读证据", "唯讀證據", "Read-only evidence", "閲覧専用の記録"],
  late: ["迟到回报", "逾時回報", "Late report", "期限後の報告"],
  reported: ["已收到回报", "已收到回報", "Report received", "報告受領"],
  reportOk: ["执行端报告成功", "執行端回報成功", "Reported success", "成功の報告"],
  reportFailed: ["执行端报告失败", "執行端回報失敗", "Reported failure", "失敗の報告"],
  reportCancelled: ["执行端报告取消", "執行端回報取消", "Reported cancellation", "キャンセルの報告"],
  files: ["附件 {0}", "附件 {0}", "Files {0}", "添付 {0} 件"],
  unavailable: ["正文暂不可用", "內文暫不可用", "Report unavailable", "本文を表示できません"],
  all: ["全部", "全部", "All", "すべて"],
  needs: ["等你处理", "等你處理", "Needs you", "要対応"],
  inProgress: ["进行中", "進行中", "In progress", "進行中"],
  finished: ["已结束", "已結束", "Finished", "終了済み"],
  archived: ["已收起", "已收起", "Archived", "アーカイブ"],
  active: ["进行中", "進行中", "In progress", "進行中"],
  done: ["已结束", "已結束", "Finished", "終了"],
  back: ["返回列表", "返回清單", "Back to list", "一覧に戻る"],
  step: ["第 {0} 步", "第 {0} 步", "Step {0}", "手順 {0}"],
  progress: ["{0} / {1} 步已验收", "{0} / {1} 步已驗收", "{0} / {1} steps accepted", "{0} / {1} 件を検収済み"],
  sequence: ["按顺序接力", "依序接力", "Sequential", "順次実行"],
  parallel: ["同时进行", "同時進行", "Parallel", "並列実行"],
  synthesis: ["并行后汇总", "並行後彙整", "Parallel then synthesize", "並列実行後に統合"],
  phases: ["分阶段进行", "分階段進行", "In stages", "段階実行"],
  depends: ["依赖{0}验收通过", "依賴{0}驗收通過", "Requires acceptance of {0}", "{0} の検収が必要"],
  plan: ["交办内容与预期结果", "交辦內容與預期結果", "Instructions and criteria", "依頼内容と条件"],
  expected: ["预期结果", "預期結果", "Expected result", "期待する結果"],
  approveNow: ["批准并派发", "核准並派發", "Approve and dispatch", "承認して依頼"],
  approveEffect: ["批准后将按计划把内容发给对应助手。", "核准後將依計畫將內容傳給對應助手。", "Approval sends each brief to its assigned assistant.", "承認すると各担当に依頼内容が送られます。"],
  accept: ["验收通过", "驗收通過", "Accept result", "検収する"],
  reject: ["不通过…", "不通過…", "Reject…", "却下…"],
  rejectRequired: ["这一步是必须通过的：不通过的话，任务会就此结束，还没开始的步骤不再执行。", "此步驟必須通過。若不通過，任務將結束，尚未開始的步驟不再執行。", "Rejecting this required step ends the task and blocks all remaining steps.", "この必須手順を却下するとタスクが終了し、未開始の手順は実行されません。"],
  rejectDependency: ["依赖这一步的后续步骤不会开始，其余的不受影响。", "相依的後續步驟不會開始，其餘不受影響。", "Dependent steps will not start. Others are unaffected.", "依存する後続の手順は開始されません。ほかの手順には影響しません。"],
  rejectOnly: ["只记下这一步没通过，其余的不受影响。", "只記錄此步驟未通過，其餘不受影響。", "Only this step is rejected.", "この手順のみ却下します。"],
  rejectNow: ["确认不通过", "確認不通過", "Confirm rejection", "却下を確定"],
  reason: ["未通过的原因", "未通過的原因", "Reason for rejection", "却下の理由"],
  copy: ["复制", "複製", "Copy", "コピー"],
  copied: ["已复制", "已複製", "Copied", "コピー済み"],
  copyFailed: ["复制失败", "複製失敗", "Copy failed", "コピーできませんでした"],
  expand: ["展开", "展開", "Expand", "展開"],
  full: ["展开全文", "展開全文", "Show full text", "全文を表示"],
  original: ["查看原文", "查看原文", "View source", "原文を表示"],
  formatted: ["排版阅读", "排版閱讀", "Formatted view", "整形表示"],
  contents: ["目录", "目錄", "Contents", "目次"],
  closeReading: ["关闭阅读", "關閉閱讀", "Close reader", "閲覧を終了"],
  firstContact: ["等待首次连接", "等待首次連線", "No contact yet", "初回接続待ち"],
  lastContact: ["等待下次响应", "等待下次回應", "Awaiting contact", "応答待ち"],
  recentResponse: ["刚有响应", "剛有回應", "Recently active", "直近に応答"],
  disconnected: ["已撤销", "已撤銷", "Revoked", "取消済み"],
  copyFull: ["复制全文", "複製全文", "Copy full text", "全文をコピー"],
  selectedText: ["已选中全文，可手动复制。", "已選取全文，可手動複製。", "Full text selected. Copy it manually.", "全文を選択しました。手動でコピーしてください。"],
  fold: ["收起", "收合", "Collapse", "折りたたむ"],
  submittedFile: ["已提交成果文件。", "已提交成果檔案。", "Files submitted.", "成果ファイルを受領しました。"],
  noText: ["助手没有写说明。", "助手未撰寫說明。", "No description provided.", "説明はありません。"],
  delivered: ["交回的成果", "交回的成果", "Submitted result", "提出された成果"],
  return: ["返回", "返回", "Back", "戻る"],
  cancelPlan: ["取消计划", "取消計畫", "Cancel plan", "計画を取り消す"],
  cancelPlanEffect: ["取消之后，这份计划不会派发，也不能恢复。", "取消後，這份計畫不會派發，也無法復原。", "Cancelling prevents dispatch and permanently closes this plan.", "取り消すと依頼は送信されず、計画を復元できません。"],
  confirmCancel: ["确定取消", "確定取消", "Confirm cancellation", "取り消しを確定"],
  keep: ["先不", "暫不", "Keep plan", "計画を残す"],
  sendAnswer: ["发送回答", "傳送回答", "Send answer", "回答を送信"],
  choices: ["可选的回答", "可選的回答", "Answer options", "回答の選択肢"],
  incompleteWork: ["没做完", "沒做完", "Incomplete", "未完成"],
  errors: ["有错误", "有錯誤", "Contains errors", "誤りあり"],
  format: ["格式不对", "格式不符", "Wrong format", "形式が違う"],
  offTarget: ["不是我要的", "不符合需求", "Off topic", "依頼と違う"],
  sending: ["正在提交…", "正在提交…", "Submitting…", "送信中…"],
  answerLabel: ["你的回答", "你的回答", "Your answer", "回答"],
  send: ["发送补充回答", "傳送補充回答", "Send answer", "回答を送信"],
  timeline: ["时间线", "時間軸", "Timeline", "履歴"],
  previous: ["上一页", "上一頁", "Previous", "前へ"],
  next: ["下一页", "下一頁", "Next", "次へ"],
  noEvents: ["暂无事件", "暫無事件", "No events", "履歴なし"],
  eventError: ["时间线加载失败", "時間軸載入失敗", "Timeline unavailable", "履歴の取得に失敗"],
  retry: ["重新读取", "重新讀取", "Reload", "再読み込み"],
  event: ["状态更新", "狀態更新", "Status updated", "状態更新"],
  created: ["已创建计划", "已建立計畫", "Plan created", "計画作成"],
  approved: ["已批准计划", "已核准計畫", "Plan approved", "計画承認"],
  claimed: ["已领取", "已領取", "Claimed", "受領済み"],
  elapsed: ["已到任务期限", "已到任務期限", "Deadline reached", "期限到達"],
  asked: ["提出问题", "提出問題", "Question asked", "質問"],
  answered: ["已回答", "已回答", "Answered", "回答済み"],
  cancelledRequest: ["已请求取消", "已要求取消", "Cancellation requested", "キャンセル依頼済み"],
  wake: ["已请求触发", "已要求觸發", "Trigger requested", "起動を依頼"],
  wakeRisk: ["触发待核查", "觸發待核查", "Trigger unconfirmed", "起動状況の確認が必要"],
  wakeStopped: ["触发已结束", "觸發已結束", "Trigger ended", "起動処理終了"],
  stopReceipt: ["停止回执", "停止回執", "Stop receipt", "停止確認の記録"],
  stopRecorded: ["已登记停止", "已登記停止", "Stop recorded", "停止を記録済み"],
  recordStop: ["补录停止证明", "補登停止證明", "Record a stop", "停止確認を追記"],
  generation: ["第 {0} 次执行", "第 {0} 次執行", "Run {0}", "実行 {0} 回目"],
  checked: ["我已核实这次原生执行已停止", "我已核實這次原生執行已停止", "I verified this run stopped in the original app", "元のアプリでこの実行の停止を確認しました"],
  note: ["核实说明", "核實說明", "How you verified it", "確認内容"],
  submitStop: ["登记停止证明", "登記停止證明", "Record confirmation", "停止確認を記録"],
  stopEffect: ["仅追加停止证明，保留验收、成果和后续依赖。不会远程停止、重派或清除本地待恢复记录。", "僅追加停止證明，保留驗收、成果和後續相依性。不會遠端停止、重派或清除本機待復原記錄。", "Adds a receipt only. Acceptance, results and dependencies stay intact. No remote stop, redispatch or local recovery.", "停止の記録だけを追加します。検収・成果・依存関係は維持されます。遠隔停止、再依頼、ローカル復旧は行いません。"],
  releaseEffect: ["先到原生端核实本次执行已停。登记会释放占用，成果将不可验收。不会远程停止或重派。", "先到原生端核實本次執行已停。登記會釋放占用，成果將無法驗收。不會遠端停止或重派。", "Check the original app first. This releases the resource and prevents acceptance. It does not stop or redispatch the run.", "元のアプリで停止を確認してください。記録すると占有を解除し、検収できなくなります。遠隔停止や再依頼は行いません。"],
  verifyNote: ["请先核实已停止并填写说明。", "請先核實已停止並填寫說明。", "Verify the stop and add a note first.", "停止確認と確認内容の記入が必要です。"],
  approvedNotice: ["已批准，等助手领取。", "已核准，等待助手領取。", "Approved. Waiting for pickup.", "承認済み。受領待ちです。"],
  acceptedNotice: ["该步骤已验收。", "此步驟已驗收。", "Result accepted.", "検収しました。"],
  rejectedNotice: ["已记为不通过。", "已記為未通過。", "Result rejected.", "却下しました。"],
  readOnly: ["仅供查看", "僅供檢視", "Read only", "閲覧のみ"],
  recordedBy: ["由 {0} 登记", "由 {0} 登記", "Recorded by {0}", "{0} が記録"],
  me: ["我", "我", "Me", "自分"],
  member: ["项目成员", "專案成員", "Project member", "メンバー"],
  owner: ["所有者：{0}", "擁有者：{0}", "Owner · {0}", "所有者 · {0}"],
  cancel: ["取消任务", "取消任務", "Cancel task", "タスクをキャンセル"],
  cancelEffect: ["取消后将阻止后续步骤，已开始的执行仍需核实是否停止。继续吗？", "取消後將阻止後續步驟，已開始的執行仍需核實是否停止。繼續嗎？", "Cancel future steps? Runs already started may still need to be stopped.", "後続の手順をキャンセルしますか？実行中の処理は停止の確認が必要です。"],
  cancelNotice: ["已提交取消。", "已送出取消要求。", "Cancellation requested.", "キャンセルを依頼しました。"],
  refresh: ["刷新任务", "重新整理任務", "Refresh tasks", "タスクを更新"],
  allTasks: ["全部任务", "全部任務", "All tasks", "すべてのタスク"],
  task: ["任务", "任務", "Task", "タスク"],
  handle: ["去处理", "前往處理", "Review", "対応する"],
  filter: ["任务筛选", "任務篩選", "Filter tasks", "タスクの絞り込み"],
  hide: ["收起", "收起", "Archive", "アーカイブする"],
  restore: ["放回列表", "放回清單", "Restore", "一覧に戻す"],
  later: ["先不提醒我", "暫時不要提醒我", "Snooze for 24 h", "24 時間通知を停止"],
  progressText: ["执行端进展", "執行端進度", "Progress", "進捗"],
  wakeEffect: ["先核实这次触发未执行或已停止。登记会释放占用，不会远程停止或重新触发。", "先核實這次觸發未執行或已停止。登記會釋放占用，不會遠端停止或重新觸發。", "Verify that the run never started or has stopped. This releases the resource without stopping or triggering a run.", "未実行または停止済みであることを確認してください。占有を解除します。遠隔停止や再起動は行いません。"],
  wakeSubmit: ["确认触发已结束", "確認觸發已結束", "Confirm trigger ended", "起動処理の終了を記録"],
  confirmStop: ["确认已停止", "確認已停止", "Confirm stopped", "停止を確認"],
  private: ["仅你可查看", "僅你可查看", "Private", "非公開"],
  space: ["项目成员可查看", "專案成員可檢視", "Project members", "プロジェクト内"],
  download: ["下载 {0}", "下載 {0}", "Download {0}", "{0} をダウンロード"],
  refreshBefore: ["请刷新任务，再核实当前状态。", "請更新任務，再核實目前狀態。", "Refresh to check the current state first.", "更新して現在の状態を確認してください。"],
  decisionChanged: ["可执行的操作已变更，请重新核对。", "可執行的操作已變更，請重新核對。", "Available actions changed. Review again.", "操作が変更されました。もう一度確認してください。"],
  pick: ["请选择", "請選擇", "Choose an answer", "選択してください"],
  answerSent: ["已发送补充回答。", "已傳送補充回答。", "Answer sent.", "回答を送信しました。"],
  noQuestion: ["已关闭的问题", "已關閉的問題", "Closed question", "終了した質問"],
  instructions: ["交办内容", "交辦內容", "Instructions", "依頼内容"],
  noDownload: ["文件暂不可下载", "檔案暫時無法下載", "Download unavailable", "ダウンロードできません"],
  file: ["成果文件", "成果檔案", "Result file", "成果ファイル"],
  moreNames: ["{0} 等 {1} 位", "{0} 等 {1} 位", "{0} and {2} others", "{0} ほか {2} 件"],
  declared: ["专长与费用（可选）", "專長與費用（可選）", "Specialties and cost (optional)", "専門分野と費用（任意）"],
  specialty: ["专长", "專長", "Specialties", "専門分野"],
  specialty_research: ["调研", "調研", "Research", "調査"],
  specialty_synthesis: ["综合", "綜合", "Synthesis", "統合"],
  specialty_verify: ["验证", "驗證", "Verification", "検証"],
  specialty_review: ["复核", "複核", "Review", "レビュー"],
  specialty_coding: ["编程", "程式設計", "Coding", "コーディング"],
  cost: ["自报费用档", "自報費用級別", "Declared cost tier", "申告する費用区分"],
  undeclared: ["未声明", "未聲明", "Undeclared", "未申告"],
  included: ["已含在套餐内", "已含在方案內", "Included in plan", "プラン内"],
  low: ["低", "低", "Low", "低"],
  standard: ["标准", "標準", "Standard", "標準"],
  high: ["高", "高", "High", "高"],
  keepCost: ["保留原声明（费用未知）", "保留原聲明（費用未知）", "Keep original (cost unknown)", "元の申告を維持（費用不明）"],
  otherSkills: ["其他能力标识，每行一项", "其他能力識別碼，每行一項", "Other capability IDs, one per line", "その他の能力 ID（1 行に 1 件）"],
  invalidSkills: ["能力标识最多 32 项，费用请从上方选择。", "能力識別碼最多 32 項，費用請從上方選擇。", "Check the IDs (up to 32). Set the cost above.", "能力 ID は 32 件までです。費用は上の欄で選択してください。"],
  compose: ["交办新任务", "交辦新任務", "New task", "タスクを依頼"],
  findTasks: ["搜索任务或助手", "搜尋任務或助手", "Search tasks or assistants", "タスク・担当を検索"],
  findAgents: ["搜索助手或连接编号", "搜尋助手或連線編號", "Find an assistant or connection ID", "担当・接続 ID を検索"],
  noResults: ["没有匹配项", "沒有符合項目", "No results", "該当なし"],
  resultCount: ["{0} 项匹配", "{0} 項符合", "Results: {0}", "検索結果 {0} 件"],
  assignTo: ["交办给 {0}", "交辦給 {0}", "Assign to {0}", "{0} に依頼"],
  assign: ["交办", "交辦", "Assign", "依頼"],
  manageConnection: ["管理连接", "管理連線", "Manage connection", "接続を管理"],
  replaceSelection: ["将替换当前指定的助手，保留目标和要求。继续吗？", "將替換目前指定的助手，保留目標和要求。繼續嗎？", "Replace the chosen assistant and keep the brief and instructions?", "目標と指示を残して担当を切り替えますか？"],
  pickAssistant: ["为{0}选择助手", "為{0}選擇助手", "Select assistant for {0}", "{0} の担当を指定"],
  closePicker: ["收起助手列表", "收起助手清單", "Close assistant list", "担当一覧を閉じる"],
  assignedElsewhere: ["已在其他席位", "已在其他席位", "Already on this team", "別の担当に指定済み"],
  selectConnection: ["选择助手", "選擇助手", "Select assistant", "担当を選択"],
  taskOptions: ["任务设置", "任務設定", "Task settings", "タスク設定"],
  costSummary: ["费用{0}", "費用{0}", "Cost: {0}", "費用 {0}"],
  titleFromGoal: ["默认使用目标首行", "預設使用目標首行", "Defaults to the first line", "既定は目標の 1 行目"],
  assistantName: ["助手名称", "助手名稱", "Assistant name", "担当名"],
  assistantKind: ["助手类型", "助手類型", "Assistant type", "種類"],
  pickupMode: ["领取方式", "領取方式", "Pickup method", "受領方法"],
  canUse: ["允许谁使用", "允許誰使用", "Who can use this connection", "接続の利用者"],
  allowedMembers: ["已授权 {0} 位成员使用", "已授權 {0} 位成員使用", "Shared with {0} members", "{0} 人に許可済み"],
  selfOnly: ["仅自己使用", "僅自己使用", "Only you", "自分のみ"],
  sharedToYou: ["已授权给你使用", "已授權給你使用", "Shared with you", "あなたと共有中"],
  clickToEdit: ["编辑连接", "編輯連線", "Edit connection", "接続を編集する"],
  title: ["任务名称", "任務名稱", "Task name", "タスク名"],
  soloBrief: ["任务目标与资料", "任務目標與資料", "Task goal and context", "タスクの目標と資料"],
  brief: ["发给每位助手的目标与资料", "傳給每位助手的目標與資料", "Brief shared with each assistant", "各担当に渡す目標と資料"],
  criteria: ["预期结果（选填）", "預期結果（選填）", "Expected result (optional)", "期待する結果（任意）"],
  flow: ["如何分工", "如何分工", "Assignment", "分担方法"],
  single: ["指定助手", "指定助手", "Choose assistant", "担当を指定"],
  swarm: ["Swarm", "Swarm", "Swarm", "Swarm"],
  specialty_general: ["通用", "通用", "General", "汎用"],
  automatic: ["自动匹配", "自動配對", "Auto-select", "自動選択"],
  pinned: ["已指定", "已指定", "Selected by you", "指定済み"],
  connection: ["助手", "助手", "Assistant", "担当"],
  seat: ["成员 {0}", "成員 {0}", "Member {0}", "メンバー {0}"],
  memberBrief: ["成员任务", "成員任務", "Assignment", "担当内容"],
  singleBrief: ["补充要求", "補充要求", "Additional instructions", "追加の指示"],
  gatherer: ["汇总助手", "彙整助手", "Synthesizer", "まとめ役"],
  gatherBrief: ["汇总要求", "彙整要求", "Synthesis instructions", "まとめの指示"],
  reuseSwarm: ["复用阵容", "沿用陣容", "Reuse team", "編成を再利用"],
  reviewScope: ["请重新核对费用和可见范围", "請重新核對費用與可見範圍", "Review cost and visibility", "費用と公開範囲を再確認してください"],
  newDraftConfirm: ["将用这组成员新建空白草稿，当前草稿会丢失。继续吗？", "將以這組成員建立空白草稿，目前草稿將遺失。繼續嗎？", "Replace your unsent draft with a blank task for this team?", "現在の下書きを破棄してこの編成で新規作成しますか？"],
  resolveFirst: ["请先核对上次提交的计划", "請先核對上次提交的計畫", "Check the previous submission first", "前回の送信結果を先に確認してください"],
  noGatherer: ["发起人汇总", "發起人彙整", "Requester summarizes", "依頼者がまとめる"],
  gated: ["等待成员成果验收", "等待成員成果驗收", "Waiting for acceptance", "メンバーの検収待ち"],
  collectMyself: ["我来汇总", "我來彙整", "I’ll synthesize", "自分でまとめる"],
  memberCount: ["{0} 人并行", "{0} 人並行", "{0} in parallel", "{0} 人で並行"],
  addMember: ["添加成员", "新增成員", "Add member", "メンバーを追加"],
  removeMember: ["移除", "移除", "Remove", "削除"],
  removeSeat: ["移除成员 {0}", "移除成員 {0}", "Remove member {0}", "メンバー {0} を削除"],
  removeEdited: ["此成员的任务和选择将被移除。继续吗？", "此成員的任務與選擇將被移除。繼續嗎？", "Remove this member and discard their assignment?", "メンバーと編集した担当内容を削除しますか？"],
  pinPreset: ["指定各步助手", "指定各步助手", "Choose per step", "手順ごとに指定"],
  selectOne: ["请选择一位助手", "請選擇一位助手", "Select an assistant", "担当を選択してください"],
  different: ["每席须选择不同的连接", "每席須選擇不同的連接", "Choose a different connection for each seat", "別々の接続先を選択してください"],
  missingInstruction: ["请填写各自的任务要求", "請填寫各自的任務要求", "Enter instructions for each seat", "各担当の指示を入力してください"],
  pinned_agent_unavailable: ["指定的助手不可用，请重新选择", "指定的助手無法使用，請重新選擇", "Selected assistant unavailable. Choose again.", "指定の担当は利用できません。選び直してください"],
  specialty_unconfirmed: ["未声明专长", "未聲明專長", "No declared specialty", "専門分野の申告なし"],
  sourceHint: ["查找并核对关键依据，注明来源和证据缺口。", "查找並核對關鍵依據，註明來源與證據缺口。", "Find and verify the key evidence. Cite sources and gaps.", "根拠を調べ、出典と不足点を示してください。"],
  challengeHint: ["独立检查假设与反例，指出风险和需要复核之处。", "獨立檢查假設與反例，指出風險與需要複核之處。", "Independently challenge assumptions. Identify counterexamples and risks.", "前提を独立して検証し、反例とリスクを挙げてください。"],
  optionsHint: ["比较可选方案，列出各自的适用条件与代价。", "比較可選方案，列出各自的適用條件與代價。", "Compare alternatives, their trade-offs and when they apply.", "選択肢の条件と費用を比較してください。"],
  feasibilityHint: ["检查落地条件和依赖，给出可执行的步骤。", "檢查實作條件和相依性，提供可執行的步驟。", "Check feasibility and dependencies. Propose practical steps.", "実現条件と依存関係を確認し、手順を提案してください。"],
  checksHint: ["设计独立的检验方法，说明如何确认目标达成。", "設計獨立的檢驗方法，說明如何確認目標達成。", "Design an independent test for whether the goal is met.", "達成を確認するための独立した検証方法を考えてください。"],
  gatherHint: ["汇总各成员已验收的成果，区分共识、分歧和待核实项。", "彙整各成員已驗收的成果，區分共識、分歧和待查項目。", "Combine accepted results. Separate agreements, disagreements and open questions.", "検収済みの成果から一致点、相違点、未確認事項をまとめてください。"],
  pendingCount: ["还有 {0} 位成员的结果未验收", "還有 {0} 位成員的結果未驗收", "Member results pending acceptance · {0}", "残り {0} 件の検収待ち"],
  waitingOn: ["待交付或验收 · {0}", "待交付或驗收 · {0}", "Pending delivery or review · {0}", "提出または検収待ち · {0}"],
  handoffReady: ["可领取汇总任务", "可領取彙整任務", "Ready for synthesis pickup", "まとめを受領可能"],
  failedPending: ["等待处理失败结果", "等待處理失敗結果", "Waiting for a failure review", "失敗の報告を確認待ち"],
  claimsPaused: ["已暂停领取新任务，正在执行的助手仍可交回结果。", "已暫停領取新任務，正在執行的助手仍可交回結果。", "New pickups paused. Active assistants can still report results.", "新規の受領は停止中です。実行中の担当は結果を提出できます。"],
  handleFailure: ["处理失败结果", "處理失敗結果", "Review failure", "失敗を確認"],
  memberFailed: ["成员未通过，后续已受阻", "成員未通過，後續已受阻", "A member failed. Further work is blocked.", "メンバーの失敗により後続作業を保留中"],
  cancelPending: ["正在取消，请核实执行已停止", "正在取消，請核實執行已停止", "Cancelling. Verify that work has stopped.", "取り消し中です。実行停止を確認してください"],
  memberProgress: ["成功回报 {0}/{1} · 已验收 {2}/{1}", "成功回報 {0}/{1} · 已驗收 {2}/{1}", "Successful reports {0}/{1} · Accepted {2}/{1}", "成功報告 {0}/{1} · 検収済み {2}/{1}"],
  nextForYou: ["下一步 · {0}", "下一步 · {0}", "Next · {0}", "次の操作 · {0}"],
  agentBusy: ["等待助手空闲", "等待助手空閒", "Waiting for assistant availability", "担当が空くまで待機"],
  incompletePlan: ["阵容记录不完整，已阻止派发", "陣容記錄不完整，已阻止派發", "Incomplete team record. Dispatch blocked.", "編成記録が不完全なため依頼を停止しました"],
  seatAlert: ["需核查执行", "需確認執行", "Verify execution", "実行を確認"],
  newAssignment: ["新任务", "新任務", "New task", "新規タスク"],
  loadingAgents: ["正在读取可用助手…", "正在讀取可用助手…", "Loading assistants…", "担当を読み込み中…"],
  loadAgentsFailed: ["无法读取助手，请重试", "無法讀取助手，請重試", "Could not load assistants. Try again.", "担当を読み込めません。再試行してください"],
  closeDraft: ["关闭并保留草稿", "關閉並保留草稿", "Close and keep draft", "下書きを残して閉じる"],
  discardDraft: ["舍弃草稿", "捨棄草稿", "Discard draft", "下書きを破棄"],
  discardConfirm: ["将丢弃这份未提交的任务草稿。继续吗？", "將捨棄這份未提交的任務草稿。繼續嗎？", "Discard this unsent task draft?", "未送信の下書きを破棄しますか？"],
  draftKept: ["已保留原任务草稿", "已保留原任務草稿", "Previous task draft kept", "前の下書きを保持しました"],
  textOnly: ["只带入文字，附件仍留在对话中。", "只帶入文字，附件仍留在對話中。", "Only text is copied. Attachments stay in chat.", "本文のみ使用し、添付はチャットに残ります。"],
  tooLongDraft: ["目标超过 12000 字，请先精简对话草稿。", "目標超過 12000 字，請先精簡對話草稿。", "Shorten the chat draft to 12,000 characters first.", "チャットの下書きを 12,000 文字以内にしてください。"],
  manual: ["手动选择助手", "手動選擇助手", "Select assistants manually", "手動で担当を選択"],
  research_synthesis_verify: ["调研 → 综合 → 验证", "調研 → 綜合 → 驗證", "Research → Synthesis → Verification", "調査 → 統合 → 検証"],
  research_synthesis_review: ["调研 → 综合 → 复核", "調研 → 綜合 → 複核", "Research → Synthesis → Review", "調査 → 統合 → レビュー"],
  independent_review: ["起草 → 独立复核", "起草 → 獨立複核", "Draft → Independent review", "起草 → 独立レビュー"],
  specialty_draft: ["起草", "起草", "Draft", "起草"],
  mode: ["协作方式", "協作方式", "Step order", "実行順序"],
  participants: ["选择助手（最多 16 位）", "選擇助手（最多 16 位）", "Choose up to 16 assistants", "担当を選択（16 件まで）"],
  connect: ["连接助手", "連接助手", "Connect an assistant", "アシスタントを接続"],
  connectCompact: ["连接助手", "連接助手", "Connect an assistant", "接続"],
  moveUp: ["上移", "上移", "Move up", "上へ"],
  handoff: ["验收后将把{0}的成果交给这一步。", "驗收後會將{0}的成果交給這一步。", "Receives the accepted result from {0}.", "{0} の検収済み成果を受け取ります。"],
  handoffAll: ["全部前序验收通过后，接收并汇总各步成果。", "全部前序驗收通過後，接收並彙整各步成果。", "Combines all preceding results after acceptance.", "前の全手順の検収後、成果をまとめます。"],
  instruction: ["本步骤要求", "本步驟要求", "Step instructions", "この手順への指示"],
  share: ["允许项目成员查看此任务", "允許專案成員檢視此任務", "Let project members see this task", "プロジェクト内でタスクを共有"],
  limit: ["等待与执行期限", "等待與執行期限", "Task deadline", "タスク期限"],
  hours: ["{0} 小时", "{0} 小時", "{0} h", "{0} 時間"],
  days: ["{0} 天", "{0} 天", "{0} days", "{0} 日"],
  maxCost: ["每步费用上限", "每步費用上限", "Cost limit per step", "各手順の費用上限"],
  any: ["不限制", "不限制", "Any tier", "制限なし"],
  requireRecent: ["仅选近 2 分钟有响应的助手", "僅選近 2 分鐘有回應的助手", "Contact within the last 2 minutes only", "直近 2 分間に応答した担当のみ"],
  preview: ["预览分工", "預覽分工", "Preview assignments", "分担を確認"],
  preparing: ["正在核对可用助手…", "正在核對可用助手…", "Checking availability…", "担当を確認中…"],
  retryPreview: ["重新预览", "重新預覽", "Preview again", "もう一度確認"],
  previewUnavailable: ["暂时无法预览，请重试或手动选择。", "暫時無法預覽，請重試或手動選擇。", "Preview unavailable. Retry or choose manually.", "確認できません。再試行するか手動で選択してください。"],
  previewChanged: ["条件或助手已变化，请重新预览。", "條件或助手已變更，請重新預覽。", "Conditions or assistants changed. Preview again.", "条件または担当が変わりました。再確認してください。"],
  previewDenied: ["当前账号无权预览。", "目前帳號無權預覽。", "This account cannot preview assignments.", "このアカウントでは確認できません。"],
  incomplete: ["无法匹配全部步骤", "無法配對全部步驟", "No complete assignment", "全手順に割り当てられません"],
  previewReady: ["请核对 {0} 个步骤", "請核對 {0} 個步驟", "Review {0} steps", "{0} 件の手順を確認"],
  planOnly: ["生成计划后，仍需你批准才会派发。", "產生計畫後，仍需你核准才會派發。", "Dispatch requires your approval after the plan is created.", "計画作成後、依頼には承認が必要です。"],
  createPlan: ["生成待确认计划", "產生待確認計畫", "Create plan for approval", "承認待ちの計画を作成"],
  planSaved: ["计划已保存，批准后开始派发。", "計畫已儲存，核准後開始派發。", "Plan saved. Approval is required for dispatch.", "計画を保存しました。承認後に依頼されます。"],
  routeManual: ["需手动领取", "須手動領取", "Manual pickup", "手動受領"],
  routeNative: ["等待原生定时领取", "等待原生排程領取", "Waits for native schedule", "元のスケジュールで受領"],
  routeRoutine: ["Routine 触发待确认", "Routine 觸發待確認", "Routine trigger unconfirmed", "Routine 起動未確認"],
  routeShared: ["使用共享环境", "使用共用環境", "Shared environment", "共有環境"],
  costValue: ["声明费用 · {0}", "聲明費用 · {0}", "Declared cost · {0}", "申告費用 · {0}"],
  researchHint: ["查找可核查的来源，列出证据和不确定之处。", "查找可核查的來源，列出證據和不確定之處。", "Find verifiable sources and identify uncertainties.", "検証可能な出典と不確実な点を挙げてください。"],
  synthesisHint: ["根据已验收的调研提炼结论，标明分歧与缺口。", "根據已驗收的調研提煉結論，標明分歧與缺口。", "Synthesize the accepted research and flag disagreements and gaps.", "検収済みの調査をまとめ、相違点と不足を明示してください。"],
  verifyHint: ["核验上一步的结论，列出方法、证据及未验证项。", "核驗上一步的結論，列出方法、證據及未驗證項。", "Verify the preceding conclusions. List methods, evidence and unresolved items.", "前の結論を検証し、方法、証拠、未検証項目を示してください。"],
  reviewHint: ["独立复核上一步的成果，指出问题和改进建议。", "獨立複核上一步的成果，指出問題和改進建議。", "Independently review the preceding result. Identify issues and suggest corrections.", "前の成果を独立してレビューし、問題点と改善案を示してください。"],
  draftHint: ["根据目标起草可供独立复核的成果。", "根據目標起草可供獨立複核的成果。", "Prepare a draft for independent review.", "独立レビュー用の原案を作成してください。"],
  upgradeRequired: ["当前服务不支持这项分工。请先复制草稿，刷新后核对计划。", "目前服務不支援這項分工。請先複製草稿，重新整理後核對計畫。", "This server doesn’t support these assignments. Keep a copy of the draft and refresh to check your plans.", "このサーバーは現在の分担に対応していません。下書きを控え、再読み込みして計画を確認してください。"],
  assignmentMismatch: ["回执与预览的分工不符。请在任务页核对，暂勿批准或重建。", "回執與預覽的分工不符。請在任務頁核對，暫勿核准或重建。", "Assignments differ from the preview. Check Tasks before approving or creating another plan.", "応答とプレビューの分担が一致しません。承認や再作成をせず、タスクで確認してください。"],
  unconfirmedPlan: ["上次建单结果未知。重试前会先查找原计划，只会按原内容重试。", "上次建單結果未知。重試前會先尋找原計畫，只會按原內容重試。", "Last submission unconfirmed. We’ll check for the plan before retrying the same request.", "前回の結果は未確認です。元の計画を検索してから同じ内容でのみ再試行します。"],
  findPlan: ["只查原计划", "只查原計畫", "Look up original only", "元の計画を検索のみ"],
  missingPlan: ["暂未找到原计划，未重新提交。", "暫未找到原計畫，未重新提交。", "No plan found yet. Nothing was resubmitted.", "元の計画が見つかりません。再送信はしていません。"],
  checkPlan: ["核对并重试", "核對並重試", "Check and retry", "確認して再試行"],
  foundPlan: ["已找到上次提交的计划，未重复建单。", "已找到上次提交的計畫，未重複建立。", "Found the original plan. No duplicate created.", "元の計画が見つかりました。再作成はしていません。"],
  changedPlan: ["本次内容有变，原计划仍可能已创建。要把当前草稿作为另一份计划重新核对吗？", "本次內容已變更，原計畫可能已建立。要將目前草稿當作另一份計畫重新核對嗎？", "This draft changed. The original plan may still exist. Review the draft as a separate plan?", "下書きが変わりました。元の計画は作成済みの可能性があります。別の計画として再確認しますか？"],
  preferred_no_recent_contact: ["首选近期无响应", "首選近期無回應", "No recent contact from preferred assistant", "第一候補から最近の応答なし"],
  prefer_own_connection: ["优先本人连接", "優先本人連線", "Your own connection preferred", "自分の接続を優先"],
  lower_cost: ["声明费用较低", "聲明費用較低", "Lower declared cost", "申告費用が低い担当"],
  budget_exhausted: ["今日预算已用完", "今日預算已用完", "Daily budget exhausted", "本日の予算に達しました"],
  recentContact: ["近期有响应", "近期有回應", "Recent contact", "直近の応答あり"],
  tooMany: ["每项任务最多选择 16 位助手。", "每項任務最多選擇 16 位助手。", "Choose at most 16 assistants.", "担当は 16 件までです。"],
  needBrief: ["请填写任务名称和目标。", "請填寫任務名稱和目標。", "Enter a task name and brief.", "タスク名と目標を入力してください。"],
  needAssistant: ["请选择 1 至 16 个 Agent。", "請選擇 1 至 16 位助手。", "Choose 1 to 16 assistants.", "担当を 1〜16 件選んでください。"],
  needSynthesis: ["并行后汇总至少需要两个 Agent，最后一个负责汇总。", "至少需兩位助手，最後一位負責彙整。", "Select at least two assistants. The last combines the results.", "担当は 2 件以上必要です。最後の担当がまとめます。"],
  instructionLimit: ["每步外发内容请控制在 16000 字符内，预期结果在 4000 字符内。", "每步內容最多 16000 字元，預期結果最多 4000 字元。", "Limit each brief to 16,000 characters and criteria to 4,000.", "指示は 16,000 文字、条件は 4,000 文字までです。"],
  no_authorized_agent: ["没有已授权的助手", "沒有已授權的助手", "No authorized assistant", "権限のある担当がいません"],
  distinct_agents_required: ["需要不同的助手分别负责各步", "需要不同的助手分別負責各步", "Each step needs a different assistant", "手順ごとに別の担当が必要です"],
  private_shared_environment: ["私密任务不能用他人的共享环境", "私人任務無法使用他人的共用環境", "Private task cannot use another owner’s shared environment", "他の所有者の共有環境は非公開タスクに使えません"],
  execution_occupied: ["助手仍被占用", "助手仍被佔用", "Assistant busy", "担当が使用中です"],
  unclaimed_wake: ["上次触发尚未领取", "上次觸發尚未領取", "Previous trigger unclaimed", "前回の起動が未受領です"],
  offline: ["执行端离线", "執行端離線", "Worker offline", "実行端がオフラインです"],
  no_recent_contact: ["近期响应未确认", "近期回應未確認", "Recent contact unconfirmed", "最近の応答は未確認です"],
  unsupported_wake_mode: ["不支持此领取方式", "不支援此領取方式", "Unsupported pickup mode", "受領方法が未対応です"],
  unknown_cost: ["费用未声明或有冲突", "費用未聲明或衝突", "Missing or conflicting cost", "費用の申告なし、または競合"],
  cost_over_limit: ["超出费用上限", "超出費用上限", "Over cost limit", "費用上限を超えています"],
  missing_required_capability: ["缺少所需能力", "缺少所需能力", "Required skill missing", "必要な能力がありません"],
  specialty_not_declared: ["未声明对应专长", "未聲明對應專長", "Specialty undeclared", "専門分野の申告がありません"],
  alternate_provider: ["采用备选助手", "採用備選助手", "Alternate assistant", "代替の担当"],
  rank_or_distinct_recipient: ["优先匹配或需分开执行", "優先配對或須分開執行", "Better match or separate recipient needed", "適合度または担当の分離を優先"],
  no_authorized_preferred_provider: ["没有已授权的首选助手", "沒有已授權的首選助手", "No authorized preferred assistant", "第一候補への権限なし"],
};

export function taskText(key, locale = "zh-CN", ...values) {
  if (!Object.hasOwn(COPY, key)) return "";
  return COPY[key][Math.max(0, LANGUAGES.indexOf(locale))].replace(/\{(\d+)\}/g, (_, index) => values[index] ?? "");
}

// Search only the labels explicitly provided by the current view. Never index a task,
// an agent object, or a draft wholesale (they can contain private text or credentials).
// 仅搜索调用方列出的可见标签，不索引整条任务、连接或草稿。
export function labelMatcher(query) {
  const normalize = text => text.normalize("NFKC").replace(/\p{Cf}/gu, "").toUpperCase().toLowerCase();
  const words = normalize(query).trim().split(/\s+/u).filter(Boolean);
  if (!words.length) return () => true;
  return (...labels) => {
    const text = normalize(labels.filter(label => typeof label === "string").join(" "));
    return words.every(word => text.includes(word));
  };
}

export function titleFromGoal(prompt) {
  return Array.from(prompt.trim().split(/[\r\n]/u, 1)[0].trim()).slice(0, 60).join("");
}

const NEED = Object.freeze({ approve: "approve", answer: "answer", review_result: "accept", verify_execution: "check", verify_wake: "check" });
const TIMEOUTS = new Set(["approval_timeout", "claim_timeout", "execution_timeout", "acceptance_timeout"]);
const STAGES = new Set([...TIMEOUTS, "awaiting_approval", "unclaimed", "running", "waiting_input", "awaiting_acceptance", "execution_risk", "succeeded", "failed", "cancelled", "revoked", "rejected"]);
const STEP_STAGES = new Set([...STAGES, "accepted", "blocked", "skipped"]);

export function deliveryOf(task) {
  const info = task?.delivery;
  return STAGES.has(info?.stage) && typeof info.needs_you === "boolean" ? info : null;
}

// Mirror clean_label for short connection labels only. All choices still bind to real IDs.
// 仅连接短名按 clean_label 清洗。所有选择仍绑定真实的连接标识。
export function shortAgentName(value, fallback = "") {
  const clean = String(value || "").replace(/\r\n|[\u2028\u2029]/g,"\n")
    .replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f\p{Cf}\p{Co}\p{Cs}\p{Cn}\u{e0000}-\u{e007f}\u{e0100}-\u{e01ef}]/gu,"")
    .trim().replace(/\s+/gu," ");
  return Array.from(clean).slice(0,60).join("").normalize("NFC") || fallback;
}
export function duplicateConnections(entries) {
  const names = new Map(), duplicate = new Set();
  for (const item of entries || []) {
    const id = item.agent_id ?? item.id;
    if (!id) continue;
    const key = shortAgentName(item.agent_name ?? item.name,id).toUpperCase().toLowerCase().normalize("NFC");
    const other = names.get(key);
    if (other && other !== id) { duplicate.add(id); duplicate.add(other); }
    names.set(key,id);
  }
  return duplicate;
}
export function stepConnection(task, step, duplicate = duplicateConnections(task.steps)) {
  const name = shortAgentName(step.agent_name, step.agent_id);
  const named = task.swarm || ["single","draft","research","synthesis","review","verify"].includes(step.id);
  // A compact approval card may have no catalog. A selected recipient must be identifiable there too.
  // 对话审批卡片不一定带有连接目录，仍需能辨认即将收到内容的连接。
  const precise = duplicate.has(step.agent_id) || (named && PLAN_STATES.has(task.state));
  return precise && step.agent_id && name !== step.agent_id ? `${name} · ${step.agent_id}` : name;
}

// Only explicit Swarm plans get a team view. A legacy parallel plan has no implicit team.
// 只有服务端明确标记的 Swarm 才显示阵容，不按旧计划的依赖关系猜测。
export function swarmOf(task) {
  const swarm = task?.swarm;
  if (swarm?.blocked_reason === "incomplete_plan" || !Array.isArray(swarm?.members) || swarm.members.length < 2 || swarm.members.length > 5
    || (swarm.synthesis !== null && swarm.synthesis?.id !== "synthesis") || !Array.isArray(task.steps)) return null;
  const seats = swarm.synthesis ? [...swarm.members, swarm.synthesis] : swarm.members;
  const ids = new Set();
  if (seats.length !== task.steps.length || !seats.every((seat, i) => {
    if (!seat || seat.id !== (i === swarm.members.length ? "synthesis" : `member_${i + 1}`)
      || !(i === swarm.members.length ? seat.role === "synthesis" : MEMBER_ROLES.includes(seat.role))
      || typeof seat.agent_id !== "string" || !seat.agent_id || seat.agent_id === "auto" || ids.has(seat.agent_id)) return false;
    ids.add(seat.agent_id);
    const step = task.steps[i], upstream = i === swarm.members.length ? swarm.members.map(member => member.id) : [];
    return step?.id === seat.id && step.agent_id === seat.agent_id && step.required === true && typeof seat.pinned === "boolean"
      && Array.isArray(step.depends_on) && step.depends_on.length === upstream.length && upstream.every((id,index) => id === step.depends_on[index]);
  })) return null;
  return swarm;
}

export function failurePending(task) {
  return task.swarm?.blocked_reason === "member_failed" && task.swarm.phase === "blocked"
    && task.desired_state === "run" && !TASK_TERMINAL.has(task.state);
}

export function actionLabel(task, locale) {
  const action = nextAction(task);
  return taskText(action === "review_result" && failurePending(task) ? "handleFailure" : action, locale);
}

export const seatName = (task, seat) => {
  const step = task.steps.find(item => item.id === seat.id);
  return step ? stepConnection(task, step) : shortAgentName(seat.agent_name,"Agent");
};

export function swarmLabel(task, locale) {
  const swarm = swarmOf(task);
  if (!swarm) return "";
  const last = swarm.synthesis ? seatName(task, swarm.synthesis) : taskText("noGatherer", locale);
  return `Swarm · ${taskText("memberCount", locale, swarm.members.length)} → ${last}`;
}

export function canReuseSwarm(task, me) {
  const swarm = swarmOf(task);
  return Boolean(swarm && me?.space_id && me.principal?.id && ["owner", "member"].includes(me.role)
    && task.space_id === me.space_id && task.actor_id === me.principal.id && task.can_manage === true);
}

// A viewer cannot act, even while a stale card still advertises a decision.
// 即使旧卡片仍列出操作，访客也只能查看。
export function taskForRole(task, role) {
  const info = deliveryOf(task);
  if (role !== "viewer" || !info?.needs_you) return task;
  const next_action = info.evidence?.length ? "view_evidence" : "view_timeline";
  return { ...task, delivery: { ...info, needs_you: false, next_action } };
}

export function nextAction(task) {
  const info = deliveryOf(task);
  if (!info) return "";
  if (!task.thread?.archived && info.needs_you && Object.hasOwn(NEED, info.next_action)
      && (NEED[info.next_action] === "check" || decisionOpen(task))) return info.next_action;
  if (["view_evidence", "view_timeline"].includes(info.next_action)) return info.next_action;
  return info.evidence?.length ? "view_evidence" : "";
}

// A report is tied to the current attempt, never just to the step or the task-wide grant.
// 一份回报绑定本次执行，不能只凭步骤或任务级权限认定。
export function matchesAttempt(task, step, attempt = currentAttempt(step)) {
  const current = typeof step.current_attempt === "object" ? step.current_attempt?.id : step.current_attempt;
  return Boolean(attempt?.id && (!current || current === attempt.id)
    && (!attempt.attempt_id || attempt.attempt_id === attempt.id)
    && (!attempt.task_id || attempt.task_id === task.id)
    && (!attempt.step_id || attempt.step_id === step.id)
    && (!attempt.agent_id || attempt.agent_id === step.agent_id)
    && (step.generation == null || step.generation === attempt.generation)
    && (step.agent_generation == null || step.agent_generation === attempt.agent_generation));
}

export function evidenceOf(task, step) {
  const attempt = currentAttempt(step), evidence = deliveryOf(task)?.evidence;
  if (!Array.isArray(evidence) || !matchesAttempt(task, step, attempt)) return null;
  return evidence.find(row => row?.step_id === step.id && row.attempt_id === attempt.id) || null;
}

export function reportLabel(row, locale) {
  const outcome = { succeeded: "reportOk", failed: "reportFailed", cancelled: "reportCancelled" };
  return taskText(Object.hasOwn(outcome, row?.outcome) ? outcome[row.outcome] : "reported", locale);
}

export function decisionOpen(task) {
  if (task.swarm != null && !swarmOf(task)) return false;
  if (TASK_TERMINAL.has(task.state) || task.thread?.archived || task.desired_state === "cancel") return false;
  if (task.delivery == null) return true;
  const info = deliveryOf(task);
  return Boolean(info?.needs_you && Object.hasOwn(NEED, info.next_action) && !TIMEOUTS.has(info.stage) && !TASK_TERMINAL.has(info.stage));
}

export function canAnswer(task, question) {
  if (!question || question.state !== "open" || question.can_answer === false || !decisionOpen(task)) return false;
  if (task.delivery == null) return true;
  if (question.can_answer !== true) return false;
  const step = task.steps?.find(item => item.id === question.step_id);
  return step?.delivery_stage === "waiting_input" && matchesAttempt(task, step)
    && currentAttempt(step).id === question.attempt_id && task.can_manage !== false;
}

export function canReview(task, step, action, attempt = currentAttempt(step)) {
  if (!decisionOpen(task) || !matchesAttempt(task, step, attempt) || !REVIEW_STATES.has(step.state)
    || (attempt.state && !REVIEW_STATES.has(attempt.state)) || attempt.result_eligible === false
    || !task.plan_hash || !Number.isInteger(task.revision) || task.can_manage === false) return false;
  if (task.delivery != null) {
    const receipt = evidenceOf(task, step);
    if (!receipt || receipt.late === true || step[`can_${action}`] !== true || receipt.attempt_id !== attempt.id) return false;
    if (action === "accept" && receipt.outcome !== "succeeded") return false;
  }
  if (action === "reject") return step.can_reject !== false;
  const result = attempt.result || step.result;
  return action === "accept" && step.can_accept !== false && task.can_accept !== false && result?.outcome === "succeeded";
}

// Every task is a thread: it stands somewhere (needs you, running, done, over, put away), and the
// ones that need you come first. A server that does not say gets it worked out from the state.
// 每个任务都是一条线索：它处在某个位置（需要你、运行中、完成、结束、收起），需要你的排在最前。服务
// 器没说时，由状态推算出来。
export function threadOf(task, locale) {
  const over = TASK_TERMINAL.has(task.state);
  const base = task.thread?.phase ? task.thread : { phase: over ? (task.state === "succeeded" ? "done" : "closed") : "running", label: statusLabel(task.state), need: null, archived: false, snoozed_until: null, note: null };
  const info = deliveryOf(task);
  if (!info) return base;
  const archived = Boolean(task.thread?.archived);
  const action = nextAction(task);
  const need = Object.hasOwn(NEED, action) ? NEED[action] : null;
  const ended = over || TIMEOUTS.has(info.stage) || TASK_TERMINAL.has(info.stage);
  const phase = archived ? "archived" : need ? "needs_you" : info.stage === "succeeded" ? "done" : ended ? "closed" : "running";
  const label = failurePending(task) ? "failedPending"
    : !ended && task.swarm?.blocked_reason === "agent_busy" ? "agentBusy" : info.stage;
  return { ...base, phase, archived, need, label: taskText(label, locale) };
}

/**
 * The thread of a computer task. The server does not decorate those, so it is worked out from the
 * state: a task waiting for an approval or an answer is the person's turn.
 *
 * 电脑任务的线索。服务器不替这类任务加这一层，所以由状态推算：在等一次批准或一个回答的任务，
 * 就是轮到这个人。
 */
export function executionThread(task) {
  const base = { archived: false, need: null, snoozed_until: null, note: null };
  const state = task.state;
  if (state === "awaiting_approval") return { ...base, phase: "needs_you", label: "等你批准执行", need: "approve" };
  if (state === "waiting_input") return { ...base, phase: "needs_you", label: "等你回答", need: "answer" };
  if (state === "succeeded") return { ...base, phase: "done", label: "已完成" };
  const over = { failed: "没做成", rejected: "已拒绝", expired: "已超时", cancelled: "已取消" }[state];
  if (over) return { ...base, phase: "closed", label: over };
  return { ...base, phase: "running", label: { queued: "等电脑领取", running: "正在运行", cancel_requested: "正在取消", uncertain: "原执行待核查" }[state] || statusLabel(state) };
}

/** The thread of a task of either kind.  两种任务里任何一种的线索。 */
export const threadFor = (task, kind = "agent", locale) => kind === "execution" ? executionThread(task) : threadOf(task, locale);

export function currentAttempt(step) {
  if (step.current_attempt && typeof step.current_attempt === "object") return step.current_attempt;
  return step.attempt || step.attempts?.find(item => item.id === step.current_attempt) || null;
}

// ---- tone: how a state looks ------------------------------------------------------------------
// ---- 色调：一个状态看上去是什么样 ----
// "needs" is the person's turn, "live" is somebody working, "good" is done, "bad" went wrong,
// "idle" is waiting or over without harm. Colour is never the only signal: the words and the
// glyph beside it say the same.
// "needs" 轮到这个人，"live" 有人在做，"good" 做完了，"bad" 出了问题，"idle" 在等或者平静地结束了。
// 颜色从来不是唯一的信号：旁边的文字和图形说的是同一件事。

/** The tone of a whole task.  整个任务的色调。 */
export function toneOf(task, thread = threadOf(task)) {
  if (thread.archived) return "idle";
  if (thread.phase === "needs_you") return "needs";
  if (task.state === "uncertain" || ["execution_risk", "execution_timeout"].includes(deliveryOf(task)?.stage)) return "bad";
  if (thread.phase === "running") return "live";
  if (thread.phase === "done") return "good";
  return ["failed", "rejected", "uncertain", "revoked"].includes(task.state) ? "bad" : "idle";
}

/** True when a step is still queued behind a step that is not accepted yet.  一个步骤是否还排在没验收的步骤后面。 */
function blockedBy(step, task) {
  return ["queued", "ready", "waiting_claim", "pending", "blocked"].includes(step.state)
    && (step.depends_on || []).some(id => (task.steps || []).find(prior => prior.id === id)?.state !== "accepted");
}

/** The tone of one step.  一个步骤的色调。 */
export function stepTone(step, task) {
  if (TIMEOUTS.has(step.delivery_stage)) return step.delivery_stage === "execution_timeout" ? "bad" : "idle";
  if (step.delivery_stage === "execution_risk") return "bad";
  if (step.delivery_stage === "blocked" || blockedBy(step, task)) return "idle";
  if (deliveryOf(task) && REVIEW_STATES.has(step.state)) return decisionOpen(task) && (step.can_accept || step.can_reject) ? "needs" : "idle";
  if (deliveryOf(task) && step.state === "waiting_input") return task.questions?.some(q => q.step_id === step.id && canAnswer(task, q)) ? "needs" : "live";
  if (["accepted", "succeeded"].includes(step.state)) return "good";
  if (REVIEW_STATES.has(step.state)) return "needs";
  if (step.state === "waiting_input") return (task.questions || []).some(question => question.step_id === step.id && question.state === "open") ? "needs" : "live";
  if (["running", "claimed"].includes(step.state)) return "live";
  if (["failed", "rejected", "uncertain", "revoked"].includes(step.state)) return "bad";
  return "idle";
}

/** What a step is called when the person reads it.  人读到一个步骤时，它叫什么。 */
export function stepLabel(step, task, locale) {
  if (failurePending(task)) {
    if (evidenceOf(task, step)?.outcome === "failed") return taskText("reportFailed", locale);
    if (["blocked","unclaimed"].includes(step.delivery_stage)) return taskText("failedPending", locale);
  }
  if (step.id === task.swarm?.synthesis?.id && task.swarm?.blocked_reason === "agent_busy") return taskText("agentBusy", locale);
  if (STEP_STAGES.has(step.delivery_stage)) return taskText(step.delivery_stage, locale);
  if (blockedBy(step, task)) return statusLabel("blocked");
  if (step.state === "waiting_input" && !(task.questions || []).some(question => question.step_id === step.id && question.state === "open")) return "等待助手继续";
  return statusLabel(step.state);
}

// ---- progress and who ------------------------------------------------------------------------
// ---- 进度和谁在做 ----

/**
 * How far a task has got: one tone per step (or per execution job), and how many are finished.
 *
 * 一个任务做到哪了：每个步骤（或每个执行任务）一个色调，以及完成了几个。
 */
export function progressOf(task, kind = "agent") {
  const parts = kind === "agent" ? (Array.isArray(task.steps) ? task.steps : []) : (Array.isArray(task.jobs) ? task.jobs : []);
  const tones = parts.map(part => kind === "agent" ? stepTone(part, task) : ({ succeeded: "good", running: "live", awaiting_approval: "needs", failed: "bad", rejected: "bad", denied: "bad", expired: "bad" })[part.state] || "idle");
  const finished = parts.filter(part => ["accepted", "succeeded"].includes(part.state)).length;
  return { total: parts.length, finished, tones };
}

/**
 * How the person would say who is doing a task: "Codex", "Codex、Cursor", "Codex 等 3 位".
 *
 * 人会怎样说一个任务是谁在做：「Codex」「Codex、Cursor」「Codex 等 3 位」。
 */
export function whoOf(task, kind = "agent", locale) {
  if (kind !== "agent") return { names: [], label: "电脑任务" };
  const names = [...new Set((task.steps || []).map(step => shortAgentName(step.agent_name, AGENT_KINDS[step.agent_kind])).filter(Boolean))];
  return { names, label: names.length > 2 ? taskText("moreNames", locale, names[0], names.length, names.length - 1) : names.join(locale === "en" ? ", " : "、") };
}

/**
 * The last thing a running task said about itself, one line of it.
 *
 * 一个正在运行的任务，关于它自己说的最后一句话，取其中一行。
 */
export function latestProgress(task) {
  for (const step of [...(task.steps || [])].reverse()) {
    const said = currentAttempt(step)?.progress_text || step.progress_text;
    if (said && !["succeeded", "failed", "accepted", "rejected", "cancelled", "skipped"].includes(step.state)) return String(said).replace(/\s+/g, " ").trim();
  }
  return "";
}

/** Newest first, with what waits for the person ahead of the rest.  最近的在前，等着这个人的排在其余的前面。 */
export function byUrgency(a, b) {
  const waiting = task => threadOf(task).phase === "needs_you" ? 0 : 1;
  return waiting(a) - waiting(b) || (Number(b.updated_at) || 0) - (Number(a.updated_at) || 0);
}

// ---- what a decision says --------------------------------------------------------------------
// ---- 一个决定说了什么 ----

/**
 * A plan in a few words: how many steps, who does them, and in what order.
 *
 * 用几个词说一份计划：几步、谁来做、什么顺序。
 */
export function planFacts(task, locale) {
  const steps = Array.isArray(task.steps) ? task.steps : [];
  const { names } = whoOf(task);
  const deps = step => Array.isArray(step.depends_on) ? step.depends_on : [];
  let order = "";
  if (steps.length > 1) {
    if (steps.every(step => deps(step).length === 0)) order = taskText("parallel", locale);
    else if (steps.every((step, index) => index === 0 ? deps(step).length === 0 : deps(step).length === 1 && deps(step)[0] === steps[index - 1].id)) order = taskText("sequence", locale);
    else if (deps(steps[steps.length - 1]).length === steps.length - 1 && steps.slice(0, -1).every(step => deps(step).length === 0)) order = taskText("synthesis", locale);
    else order = taskText("phases", locale);
  }
  return { count: steps.length, names, order };
}

/**
 * What marking a result "not passed" does, said before the person does it.
 *
 * 把一个成果记为「不通过」会怎样，在这个人动手之前就说清楚。
 */
export function rejectImpact(task, step, locale) {
  const later = (task.steps || []).filter(other => other.id !== step.id && (other.depends_on || []).includes(step.id));
  return taskText(step.required !== false ? "rejectRequired" : later.length ? "rejectDependency" : "rejectOnly", locale);
}

/** "90 秒", "15 分钟", "2 小时".  */
export function spanLabel(seconds) {
  const total = Number(seconds);
  if (!Number.isFinite(total) || total <= 0) return "";
  if (total < 90) return `${Math.round(total)} 秒`;
  if (total < 5400) return `${Math.round(total / 60)} 分钟`;
  return `${Math.round(total / 3600)} 小时`;
}

/** The agent that asked a question.  提出一个问题的助手。 */
export function askerOf(task, question) {
  const id = question?.step_id;
  const step = id ? (task.steps || []).find(item => item.id === id) : undefined;
  return step?.agent_name ? stepConnection(task,step) : AGENT_KINDS[step?.agent_kind] || "";
}

/** The words of a result, whichever shape it came in.  一个成果的文字，不管它是什么形状。 */
export function resultText(result) {
  return typeof result === "string" ? result : typeof result?.text === "string" && result.text ? result.text : typeof result?.summary === "string" ? result.summary : "";
}

/** Whether a text is long enough to be folded until the person asks for all of it.  一段文字是否长到要先折起来，等这个人要看全文。 */
export function isLong(text, { chars = 420, lines = 9 } = {}) {
  const value = typeof text === "string" ? text : "";
  return value.length > chars || value.split(/\r?\n/).length > lines;
}

/** A visibility word for a task.  一个任务的可见范围用词。 */
export function visibilityLabel(task, kind = "agent") {
  if (kind !== "agent") return "";
  return task.visibility === "space" ? "项目可见" : "仅自己";
}
