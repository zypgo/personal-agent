"""What the owner is told about a task handed to other agents, and when to nudge or put it away.

Plain functions, no database and no model: the sentences are fixed, so a task update costs nothing
and always reads the same. The assistant speaks only when something is the owner's to do (a
question, a result to look at, a failure); progress in between stays quiet.

Wording rule: say who, what happened, and what is wanted from the owner, in that order and in as
few words as possible. Never an id, a state name or a protocol word.

交给其他 agent 的任务，主人会被告知什么，以及什么时候提醒、什么时候收起来。

都是普通函数，没有数据库，也没有模型：句子是固定的，所以一次任务更新不花钱，读起来也总是一样。助手只
在有事轮到主人做时才开口（一个问题、一个要看的结果、一次失败）；中间的进展保持安静。

措辞规则：按这个顺序说清楚是谁、发生了什么、需要主人做什么，字数越少越好。绝不出现 id、状态名或协议
用语。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from personal_agent.config import ThreadsConfig
from personal_agent.orchestration.models import TASK_TERMINAL

NEED_WORDS = {
    "approve": "批准",
    "answer": "回答",
    "accept": "验收",
    "check": "确认",
    "review_failure": "处理失败回报",
}
DELIVERY_WORDS = {
    "awaiting_approval": "计划待批准",
    "waiting_input": "等待回答",
    "awaiting_acceptance": "成果待验收",
    "execution_risk": "执行待核对",
    "approval_timeout": "批准超时",
    "claim_timeout": "领取超时",
    "execution_timeout": "执行超时",
    "acceptance_timeout": "验收超时",
}
STATE_WORDS = {
    "planned": "等你批准",
    "queued": "等助手接手",
    "running": "进行中",
    "waiting_input": "进行中",
    "cancelling": "正在取消",
    "awaiting_acceptance": "等你验收",
    "uncertain": "等你确认",
    "succeeded": "完成了",
    "failed": "没做成",
    "cancelled": "已取消",
    "expired": "超时了",
    "revoked": "已失效",
}


def need_of(state: str, open_questions: int) -> str | None:
    """What the owner has to do for this task to move on, if anything.

    这个任务要往下走，主人需要做什么；没有则为空。
    """
    if state in TASK_TERMINAL:
        return None
    if state == "planned":
        return "approve"
    if open_questions:
        return "answer"
    if state == "awaiting_acceptance":
        return "accept"
    if state == "uncertain":
        return "check"
    return None


def phase_of(state: str, need: str | None, *, archived: bool = False) -> str:
    if archived:
        return "archived"
    if state == "succeeded":
        return "done"
    if state in TASK_TERMINAL:
        return "closed"
    return "needs_you" if need else "running"


def label_of(state: str, need: str | None, *, stage: str = "") -> str:
    if need:
        return f"等你{NEED_WORDS[need]}"
    return DELIVERY_WORDS.get(stage, STATE_WORDS.get(state, state))


def span(seconds: float) -> str:
    minutes = max(1, int(seconds // 60))
    if minutes < 90:
        return f"{minutes} 分钟"
    hours = round(minutes / 60)
    if hours < 36:
        return f"{hours} 小时"
    return f"{round(hours / 24)} 天"


def one_line(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def named(agent: str, *, after_chinese: bool = False) -> str:
    """The agent's name for a Chinese sentence. A Latin name is set off from the Chinese next to
    it by a space: after it always, before it only when the sentence has Chinese just before.

    用在中文句子里的 agent 名字。拉丁字母的名字，和它旁边的中文用空格隔开：它后面总是加，前面只有在
    句子前面刚好有中文时才加。
    """
    name = agent or "助手"
    before = " " if after_chinese and name[0].isascii() and name[0].isalnum() else ""
    after = " " if name[-1].isascii() and name[-1].isalnum() else ""
    return f"{before}{name}{after}"


def _quoted(title: str) -> str:
    return f"「{one_line(title, 40) or '这个任务'}」"


def say(
    kind: str,
    *,
    title: str,
    agent: str = "",
    detail: str = "",
    options: Sequence[str] = (),
    web: bool = True,
    stage: str = "",
    multiple: bool = False,
) -> str:
    """The message for one thing that happened. `detail` is what the agent wrote (a question, the
    start of a result, a reason), already shortened and cleaned by the caller.

    一件发生了的事对应的消息。`detail` 是 agent 写的内容（一个问题、结果的开头、一个原因），已经由调
    用方缩短并清理过了。
    """
    who, task = named(agent), _quoted(title)
    where = "在对话里的卡片上" if web else "到网页的「任务」页里"
    if kind == "asked":
        choices = f"\n可以选：{' / '.join(options)}" if options else ""
        if multiple:
            return f"{who}在{task}中问：{detail}{choices}\n请在任务中回答这一步的问题。"
        return f"{who}有个问题要你拿主意：{detail}{choices}\n直接回我就行，我转给它。"
    if kind == "reported":
        head = f"{who}交回了{task}的结果。"
        peek = f"\n开头是：{detail}" if detail else ""
        if multiple:
            return f"{head}{peek}\n请在任务中验收这一步。"
        return f"{head}{peek}\n看一眼，{where}点「验收通过」就算完成，不满意点「未通过」。"
    if kind == "reported_failed":
        why = f"\n它说：{detail}" if detail else ""
        if multiple:
            return f"{who}在{task}中没做成这一步。{why}\n请在任务中查看失败原因。"
        return f"{who}说{task}没做成。{why}\n要我换个办法再安排一次吗？"
    if kind == "uncertain":
        return (
            f"{who}那边断了联系，不知道{task}有没有做完。我不会自动重发，免得它做两遍。\n"
            "等你确认它已经停了（任务页里有按钮）。"
        )
    if kind == "failed":
        return f"{task}没做成。" + (f"{detail}" if detail else "")
    if kind == "expired":
        if stage == "acceptance_timeout":
            return f"{task}的结果已交回，验收超过时限。可到任务页查看原始结果，不能再验收。"
        if stage == "approval_timeout":
            return f"{task}的计划超过时限，未批准，未派发。"
        if stage == "claim_timeout":
            return f"{task}超过时限，仍有步骤未领取。可到任务页核对派发记录。"
        return f"{task}超过时限了。可到任务页查看记录。"
    if kind == "execution_timeout":
        return f"{task}执行超过时限，尚未确认{named(agent, after_chinese=True)}已停止。请先核对原执行，不会自动重发。"
    if kind == "incomplete_plan":
        return f"{task}的协作计划不完整，已停止派发。请到任务页核对记录。"
    if kind == "revoked":
        return f"{task}的授权变了，这个任务作废了。"
    raise ValueError(kind)


def remind(need: str, *, title: str, agent: str, again: bool) -> str:
    who, task = named(agent), _quoted(title)
    text = {
        "approve": f"{task}的计划还在等你确认，确认之后才会派出去。",
        "answer": f"{who}还在等你回答{task}里的问题。",
        "accept": f"{task}的结果交回来了，还没验收。",
        "review_failure": f"{task}中{named(agent, after_chinese=True)}交回的失败原因还需你查看。",
        "check": f"{task}还需要你确认{named(agent, after_chinese=True)}是不是已经停了。",
    }[need]
    return f"再提醒一下：{text}" if again else text


BUNDLE_AT = 3
"""From this many nudges at once (the first look after an upgrade, a restart or a night's sleep),
they are said in one message instead of one after another."""
_BUNDLE_LINES = 6

_NEED_LINE = {
    "approve": "的计划等你确认",
    "answer": "有问题等你回答",
    "accept": "的结果等你验收",
    "review_failure": "有失败回报待查看",
    "check": "要你确认它停了没有",
}


def bundle(nudges: Sequence[Nudge]) -> str:
    """Several nudges as one message: how many, one line each, and where to go.

    把几条提醒合成一条消息：一共几条，每条一行，以及去哪里处理。
    """
    shown = nudges[:_BUNDLE_LINES]
    lines = "\n".join(f"· {n.line}" for n in shown)
    more = f"\n……还有 {len(nudges) - len(shown)} 件。" if len(nudges) > len(shown) else ""
    return f"有 {len(nudges)} 件事要你看一眼：\n{lines}{more}\n去「任务」页处理就行。"


def stalled(*, state: str, title: str, agent: str, idle: float) -> str:
    who, task = named(agent), _quoted(title)
    if state == "queued":
        return (
            f"{task}派出去 {span(idle)}了，{who}还没接手，可能没在线。"
            "我不会重发；想放弃就告诉我，我来取消。"
        )
    return (
        f"{task}已经 {span(idle)}没有新动静了，{who}可能卡住了。"
        "我先不重发，免得它做两遍；想放弃就告诉我，我来取消。"
    )


@dataclass(frozen=True)
class Facts:
    task_id: str
    title: str
    state: str
    need: str | None
    agent: str
    since: float
    """When the owner's turn began (the plan was made, the question asked, the result came in)."""
    activity: float
    """The last sign that something is happening on it."""
    ended_at: float
    archived: bool
    snoozed_until: float
    decision_id: str = ""
    """For concurrent steps, a second hand-in or question can share the exact same timestamp."""
    waiting_for_agent: bool = False
    event_id: int | None = None


@dataclass(frozen=True)
class Nudge:
    task_id: str
    key: str
    text: str
    line: str = ""
    """The same thing in a few words, for when several are said together."""


def plan_patrol(
    facts: Sequence[Facts], cfg: ThreadsConfig, now: float, *, baseline: float = 0.0
) -> tuple[list[Nudge], list[str]]:
    """What the housekeeping should say and put away now. Calling it again with the same facts
    gives the same keys, and a message with a key that was already queued is never queued twice,
    so being asked every half minute costs nothing.

    `baseline` is when the service started or last woke up. Time before it is not counted: a task
    did not go quiet because the machine was off, so it is mentioned only after a whole stretch
    of the service being up. The keys do not move with it, so nothing is said twice.

    日常维护现在该说什么、该收起什么。用同样的事实再调用一次，得到同样的键，而带着已排过队的键的消息，
    绝不会排两次，所以每半分钟被问一次也不花什么。

    `baseline` 是服务启动或上次醒来的时间。在它之前的时间不计算：任务不是因为机器关着才没动静，所以
    只有在服务整段时间都在运行之后，才会提到它。键不随它移动，所以不会有话说两遍。
    """
    nudges: list[Nudge] = []
    put_away: list[str] = []
    for f in facts:
        if f.archived:
            continue
        if f.state in TASK_TERMINAL:
            if cfg.archive_after_hours and now - f.ended_at >= cfg.archive_after_hours * 3600:
                put_away.append(f.task_id)
            continue
        if f.snoozed_until > now:
            continue
        if f.need:
            waited = now - max(f.since, baseline)
            base = f"thread:{f.task_id}:remind"
            if f.decision_id:
                base += f":{f.decision_id}"
            line = f"{_quoted(f.title)}{_NEED_LINE[f.need]}"
            # Twice at most. After a long silence (the computer was off) only the later one goes.
            # 最多两次。在很长的沉默之后（电脑关着），只会发后一次。
            if waited >= cfg.remind_again_hours * 3600:
                text = remind(f.need, title=f.title, agent=f.agent, again=True)
                nudges.append(Nudge(f.task_id, f"{base}:2:{int(f.since)}", text, line))
            elif waited >= cfg.remind_minutes * 60 or (
                f.need == "check" and f.since < baseline and waited >= cfg.stall_minutes * 60
            ):
                text = remind(f.need, title=f.title, agent=f.agent, again=False)
                # A lease lost during sleep still gets the usual quiet-period check after
                # waking. Use the same reminder key so reconciliation cannot repeat it.
                # 休眠期间失联，醒来后仍按静默时长核对。沿用提醒键，校准后不再重复催办。
                if f.need == "check" and f.since < baseline and f.activity <= baseline:
                    text = f"恢复运行后，{_quoted(f.title)}没有新动静。请确认{named(f.agent, after_chinese=True)}是不是已经停了。"
                nudges.append(Nudge(f.task_id, f"{base}:1:{int(f.since)}", text, line))
        elif not f.waiting_for_agent:
            idle = now - max(f.activity, baseline)
            if idle >= cfg.stall_minutes * 60:
                text = stalled(state=f.state, title=f.title, agent=f.agent, idle=idle)
                line = (
                    f"{_quoted(f.title)}还没人接手"
                    if f.state == "queued"
                    else f"{_quoted(f.title)}已经 {span(idle)}没有新动静"
                )
                key = f"thread:{f.task_id}:stall:{int(f.activity)}"
                nudges.append(Nudge(f.task_id, key, text, line))
    return nudges, put_away
