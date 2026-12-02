"""An issue-tracker adapter for the tests, written as a plugin is (docs/board.md): registered
for the whole suite in conftest.py the way ORCH_SOURCES registers one,
`issue-tracker:example=faketracker:Adapter`. No tracker adapter ships in the package.

It reads `GET <url>/issues?q=<select.query>`, whose answer is
`{"issues": [{"id", "title", "status", "description", "url"}, ...]}`, through the context's
HttpClient (https only, the credential only to its host)."""

from __future__ import annotations

from typing import Any

from orchestrator.sources import ExternalTask, SourceContext, SourceError

KIND = "issue-tracker:example"
SPEC = f"{KIND}=faketracker:Adapter"


class Adapter:
    kind = KIND
    needs_credential = True
    keys = ("url",)

    def validate(self, config: dict[str, Any]) -> list[str]:
        errors = []
        url = config.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            errors.append("an example source needs `url`, the tracker's https:// URL")
        select = config.get("select")
        if not isinstance(select, dict) or not select.get("query"):
            errors.append("an example source needs `select.query`")
        return errors

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        if ctx.http is None or ctx.secret is None:
            raise SourceError("an example source needs its credential")
        site = str(ctx.config["url"]).rstrip("/")
        reply = ctx.http.get_json(f"{site}/issues", {"q": ctx.config["select"]["query"]})
        issues = reply.get("issues") if isinstance(reply, dict) else None
        if not isinstance(issues, list):
            raise SourceError("the tracker's answer has no list of issues")
        return [
            ExternalTask(
                str(item["id"]),
                str(item.get("title") or item["id"]),
                str(item.get("status") or ""),
                str(item.get("description") or ""),
                item.get("url"),
            )
            for item in issues
        ]
