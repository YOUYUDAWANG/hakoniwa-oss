"""GitHub 回调（2026-11-08）。

GitHub 往 POST /api/connectors/github 送 webhook，用 X-Hub-Signature-256（HMAC-SHA256，密钥 HAKONIWA_GITHUB_WEBHOOK_SECRET）验身份，
不走 key。这里只把庞大的原始载荷压成几行要点（仓库、谁、做了什么、链接、提交摘要），进料口按 X-GitHub-Delivery 去重，
规则（events.py 的 github 规则）再决定：安全告警紧急；别人开的 PR、issue、评论、review 进收件箱并推手机；
自己的提交和操作、常规 CI（workflow_run，含失败，2026-11-11 用户决定年轮 ref）只记流水与失败计数，不打扰。
登记 webhook 用 deploy/github-webhooks.sh。
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

MAX_COMMITS = 10
BAD_CONCLUSIONS = {"failure", "timed_out", "startup_failure", "action_required"}
SECURITY_EVENTS = {"dependabot_alert", "code_scanning_alert", "secret_scanning_alert", "repository_vulnerability_alert", "security_advisory"}
NOISE_EVENTS = {"check_run", "check_suite", "status", "page_build", "deployment", "deployment_status", "workflow_job", "installation", "installation_repositories"}


def verify(secret: str, body: bytes, signature: str | None) -> bool:
    if not secret or not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _s(v: Any, n: int = 200) -> str:
    return str(v or "").strip().replace("\r", "")[:n]


def _first_line(v: Any, n: int = 120) -> str:
    return _s(v, 2000).split("\n", 1)[0][:n]


def summarize(event: str, data: dict[str, Any], self_login: str = "") -> dict[str, Any] | None:
    """把一次 webhook 压成 {kind, title, urgency, occurred_at, payload}。不想要的事件返回 None。
    payload 里带 event / action / repo / sender / self（是不是用户自己）/ bad（CI 失败等）供规则判断。"""
    event = _s(event, 40).lower()
    if not event or event in NOISE_EVENTS:
        return None
    repo = _s((data.get("repository") or {}).get("full_name"), 120)
    sender = _s((data.get("sender") or {}).get("login"), 60)
    action = _s(data.get("action"), 40)
    me = bool(self_login) and sender.lower() == self_login.lower()
    p: dict[str, Any] = {"event": event, "action": action, "repo": repo, "sender": sender, "self": me}
    kind = f"{event}.{action}" if action else event
    title, urgency, when = f"GitHub · {repo} · {event}", "quiet", None

    if event == "ping":
        p["zen"] = _s(data.get("zen"), 120)
        title = f"GitHub webhook 已连接 · {repo or '账号'}"
    elif event == "push":
        ref = _s(data.get("ref"), 120)
        branch = ref.split("/", 2)[-1] if ref.startswith("refs/") else ref
        commits = data.get("commits") if isinstance(data.get("commits"), list) else []
        p.update(ref=ref, branch=branch, forced=bool(data.get("forced")), deleted=bool(data.get("deleted")), created=bool(data.get("created")),
                 commits=[{"sha": _s(c.get("id"), 40)[:7], "message": _first_line(c.get("message")), "author": _s((c.get("author") or {}).get("name") or (c.get("author") or {}).get("username"), 60)}
                          for c in commits[:MAX_COMMITS] if isinstance(c, dict)],
                 commit_count=len(commits), compare=_s(data.get("compare"), 300))
        pusher = _s((data.get("pusher") or {}).get("name"), 60)
        if pusher and self_login and pusher.lower() == self_login.lower():
            p["self"] = True
        if ref.startswith("refs/tags/"):
            title = f"{repo} 打了标签 {branch}"
        else:
            title = f"{repo} · {branch} · {len(commits)} 次提交" + (f"：{p['commits'][0]['message']}" if p["commits"] else "")
        when = (commits[-1].get("timestamp") if commits and isinstance(commits[-1], dict) else None) or (data.get("head_commit") or {}).get("timestamp")
    elif event == "workflow_run":
        run = data.get("workflow_run") or {}
        conclusion = _s(run.get("conclusion"), 30)
        p.update(name=_s(run.get("name"), 120), status=_s(run.get("status"), 30), conclusion=conclusion, branch=_s(run.get("head_branch"), 120),
                 url=_s(run.get("html_url"), 300), run_number=run.get("run_number"), attempt=run.get("run_attempt"), message=_first_line((run.get("head_commit") or {}).get("message")))
        p["bad"] = action == "completed" and conclusion in BAD_CONCLUSIONS
        kind = f"workflow_run.{conclusion or action}"
        if p["bad"]:
            # 2026-11-11 用户决定（年轮 ref）：常规 CI 工作流失败只记流水与失败计数，不标 urgent、不打扰；真正安全漏洞走 SECURITY_EVENTS
            title, urgency = f"CI 红了 · {repo} · {p['name']} · {p['branch']}", "quiet"
        elif action == "completed":
            title = f"CI {conclusion} · {repo} · {p['name']} · {p['branch']}"
        else:
            return None   # requested / in_progress 不要
        when = run.get("updated_at") or run.get("run_started_at")
    elif event in ("pull_request", "pull_request_review", "pull_request_review_comment"):
        pr = data.get("pull_request") or {}
        p.update(number=pr.get("number"), title=_s(pr.get("title"), 200), url=_s(pr.get("html_url"), 300), author=_s((pr.get("user") or {}).get("login"), 60),
                 merged=bool(pr.get("merged")), draft=bool(pr.get("draft")), base=_s((pr.get("base") or {}).get("ref"), 120), head=_s((pr.get("head") or {}).get("ref"), 120))
        if event == "pull_request_review":
            rv = data.get("review") or {}
            p.update(state=_s(rv.get("state"), 30), body=_s(rv.get("body"), 400))
            title = f"PR #{p['number']} 有 review（{p['state']}）· {repo} · {sender}"
            urgency = "quiet" if me else "normal"
        elif event == "pull_request_review_comment":
            p["body"] = _s((data.get("comment") or {}).get("body"), 400)
            title = f"PR #{p['number']} 有评论 · {repo} · {sender}"
            urgency = "quiet" if me else "normal"
        else:
            if action == "closed":
                kind = "pull_request.merged" if p["merged"] else "pull_request.closed"
                title = f"PR #{p['number']} {'合并了' if p['merged'] else '关了'} · {repo} · {p['title']}"
            elif action in ("opened", "reopened", "ready_for_review", "review_requested"):
                title = f"PR #{p['number']} {('请你 review' if action == 'review_requested' else '新开')} · {repo} · {p['title']}"
                urgency = "quiet" if me else "normal"
            else:
                return None   # synchronize / labeled / edited 之类不要
        when = pr.get("updated_at") or pr.get("created_at")
    elif event in ("issues", "issue_comment"):
        issue = data.get("issue") or {}
        p.update(number=issue.get("number"), title=_s(issue.get("title"), 200), url=_s(issue.get("html_url"), 300), author=_s((issue.get("user") or {}).get("login"), 60),
                 is_pr="pull_request" in issue)
        if event == "issue_comment":
            if action != "created":
                return None
            p["body"] = _s((data.get("comment") or {}).get("body"), 400)
            title = f"{'PR' if p['is_pr'] else 'Issue'} #{p['number']} 有评论 · {repo} · {sender}"
            urgency = "quiet" if me else "normal"
        elif action in ("opened", "reopened"):
            p["body"] = _s(issue.get("body"), 400)
            title = f"Issue #{p['number']} 新开 · {repo} · {p['title']}"
            urgency = "quiet" if me else "normal"
        elif action == "closed":
            title = f"Issue #{p['number']} 关了 · {repo} · {p['title']}"
        else:
            return None
        when = (data.get("comment") or {}).get("created_at") or issue.get("updated_at")
    elif event == "release":
        rel = data.get("release") or {}
        if action not in ("published", "released"):
            return None
        p.update(tag=_s(rel.get("tag_name"), 80), name=_s(rel.get("name"), 120), url=_s(rel.get("html_url"), 300), prerelease=bool(rel.get("prerelease")))
        title = f"{repo} 发布了 {p['tag'] or p['name']}"
        when = rel.get("published_at")
    elif event in ("star", "watch", "fork"):
        if event == "star" and action == "deleted":
            return None
        p["stars"] = (data.get("repository") or {}).get("stargazers_count")
        title = f"{sender} {'fork 了' if event == 'fork' else 'star 了'} {repo}"
    elif event in SECURITY_EVENTS:
        alert = data.get("alert") or {}
        p.update(state=_s(alert.get("state"), 30), severity=_s((alert.get("security_advisory") or {}).get("severity") or (alert.get("rule") or {}).get("severity"), 20),
                 summary=_s((alert.get("security_advisory") or {}).get("summary") or (alert.get("rule") or {}).get("description"), 200), url=_s(alert.get("html_url"), 300))
        if action not in ("created", "reopened", "reintroduced"):
            return None
        title, urgency = f"安全告警 · {repo} · {p['severity'] or event} · {p['summary']}", "urgent"
    elif event == "repository":
        if action not in ("created", "deleted", "archived", "publicized", "privatized", "renamed", "transferred"):
            return None
        title = f"仓库 {repo} {action}"
        urgency = "normal" if action in ("deleted", "publicized", "transferred") else "quiet"
    elif event == "discussion" or event == "discussion_comment":
        d = data.get("discussion") or {}
        p.update(number=d.get("number"), title=_s(d.get("title"), 200), url=_s(d.get("html_url"), 300), body=_s((data.get("comment") or d).get("body"), 400))
        if action != "created":
            return None
        title = f"讨论 #{p['number']} · {repo} · {sender}"
        urgency = "quiet" if me else "normal"
    else:
        title = f"GitHub · {repo} · {event}" + (f".{action}" if action else "")
    return {"kind": kind[:40], "title": title[:200], "urgency": urgency, "occurred_at": when, "payload": p}
